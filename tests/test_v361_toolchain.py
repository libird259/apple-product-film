"""Regression tests for apple-product-film v3.6.1 toolchain probing and version/docs sync."""
from __future__ import annotations

from pathlib import Path
from unittest import mock
import json
import os
import subprocess
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import detect_toolchain  # noqa: E402


class ToolchainProbeTests(unittest.TestCase):
    def _run_probe_cli(self, *args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", **(env_extra or {})}
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "detect_toolchain.py"), *args],
            cwd=REPO_ROOT, env=env, capture_output=True, text=True, encoding="utf-8",
        )

    def test_exact_ffmpeg_codec_matching_mocked_lists(self) -> None:
        # Case 1: Only libx264rgb + aac, no libx264, no exr
        enc_only_rgb = (
            "Encoders:\n"
            " V....D libx264rgb           libx264 H.264 RGB (codec h264)\n"
            " A....D aac                  AAC (Advanced Audio Coding)\n"
        )
        dec_none = "Decoders:\n VFS..D h264                 H.264\n"

        def fake_ff_rgb(cmd, *args, **kwargs):
            if "-encoders" in cmd:
                return enc_only_rgb
            if "-decoders" in cmd:
                return dec_none
            raise AssertionError(f"Unexpected cmd: {cmd}")

        with mock.patch.object(subprocess, "check_output", side_effect=fake_ff_rgb):
            cap = detect_toolchain.probe_ffmpeg_encoders("ffmpeg")
        self.assertEqual(cap["status"], "available")
        self.assertFalse(cap["has_libx264"])
        self.assertTrue(cap["has_aac"])
        self.assertFalse(cap["has_exr_encode"])
        self.assertFalse(cap["has_exr_decode"])
        self.assertFalse(cap["has_exr"])

        # Verify collect_report marks encode & assemble False when libx264 missing
        with mock.patch.object(detect_toolchain, "find_ffmpeg", return_value="ffmpeg"), \
             mock.patch.object(detect_toolchain, "find_ffprobe", return_value="ffprobe"), \
             mock.patch.object(detect_toolchain, "find_chrome", return_value="chrome"), \
             mock.patch.object(detect_toolchain.shutil, "which", return_value="node"), \
             mock.patch.object(detect_toolchain.platform, "platform", return_value="Windows-test"), \
             mock.patch.object(subprocess, "check_output", side_effect=fake_ff_rgb):
            rep = detect_toolchain.collect_report(include_blender=False, track="software")
        self.assertFalse(rep["stage_readiness"]["encode"])
        self.assertFalse(rep["stage_readiness"]["assemble"])

        # Case 2: libx264 + aac + exr decode only
        enc_x264_aac = (
            "Encoders:\n"
            " V....D libx264              libx264 H.264\n"
            " A....D aac                  AAC\n"
        )
        dec_exr = "Decoders:\n VFS..D exr                  OpenEXR image\n"

        def fake_ff_exr_dec(cmd, *args, **kwargs):
            return enc_x264_aac if "-encoders" in cmd else dec_exr

        with mock.patch.object(subprocess, "check_output", side_effect=fake_ff_exr_dec):
            cap2 = detect_toolchain.probe_ffmpeg_encoders("ffmpeg")
        self.assertTrue(cap2["has_libx264"])
        self.assertTrue(cap2["has_aac"])
        self.assertTrue(cap2["has_exr_decode"])
        self.assertFalse(cap2["has_exr_encode"])
        self.assertEqual(cap2["capabilities"]["exr_decode"], "available")
        self.assertEqual(cap2["capabilities"]["exr_encode"], "unavailable")

        # Case 3: libx264 without aac -> encode True, assemble False
        enc_no_aac = "Encoders:\n V....D libx264              libx264 H.264\n"

        def fake_ff_no_aac(cmd, *args, **kwargs):
            return enc_no_aac if "-encoders" in cmd else dec_none

        with mock.patch.object(detect_toolchain, "find_ffmpeg", return_value="ffmpeg"), \
             mock.patch.object(detect_toolchain, "find_ffprobe", return_value="ffprobe"), \
             mock.patch.object(detect_toolchain, "find_chrome", return_value="chrome"), \
             mock.patch.object(detect_toolchain.shutil, "which", return_value="node"), \
             mock.patch.object(detect_toolchain.platform, "platform", return_value="Windows-test"), \
             mock.patch.object(subprocess, "check_output", side_effect=fake_ff_no_aac):
            rep3 = detect_toolchain.collect_report(include_blender=False, track="software")
        self.assertTrue(rep3["stage_readiness"]["encode"])
        self.assertFalse(rep3["stage_readiness"]["assemble"])
        self.assertFalse(rep3["ffmpeg"]["has_aac"])

        # Case 4: subprocess failure -> probe_failed and strict False booleans
        with mock.patch.object(subprocess, "check_output", side_effect=RuntimeError("boom")):
            cap4 = detect_toolchain.probe_ffmpeg_encoders("ffmpeg")
        self.assertEqual(cap4["status"], "probe_failed")
        self.assertFalse(cap4["has_libx264"])
        self.assertFalse(cap4["has_aac"])
        self.assertFalse(cap4["has_exr"])

    def test_blender_disabled_software_check_vs_explicit_require_stage(self) -> None:
        env = {"APF_DISABLE_BLENDER": "1"}

        # Normal software check passes and NEVER reports render_final_optix as True
        p_ok = self._run_probe_cli("--track", "software", env_extra=env)
        self.assertEqual(p_ok.returncode, 0, p_ok.stderr)
        rep = json.loads(p_ok.stdout)
        self.assertIs(rep["stage_readiness"]["render_final_optix"], False)
        self.assertIs(rep["stage_readiness"]["render_preview"], False)
        self.assertEqual(rep["stage_status"]["render_final_optix"]["status"], "skipped")
        self.assertIs(rep["stage_status"]["render_final_optix"]["required_for_track"], False)
        self.assertTrue(rep["stage_readiness"]["encode"])
        self.assertTrue(rep["stage_readiness"]["assemble"])
        self.assertIs(rep["track_ready"], True)

        # Explicit --require-stage render_final_optix MUST fail when Blender skipped/disabled
        for track, stage in [
            ("software", "render_final_optix"),
            ("software", "render_preview"),
            ("hardware", "render_final_optix"),
        ]:
            with self.subTest(track=track, stage=stage):
                p_req = self._run_probe_cli("--track", track, "--require-stage", stage, env_extra=env)
                self.assertNotEqual(p_req.returncode, 0, f"Expected failure for {track} --require-stage {stage}")
                combined = p_req.stderr + p_req.stdout
                self.assertIn(stage, combined)

        # Software --require-stage encode & assemble succeed without Blender or EXR
        for stage in ("encode", "assemble"):
            p_sw = self._run_probe_cli("--track", "software", "--require-stage", stage, env_extra=env)
            self.assertEqual(p_sw.returncode, 0, p_sw.stderr + p_sw.stdout)

    def test_version_and_docs_consistency(self) -> None:
        pkg = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["version"], "3.6.1")

        p_ver = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "film.py"), "--version"],
            cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(p_ver.returncode, 0)
        self.assertIn("v3.6.1", p_ver.stdout + p_ver.stderr)

        for doc_name in ("SKILL.md", "README.md", "README.en.md"):
            lines = (REPO_ROOT / doc_name).read_text(encoding="utf-8").splitlines()
            heading = next((ln for ln in lines if ln.startswith("# ")), "")
            self.assertIn("v3.6.1", heading.split(), f"{doc_name} H1 missing v3.6.1: {heading}")

        for readme in ("README.md", "README.en.md"):
            txt = (REPO_ROOT / readme).read_text(encoding="utf-8")
            self.assertIn("`fade`", txt, f"{readme} missing `fade` transition kind")

        p_help = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "film.py"), "--help"],
            cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(p_help.returncode, 0)
        self.assertIn("--pat-a", p_help.stdout)
        self.assertIn("--pat-b", p_help.stdout)


if __name__ == "__main__":
    unittest.main()
