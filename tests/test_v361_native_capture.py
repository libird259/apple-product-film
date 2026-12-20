"""Regression tests for apple-product-film v3.6.1 native_capture actual-window PTS audit."""
from __future__ import annotations

from pathlib import Path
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
import film as film_mod  # noqa: E402
import plan as plan_mod  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
