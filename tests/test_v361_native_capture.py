"""Regression tests for apple-product-film v3.6.1 native_capture actual-window PTS audit."""
from __future__ import annotations

from pathlib import Path
from fractions import Fraction
from unittest import mock
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import detect_toolchain  # noqa: E402
import assemble_edit  # noqa: E402
import film as film_mod  # noqa: E402
import plan as plan_mod  # noqa: E402
from PIL import Image  # noqa: E402


def _ffmpeg_and_ffprobe() -> tuple[str, str]:
    tc = detect_toolchain.collect_report(include_blender=False, track="software")
    ff = tc.get("ffmpeg", {}).get("executable") or shutil.which("ffmpeg")
    fp = tc.get("ffprobe") or shutil.which("ffprobe")
    if not ff or not fp:
        raise unittest.SkipTest("ffmpeg/ffprobe unavailable")
    return ff, fp


def _make_pts_glitch_mp4(
    ffmpeg: str,
    dst: Path,
    *,
    glitch_frame: int = 190,
    shift_ticks: int = -600,
    duration_sec: int = 5,
    extra_args: list[str] | None = None,
) -> Path:
    """Generate 60fps single-GOP video with a single frame PTS offset (1/60000 timebase: 600 ticks = 10ms)."""
    expr = f"PTS+({shift_ticks})*eq(N\\,{glitch_frame})"
    cmd = [
        ffmpeg, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=size=160x90:rate=60:duration={duration_sec}",
        "-vf", f"settb=1/60000,setpts={expr}",
        "-c:v", "libx264", "-bf", "0", "-g", "600", "-sc_threshold", "0",
        "-enc_time_base", "1:60000", "-fps_mode", "passthrough",
        *(extra_args or []),
        str(dst),
    ]
    subprocess.run(cmd, check=True)
    return dst


def _make_silence_wav(dst: Path, dur_sec: float, sr: int = 48000) -> Path:
    n = int(round(dur_sec * sr))
    with wave.open(str(dst), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(np.zeros((n, 2), dtype="<i2").tobytes())
    return dst


def _write_native_project(proj_dir: Path, shot_cfg: dict) -> Path:
    proj_dir.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema_version": "3.1",
        "project_id": "v361_native_test",
        "track": "software",
        "fps": 60,
        "resolution": [160, 90],
        "audio_sample_rate": 48000,
        "shots": [shot_cfg],
    }
    fp = proj_dir / "film.json"
    fp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return fp


class NativeCaptureWindowAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ff, self.fp = _ffmpeg_and_ffprobe()
        self.tmp = Path(tempfile.mkdtemp(prefix="apf_v361_native_"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self._orig_disable = os.environ.get("APF_DISABLE_BLENDER")
        os.environ["APF_DISABLE_BLENDER"] = "1"
        self.addCleanup(self._restore_env)

    def _restore_env(self) -> None:
        if self._orig_disable is None:
            os.environ.pop("APF_DISABLE_BLENDER", None)
        else:
            os.environ["APF_DISABLE_BLENDER"] = self._orig_disable

    def test_single_gop_offset_window_controls(self) -> None:
        proj = self.tmp / "p_gop"
        proj.mkdir(parents=True, exist_ok=True)
        src = _make_pts_glitch_mp4(self.ff, proj / "pts.mp4", glitch_frame=190, shift_ticks=-600)

        cases = [
            ("start_clean", 0.0, 30, False),
            ("offset_bad", 3.0, 30, True),
            ("offset_clean", 4.0, 30, False),
            ("cover_bad", 0.0, 240, True),
        ]
        for label, ss, count, should_reject in cases:
            with self.subTest(label=label):
                fp = _write_native_project(proj, {
                    "id": label,
                    "kind": "native_capture",
                    "source_video": src.name,
                    "source_start_sec": ss,
                    "duration_frames": count,
                })
                out = self.tmp / f"out_{label}"
                compiled = plan_mod.compile_plan(fp, out)
                shot = compiled["shots"][0]
                if should_reject:
                    with self.assertRaises(ValueError) as ctx:
                        film_mod.import_native_capture(compiled, out, shot)
                    msg = str(ctx.exception)
                    self.assertIn(label, msg)
                    self.assertRegex(msg, r"(?i)(jitter|CFR/PTS|PTS stability)")
                    self.assertIn("10.0", msg)
                    self.assertIn("[", msg)
                else:
                    manifest = film_mod.import_native_capture(compiled, out, shot)
                    self.assertEqual(manifest["frame_count"], count)
                    audit = manifest["source_audit"]
                    self.assertEqual(audit["audit_version"], "3.6.1")
                    self.assertLessEqual(audit["max_pts_jitter_ms"], 0.01)
                    self.assertGreaterEqual(audit["probed_sample_count"], count)
                    self.assertIn("audited_window_sec", audit)
                    self.assertAlmostEqual(audit["audited_window_sec"][0], ss, places=3)
                    self.assertAlmostEqual(audit["audited_window_sec"][1], ss + count / 60.0, places=3)

    def test_boundary_adjacent_anomalies_do_not_pollute_clean_window(self) -> None:
        proj = self.tmp / "p_bounds"
        proj.mkdir(parents=True, exist_ok=True)
        # Window [3.0, 3.5) covers frames [180, 210) -> 178 before, 211 after, 180 inside start, 209 inside end
        for label, gframe, should_reject in [
            ("before_window", 178, False),
            ("after_window", 211, False),
            ("inside_window_near_end", 209, True),
        ]:
            with self.subTest(label=label):
                src = _make_pts_glitch_mp4(self.ff, proj / f"{label}.mp4", glitch_frame=gframe, shift_ticks=-600)
                fp = _write_native_project(proj, {
                    "id": label,
                    "kind": "native_capture",
                    "source_video": src.name,
                    "source_start_sec": 3.0,
                    "duration_frames": 30,
                })
                out = self.tmp / f"out_{label}"
                compiled = plan_mod.compile_plan(fp, out)
                if should_reject:
                    with self.assertRaises(ValueError) as ctx:
                        film_mod.import_native_capture(compiled, out, compiled["shots"][0])
                    self.assertRegex(str(ctx.exception), r"(?i)(jitter|CFR/PTS|PTS stability)")
                else:
                    manifest = film_mod.import_native_capture(compiled, out, compiled["shots"][0])
                    self.assertEqual(manifest["frame_count"], 30)
                    self.assertLessEqual(manifest["source_audit"]["max_pts_jitter_ms"], 0.01)

    def test_nonzero_stream_start_time_aligned_audit(self) -> None:
        proj = self.tmp / "p_nonzero"
        proj.mkdir(parents=True, exist_ok=True)
        # MKV with start_time=2.0s; frame 190 (3.1667s relative = 5.1667s absolute) shifted by -10ms
        # Use -fps_mode passthrough and -enc_time_base 1:60000 so FFmpeg preserves the exact -10ms PTS glitch.
        src_base = _make_pts_glitch_mp4(self.ff, proj / "nz_base.mp4", glitch_frame=190, shift_ticks=-600, duration_sec=5)
        src = proj / "nonzero.mkv"
        subprocess.run([
            self.ff, "-y", "-v", "error",
            "-i", str(src_base),
            "-c:v", "copy",
            "-output_ts_offset", "2.0",
            str(src),
        ], check=True)

        # Clean window [0.0, 0.5) relative -> [2.0, 2.5) absolute
        fp_clean = _write_native_project(proj, {
            "id": "nz_clean",
            "kind": "native_capture",
            "source_video": src.name,
            "source_start_sec": 0.0,
            "duration_frames": 30,
        })
        out_clean = self.tmp / "out_nz_clean"
        p_clean = plan_mod.compile_plan(fp_clean, out_clean)
        m_clean = film_mod.import_native_capture(p_clean, out_clean, p_clean["shots"][0])
        self.assertEqual(m_clean["frame_count"], 30)
        audit = m_clean["source_audit"]
        self.assertAlmostEqual(audit["time_origin_sec"], 2.0, places=2)
        self.assertAlmostEqual(audit["audited_window_sec"][0], 2.0, places=2)
        self.assertAlmostEqual(audit["audited_window_sec"][1], 2.5, places=2)

        # Bad window [3.0, 3.5) relative -> [5.0, 5.5) absolute (contains frame 190 -10ms shift)
        fp_bad = _write_native_project(proj, {
            "id": "nz_bad",
            "kind": "native_capture",
            "source_video": src.name,
            "source_start_sec": 3.0,
            "duration_frames": 30,
        })
        out_bad = self.tmp / "out_nz_bad"
        p_bad = plan_mod.compile_plan(fp_bad, out_bad)
        with self.assertRaises(ValueError) as ctx:
            film_mod.import_native_capture(p_bad, out_bad, p_bad["shots"][0])
        self.assertRegex(str(ctx.exception), r"(?i)(jitter|CFR/PTS|PTS stability)")
        self.assertIn("nz_bad", str(ctx.exception))

    def test_av_drift_rejection_and_explicit_boolean_override(self) -> None:
        proj = self.tmp / "p_av"
        proj.mkdir(parents=True, exist_ok=True)
        wav = _make_silence_wav(proj / "short.wav", 1.2)
        src = proj / "av_drift.mp4"
        subprocess.run([
            self.ff, "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=60:duration=2",
            "-i", str(wav),
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "libx264", "-bf", "0", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            str(src),
        ], check=True)

        fp_strict = _write_native_project(proj, {
            "id": "av_strict",
            "kind": "native_capture",
            "source_video": src.name,
            "source_start_sec": 0.0,
            "duration_frames": 30,
        })
        out_strict = self.tmp / "out_av_strict"
        p_strict = plan_mod.compile_plan(fp_strict, out_strict)
        with self.assertRaises(ValueError) as ctx:
            film_mod.import_native_capture(p_strict, out_strict, p_strict["shots"][0])
        self.assertIn("audio/video", str(ctx.exception).lower())

        fp_allow = _write_native_project(proj, {
            "id": "av_allow",
            "kind": "native_capture",
            "source_video": src.name,
            "source_start_sec": 0.0,
            "duration_frames": 30,
            "allow_av_drift": True,
        })
        out_allow = self.tmp / "out_av_allow"
        p_allow = plan_mod.compile_plan(fp_allow, out_allow)
        self.assertIs(p_allow["shots"][0]["allow_av_drift"], True)
        m_allow = film_mod.import_native_capture(p_allow, out_allow, p_allow["shots"][0])
        self.assertEqual(m_allow["frame_count"], 30)
        self.assertIn("allow_av_drift", m_allow["source_audit"]["exceptions_enabled"])

    def test_override_validation_strict_bool_and_unknown_allow_key(self) -> None:
        proj = self.tmp / "p_opts"
        proj.mkdir(parents=True, exist_ok=True)
        src = _make_pts_glitch_mp4(self.ff, proj / "clean.mp4", glitch_frame=500, shift_ticks=0, duration_sec=2)

        for key in ("allow_vfr", "allow_fps_resample", "allow_av_drift"):
            for bad_val in ("true", 1, 0, None):
                with self.subTest(key=key, bad_val=bad_val):
                    fp = _write_native_project(proj, {
                        "id": "bad_opt",
                        "kind": "native_capture",
                        "source_video": src.name,
                        "source_start_sec": 0.0,
                        "duration_frames": 10,
                        key: bad_val,
                    })
                    with self.assertRaises(ValueError) as ctx:
                        plan_mod.compile_plan(fp, self.tmp / "out_bad_opt")
                    self.assertIn(key, str(ctx.exception))

        fp_unk = _write_native_project(proj, {
            "id": "unk_opt",
            "kind": "native_capture",
            "source_video": src.name,
            "source_start_sec": 0.0,
            "duration_frames": 10,
            "allow_non_monotonic_pts": True,
        })
        with self.assertRaises(ValueError) as ctx:
            plan_mod.compile_plan(fp_unk, self.tmp / "out_unk_opt")
        self.assertIn("allow_non_monotonic_pts", str(ctx.exception))

    def test_non_monotonic_missing_and_uncovered_pts_rejected(self) -> None:
        proj = self.tmp / "p_mock"
        proj.mkdir(parents=True, exist_ok=True)
        src = _make_pts_glitch_mp4(self.ff, proj / "base.mp4", glitch_frame=500, shift_ticks=0, duration_sec=2)
        fp = _write_native_project(proj, {
            "id": "mock_shot",
            "kind": "native_capture",
            "source_video": src.name,
            "source_start_sec": 0.5,
            "duration_frames": 30,
        })
        out = self.tmp / "out_mock"
        compiled = plan_mod.compile_plan(fp, out)
        shot = compiled["shots"][0]

        stream_json = json.dumps({
            "streams": [{
                "index": 0, "codec_type": "video", "codec_name": "h264",
                "width": 160, "height": 90, "r_frame_rate": "60/1", "avg_frame_rate": "60/1",
                "start_time": "0.000000", "duration": "2.000000", "time_base": "1/60000",
            }],
            "format": {"duration": "2.000000", "start_time": "0.000000"},
        })

        def fake_check_output(cmd, *args, **kwargs):
            joined = " ".join(str(x) for x in cmd)
            if "frame=pts" in joined or "frame=pts_time" in joined:
                return current_frames_json
            return stream_json

        # 1. Missing PTS timestamps
        current_frames_json = json.dumps({"frames": [{"pts": None, "pts_time": "N/A"}] * 10})
        with mock.patch.object(subprocess, "check_output", side_effect=fake_check_output):
            with self.assertRaises(ValueError) as ctx:
                film_mod.import_native_capture(compiled, out, shot)
        self.assertIn("missing", str(ctx.exception).lower())

        # 2. Uncovered window (only returns [0.0, 0.2) when [0.5, 1.0) requested)
        early_frames = [{"pts": i * 1000, "pts_time": f"{i / 60.0:.6f}"} for i in range(12)]
        current_frames_json = json.dumps({"frames": early_frames})
        with mock.patch.object(subprocess, "check_output", side_effect=fake_check_output):
            with self.assertRaises(ValueError) as ctx:
                film_mod.import_native_capture(compiled, out, shot)
        msg = str(ctx.exception).lower()
        self.assertTrue("cover" in msg or "insufficient" in msg or "window" in msg, msg)

        # 3. Non-monotonic PTS
        nm_frames = [{"pts": i * 1000, "pts_time": f"{i / 60.0:.6f}"} for i in range(90)]
        nm_frames[45], nm_frames[46] = nm_frames[46], nm_frames[45]
        current_frames_json = json.dumps({"frames": nm_frames})
        with mock.patch.object(subprocess, "check_output", side_effect=fake_check_output):
            with self.assertRaises(ValueError) as ctx:
                film_mod.import_native_capture(compiled, out, shot)
        self.assertIn("non-monotonic", str(ctx.exception).lower())

    def test_legacy_cache_re_audited_repeat_hits_and_failure_preserves_old_output(self) -> None:
        proj = self.tmp / "p_cache"
        proj.mkdir(parents=True, exist_ok=True)
        src_clean = _make_pts_glitch_mp4(self.ff, proj / "clean.mp4", glitch_frame=500, shift_ticks=0, duration_sec=4)
        fp = _write_native_project(proj, {
            "id": "cache_shot",
            "kind": "native_capture",
            "source_video": src_clean.name,
            "source_start_sec": 0.0,
            "duration_frames": 30,
        })
        out = self.tmp / "out_cache"
        compiled = plan_mod.compile_plan(fp, out)
        shot = compiled["shots"][0]

        # First real import succeeds
        m1 = film_mod.import_native_capture(compiled, out, shot)
        seq_dir = out / shot["plate_rel_dir"]
        manifest_path = seq_dir / "capture_manifest.json"
        frame1_bytes = (seq_dir / "frame_0001.png").read_bytes()
        self.assertEqual(m1["source_audit"]["audit_version"], "3.6.1")

        # Simulate a legacy pre-v3.6.1 cache manifest sharing the same cache_key (missing audit_version)
        legacy = json.loads(manifest_path.read_text(encoding="utf-8"))
        legacy["source_audit"].pop("audit_version", None)
        legacy["source_audit"].pop("audited_window_sec", None)
        legacy["source_audit"].pop("probed_sample_count", None)
        manifest_path.write_text(json.dumps(legacy, indent=2), encoding="utf-8")

        m2 = film_mod.import_native_capture(compiled, out, shot)
        self.assertEqual(m2["source_audit"]["audit_version"], "3.6.1")
        refreshed = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(refreshed["source_audit"]["audit_version"], "3.6.1")

        # Repeat run with valid v3.6.1 manifest MUST hit cache (without calling ffprobe/ffmpeg)
        with mock.patch.object(subprocess, "check_output", side_effect=AssertionError("Should hit cache")), \
             mock.patch.object(subprocess, "run", side_effect=AssertionError("Should hit cache")):
            m3 = film_mod.import_native_capture(compiled, out, shot)
        self.assertEqual(m3["sequence_sha256"], m2["sequence_sha256"])

        # Now replace source with a bad-PTS clip at offset 3.0s while keeping same shot id/out dir
        src_bad = _make_pts_glitch_mp4(self.ff, proj / "bad.mp4", glitch_frame=190, shift_ticks=-600, duration_sec=5)
        fp_bad = _write_native_project(proj, {
            "id": "cache_shot",
            "kind": "native_capture",
            "source_video": src_bad.name,
            "source_start_sec": 3.0,
            "duration_frames": 30,
        })
        compiled_bad = plan_mod.compile_plan(fp_bad, out)
        with self.assertRaises(ValueError):
            film_mod.import_native_capture(compiled_bad, out, compiled_bad["shots"][0])

        # Previous valid frames and manifest MUST still be intact
        self.assertTrue(manifest_path.is_file())
        self.assertEqual((seq_dir / "frame_0001.png").read_bytes(), frame1_bytes)
        preserved = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(preserved["sequence_sha256"], m2["sequence_sha256"])

    def _frame_colors(self, seq_dir: Path) -> str:
        out = []
        for f in sorted(seq_dir.glob("frame_*.png")):
            with Image.open(f) as im:
                r, _g, b = im.convert("RGB").getpixel((80, 45))
                out.append("R" if r > 220 and b < 30 else ("B" if b > 220 and r < 30 else "?"))
        return "".join(out)

    def _make_red_blue_video(
        self,
        dst: Path,
        *,
        fps: int = 60,
        red_sec: float = 3.5,
        blue_sec: float = 1.5,
        shift_frame: int | None = None,
        shift_ticks: int = -600,
    ) -> Path:
        vf_chain = "[0:v][1:v]concat=n=2:v=1:a=0"
        if shift_frame is not None:
            vf_chain += f",settb=1/60000,setpts=PTS+({shift_ticks})*eq(N\\,{shift_frame})"
        elif fps == 60:
            vf_chain += ",settb=1/60000"
        vf_chain += "[v]"
        cmd = [
            self.ff, "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c=red:s=160x90:r={fps}:d={red_sec}",
            "-f", "lavfi", "-i", f"color=c=blue:s=160x90:r={fps}:d={blue_sec}",
            "-filter_complex", vf_chain,
            "-map", "[v]", "-c:v", "libx264", "-bf", "0", "-g", "600", "-sc_threshold", "0",
        ]
        if fps == 60:
            cmd.extend(["-enc_time_base", "1:60000", "-fps_mode", "passthrough"])
        cmd.append(str(dst))
        subprocess.run(cmd, check=True)
        return dst

    def test_boundary_shift_strict_rejects_and_allow_vfr_never_bleeds_past_window_end(self) -> None:
        proj = self.tmp / "p_bnd_bleed"
        proj.mkdir(parents=True, exist_ok=True)
        norm = self._make_red_blue_video(proj / "norm.mp4", fps=60, red_sec=3.5, blue_sec=1.5)
        bnd = self._make_red_blue_video(proj / "bnd.mp4", fps=60, red_sec=3.5, blue_sec=1.5, shift_frame=180, shift_ticks=-600)

        # Clean control: [3.0, 3.5) -> 30 red frames, 30 probed samples, jitter ~0ms
        fp_norm = _write_native_project(proj, {
            "id": "t", "kind": "native_capture", "source_video": norm.name,
            "source_start_sec": 3.0, "duration_frames": 30,
        })
        out_shared = self.tmp / "out_bnd_shared"
        p_norm = plan_mod.compile_plan(fp_norm, out_shared)
        m_norm = film_mod.import_native_capture(p_norm, out_shared, p_norm["shots"][0])
        self.assertEqual(m_norm["source_audit"]["probed_sample_count"], 30)
        self.assertLessEqual(m_norm["source_audit"]["max_pts_jitter_ms"], 0.01)
        self.assertEqual(self._frame_colors(out_shared / "ui_captures" / "t"), "R" * 30)
        good_manifest = (out_shared / "ui_captures" / "t" / "capture_manifest.json").read_text(encoding="utf-8")

        # Strict boundary glitch: frame 180 shifted to 2.990s -> MUST reject & preserve prior valid output
        fp_strict = _write_native_project(proj, {
            "id": "t", "kind": "native_capture", "source_video": bnd.name,
            "source_start_sec": 3.0, "duration_frames": 30,
        })
        p_strict = plan_mod.compile_plan(fp_strict, out_shared)
        with self.assertRaises(ValueError) as ctx:
            film_mod.import_native_capture(p_strict, out_shared, p_strict["shots"][0])
        msg = str(ctx.exception)
        self.assertIn("'t'", msg)
        self.assertRegex(msg, r"(?i)(coverage|PTS|window|jitter)")
        self.assertEqual((out_shared / "ui_captures" / "t" / "capture_manifest.json").read_text(encoding="utf-8"), good_manifest)
        self.assertEqual(self._frame_colors(out_shared / "ui_captures" / "t"), "R" * 30)

        # Even with allow_vfr=True, extraction MUST NOT pull frame 210 (blue at 3.500s) into [3.0, 3.5)!
        fp_allow = _write_native_project(proj, {
            "id": "t", "kind": "native_capture", "source_video": bnd.name,
            "source_start_sec": 3.0, "duration_frames": 30, "allow_vfr": True,
        })
        out_allow = self.tmp / "out_bnd_allow"
        p_allow = plan_mod.compile_plan(fp_allow, out_allow)
        m_allow = film_mod.import_native_capture(p_allow, out_allow, p_allow["shots"][0])
        self.assertIn("allow_vfr", m_allow["source_audit"]["exceptions_enabled"])
        self.assertEqual(self._frame_colors(out_allow / "ui_captures" / "t"), "R" * 30)

    def test_resample_different_source_fps_and_non_aligned_start_never_bleed_past_window(self) -> None:
        proj = self.tmp / "p_resamp"
        proj.mkdir(parents=True, exist_ok=True)
        for src_fps in (30, 24):
            with self.subTest(src_fps=src_fps):
                src = self._make_red_blue_video(proj / f"src_{src_fps}.mp4", fps=src_fps, red_sec=3.5, blue_sec=1.5)
                fp = _write_native_project(proj, {
                    "id": "t", "kind": "native_capture", "source_video": src.name,
                    "source_start_sec": 3.0, "duration_frames": 30,
                    "expected_source_fps": 60, "allow_fps_resample": True,
                })
                out = self.tmp / f"out_resamp_{src_fps}"
                p = plan_mod.compile_plan(fp, out)
                film_mod.import_native_capture(p, out, p["shots"][0])
                self.assertEqual(self._frame_colors(out / "ui_captures" / "t"), "R" * 30)

        # Clean 60fps red [0, 3.505) + blue [3.505, 5.0) with non-aligned start 3.005s
        src_na = self._make_red_blue_video(proj / "src_na.mp4", fps=60, red_sec=3.505, blue_sec=1.5)
        for label, ss, exp_color in [
            ("non_aligned", 3.005, "R" * 30),
            ("adjacent_before", 2.5, "R" * 30),
            ("adjacent_after", 3.505, "B" * 30),
        ]:
            with self.subTest(label=label):
                fp = _write_native_project(proj, {
                    "id": "t", "kind": "native_capture", "source_video": src_na.name,
                    "source_start_sec": ss, "duration_frames": 30,
                })
                out = self.tmp / f"out_{label}"
                p = plan_mod.compile_plan(fp, out)
                film_mod.import_native_capture(p, out, p["shots"][0])
                self.assertEqual(self._frame_colors(out / "ui_captures" / "t"), exp_color)

        # Non-zero start_time=2.0s MKV red [2.0, 5.5) + blue [5.5, 7.0) at relative ss=3.0 ([5.0, 5.5))
        norm60 = self._make_red_blue_video(proj / "norm60.mp4", fps=60, red_sec=3.5, blue_sec=1.5)
        nz_mkv = proj / "nz_rb.mkv"
        subprocess.run([self.ff, "-y", "-v", "error", "-i", str(norm60), "-c:v", "copy", "-output_ts_offset", "2.0", str(nz_mkv)], check=True)
        fp_nz = _write_native_project(proj, {
            "id": "t", "kind": "native_capture", "source_video": nz_mkv.name,
            "source_start_sec": 3.0, "duration_frames": 30,
        })
        out_nz = self.tmp / "out_nz_rb"
        p_nz = plan_mod.compile_plan(fp_nz, out_nz)
        film_mod.import_native_capture(p_nz, out_nz, p_nz["shots"][0])
        self.assertEqual(self._frame_colors(out_nz / "ui_captures" / "t"), "R" * 30)

    def test_dual_video_stream_default_disposition_binds_same_stream_and_invalidates_old_cache(self) -> None:
        proj = self.tmp / "p_dual"
        proj.mkdir(parents=True, exist_ok=True)
        red_src = proj / "red60.mp4"
        blue_src = proj / "blue30.mp4"
        dual_src = proj / "dual2.mp4"
        subprocess.run([
            self.ff, "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=160x90:r=60:d=1",
            "-c:v", "libx264", "-bf", "0", str(red_src),
        ], check=True)
        subprocess.run([
            self.ff, "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=30:d=1",
            "-c:v", "libx264", "-bf", "0", str(blue_src),
        ], check=True)
        subprocess.run([
            self.ff, "-y", "-v", "error", "-i", str(red_src), "-i", str(blue_src),
            "-map", "0:v:0", "-map", "1:v:0", "-c", "copy",
            "-disposition:v:0", "0", "-disposition:v:1", "default",
            str(dual_src),
        ], check=True)

        doc = {
            "schema_version": "3.1",
            "project_id": "dual_test",
            "track": "software",
            "fps": 60,
            "resolution": [160, 90],
            "audio_sample_rate": 48000,
            "shots": [{
                "id": "t", "kind": "native_capture", "source_video": dual_src.name,
                "source_start_sec": 0.0, "duration_frames": 30,
            }],
            "edit": {
                "master_id": "dual_m",
                "clips": [{"clip_id": "c0", "source_kind": "shot", "source_id": "t", "src_start_frame": 0, "src_end_frame": 30}],
                "audio": {"mode": "passthrough", "source_path": "bed.wav"},
            },
        }
        _make_silence_wav(proj / "bed.wav", 0.5)
        fp = proj / "film.json"
        fp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        out = self.tmp / "out_dual"
        compiled = plan_mod.compile_plan(fp, out)
        shot = compiled["shots"][0]

        # Seed a stale pre-round-2 (rev1) cache containing 30 BLUE frames with matching cache_key
        seq_dir = out / shot["plate_rel_dir"]
        seq_dir.mkdir(parents=True, exist_ok=True)
        for i in range(1, 31):
            Image.new("RGB", (160, 90), (0, 0, 255)).save(seq_dir / f"frame_{i:04d}.png")
        stale_manifest = {
            "shot_id": "t", "shot_kind": "native_capture",
            "cache_key": shot["cache_key"], "width": 160, "height": 90, "fps": 60,
            "frame_count": 30, "sequence_sha256": "stale_blue_sha",
            "source_audit": {
                "kind": "native_capture", "audit_version": "3.6.1",
                "audited_window_sec": [0.0, 0.5], "probed_sample_count": 30,
                "actual_fps": 60.0,
            },
        }
        (seq_dir / "capture_manifest.json").write_text(json.dumps(stale_manifest, indent=2), encoding="utf-8")
        stale_edit_key = assemble_edit.video_clips_cache_key(compiled, clean_plate=False, out_dir=out)

        # Re-run MUST invalidate stale blue cache and extract v:0 (RED, 60fps)
        m = film_mod.import_native_capture(compiled, out, shot)
        audit = m["source_audit"]
        self.assertEqual(audit["audit_revision"], plan_mod.NATIVE_CAPTURE_AUDIT_REVISION)
        self.assertEqual(audit["selected_video_stream_index"], 0)
        self.assertEqual(audit["selected_video_stream_spec"], "0:v:0")
        self.assertEqual(audit["video_stream_count"], 2)
        self.assertEqual(audit["actual_fps"], 60.0)
        self.assertEqual(self._frame_colors(seq_dir), "R" * 30)

        fresh_edit_key = assemble_edit.video_clips_cache_key(compiled, clean_plate=False, out_dir=out)
        self.assertNotEqual(stale_edit_key, fresh_edit_key)

        # Repeat run MUST hit cache cleanly (zero subprocess calls)
        with mock.patch.object(subprocess, "check_output", side_effect=AssertionError("Should hit cache")), \
             mock.patch.object(subprocess, "run", side_effect=AssertionError("Should hit cache")):
            m_hit = film_mod.import_native_capture(compiled, out, shot)
        self.assertEqual(m_hit["sequence_sha256"], m["sequence_sha256"])

    def _decode_frame_ids(self, seq_dir: Path) -> list[int]:
        ids = []
        for fp in sorted(seq_dir.glob("frame_*.png")):
            with Image.open(fp) as im:
                arr = np.asarray(im.convert("RGB"))
            val = 0
            for bit in range(9):
                x0 = 4 + bit * 17
                if arr[25:45, x0 + 2:x0 + 10].mean() > 128:
                    val |= (1 << bit)
            ids.append(val)
        return ids

    def test_ceil_ticks_exact_half_open_boundaries(self) -> None:
        self.assertEqual(film_mod._ceil_ticks(Fraction(3000, 1)), 3000)
        self.assertEqual(film_mod._ceil_ticks(Fraction("3000.45")), 3001)
        self.assertEqual(film_mod._ceil_ticks(Fraction("3000.0000000001")), 3000)
        self.assertEqual(film_mod._ceil_ticks(Fraction(184, 60) * 60000), 184000)
        self.assertEqual(film_mod._ceil_ticks(Fraction(182, 60) * 1000), 3034)
        self.assertEqual(film_mod._ceil_ticks(Fraction("-1500.4")), -1500)
        self.assertEqual(film_mod._ceil_ticks(Fraction("-1500.0")), -1500)
        self.assertEqual(film_mod._ceil_ticks(Fraction(0, 1)), 0)

    def test_mkv_ms_timebase_boundaries_and_exact_frame_identities(self) -> None:
        proj = self.tmp / "p_mkv_tb"
        proj.mkdir(parents=True, exist_ok=True)
        # Synthesize 300-frame 60fps MKV (time_base=1/1000):
        # frames 0..180 have red bottom strip, frames 181..299 have blue bottom strip,
        # and every frame encodes its 9-bit binary index n in the upper band.
        raw_frames = np.zeros((300, 90, 160, 3), dtype=np.uint8)
        for n in range(300):
            if n <= 180:
                raw_frames[n, 60:86, 10:150] = (240, 20, 20)
            else:
                raw_frames[n, 60:86, 10:150] = (20, 20, 240)
            for bit in range(9):
                if (n >> bit) & 1:
                    x0 = 4 + bit * 17
                    raw_frames[n, 20:50, x0:x0 + 12, :] = 250
        src = proj / "mark.mkv"
        subprocess.run([
            self.ff, "-y", "-v", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "160x90", "-r", "60", "-i", "-",
            "-c:v", "libx264", "-crf", "10", "-bf", "0", "-g", "600", "-sc_threshold", "0",
            str(src),
        ], input=raw_frames.tobytes(), check=True)

        def _bottom_colors(seq_dir: Path) -> str:
            out = []
            for fp in sorted(seq_dir.glob("frame_*.png")):
                with Image.open(fp) as im:
                    r, _g, b = im.convert("RGB").getpixel((80, 73))
                    out.append("R" if r > 180 and b < 80 else ("B" if b > 180 and r < 80 else "?"))
            return "".join(out)

        cases = [
            ("left", 3.00045, list(range(181, 211)), "B" * 30, [3001, 3501]),
            ("aligned", 182 / 60, list(range(183, 213)), "B" * 30, [3034, 3534]),
            ("control", 3.005, list(range(181, 211)), "B" * 30, [3005, 3505]),
            ("exact_3", 3.0, list(range(180, 210)), "R" + "B" * 29, [3000, 3500]),
        ]
        for label, ss, exp_ids, exp_colors, exp_pts_range in cases:
            with self.subTest(label=label):
                fp = _write_native_project(proj, {
                    "id": "mark", "kind": "native_capture", "source_video": src.name,
                    "source_start_sec": ss, "duration_frames": 30,
                })
                out = self.tmp / f"out_tb_{label}"
                p = plan_mod.compile_plan(fp, out)
                m = film_mod.import_native_capture(p, out, p["shots"][0])
                audit = m["source_audit"]
                self.assertEqual(audit["audit_revision"], 3)
                self.assertEqual(audit["audited_pts_range"], exp_pts_range)
                self.assertEqual(audit["probed_sample_count"], 30)
                seq_dir = out / "ui_captures" / "mark"
                self.assertEqual(self._decode_frame_ids(seq_dir), exp_ids)
                self.assertEqual(_bottom_colors(seq_dir), exp_colors)

        # Non-zero start_time=2.0s MKV copy: exact identity on left & aligned
        nz_src = proj / "mark_nz.mkv"
        subprocess.run([self.ff, "-y", "-v", "error", "-i", str(src), "-c:v", "copy", "-output_ts_offset", "2.0", str(nz_src)], check=True)
        for label, ss, exp_ids, exp_pts_range in [
            ("nz_left", 3.00045, list(range(181, 211)), [5001, 5501]),
            ("nz_aligned", 182 / 60, list(range(183, 213)), [5034, 5534]),
        ]:
            with self.subTest(label=label):
                fp = _write_native_project(proj, {
                    "id": "mark", "kind": "native_capture", "source_video": nz_src.name,
                    "source_start_sec": ss, "duration_frames": 30,
                })
                out = self.tmp / f"out_tb_{label}"
                p = plan_mod.compile_plan(fp, out)
                m = film_mod.import_native_capture(p, out, p["shots"][0])
                self.assertEqual(m["source_audit"]["audited_pts_range"], exp_pts_range)
                self.assertEqual(self._decode_frame_ids(out / "ui_captures" / "mark"), exp_ids)

        # rev2 stale cache invalidation in same output dir for `left`
        fp_left = _write_native_project(proj, {
            "id": "mark", "kind": "native_capture", "source_video": src.name,
            "source_start_sec": 3.00045, "duration_frames": 30,
        })
        out_mig = self.tmp / "out_tb_rev2_mig"
        p_left = plan_mod.compile_plan(fp_left, out_mig)
        shot_left = p_left["shots"][0]
        seq_mig = out_mig / shot_left["plate_rel_dir"]
        seq_mig.mkdir(parents=True, exist_ok=True)
        for i in range(1, 31):
            Image.new("RGB", (160, 90), (240, 20, 20) if i == 1 else (20, 20, 240)).save(seq_mig / f"frame_{i:04d}.png")
        rev2_manifest = {
            "shot_id": "mark", "shot_kind": "native_capture",
            "cache_key": shot_left["cache_key"], "width": 160, "height": 90, "fps": 60,
            "frame_count": 30, "sequence_sha256": "stale_rev2_sha",
            "source_audit": {
                "kind": "native_capture", "audit_version": "3.6.1", "audit_revision": 2,
                "selected_video_stream_index": 0, "selected_video_stream_spec": "0:v:0",
                "audited_window_sec": [3.00045, 3.50045], "probed_sample_count": 30,
                "probed_pts_first_sec": 3.017,
            },
        }
        (seq_mig / "capture_manifest.json").write_text(json.dumps(rev2_manifest, indent=2), encoding="utf-8")

        m_mig = film_mod.import_native_capture(p_left, out_mig, shot_left)
        self.assertEqual(m_mig["source_audit"]["audit_revision"], 3)
        self.assertEqual(m_mig["source_audit"]["audited_pts_range"], [3001, 3501])
        self.assertEqual(self._decode_frame_ids(seq_mig), list(range(181, 211)))
        self.assertEqual(_bottom_colors(seq_mig), "B" * 30)

        with mock.patch.object(subprocess, "check_output", side_effect=AssertionError("Should hit cache")), \
             mock.patch.object(subprocess, "run", side_effect=AssertionError("Should hit cache")):
            m_hit = film_mod.import_native_capture(p_left, out_mig, shot_left)
        self.assertEqual(m_hit["sequence_sha256"], m_mig["sequence_sha256"])


if __name__ == "__main__":
    unittest.main()
