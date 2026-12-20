"""Regression tests for apple-product-film v3.6.1 portal_bridge sequence integrity and CLI passthrough."""
from __future__ import annotations

from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import portal_bridge  # noqa: E402


def _write_rgb(path: Path, rgb: tuple[int, int, int], size: tuple[int, int] = (32, 18)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, rgb).save(path)
    return path


def _read_mean_rgb(path: Path) -> np.ndarray:
    with Image.open(path) as im:
        return np.asarray(im.convert("RGB"), dtype=np.float32).mean(axis=(0, 1))


class PortalBridgeIntegrityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="apf_v361_portal_"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "APF_DISABLE_BLENDER": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "film.py"), "portal-bridge", *args],
            cwd=REPO_ROOT, env=env, capture_output=True, text=True, encoding="utf-8",
        )

    def test_gap_in_a_fails_before_write_and_names_missing_frame(self) -> None:
        dir_a = self.tmp / "a_gap"
        dir_b = self.tmp / "b_ok"
        out = self.tmp / "out_gap_a"
        for i in (1, 2, 4):
            _write_rgb(dir_a / f"display_{i:04d}.png", (20 * i, 10, 10))
        for i in (1, 2, 3, 4):
            _write_rgb(dir_b / f"frame_{i:04d}.png", (10, 20 * i, 10))

        with self.assertRaises(ValueError) as ctx:
            portal_bridge.build_portal_bridge(
                dir_a, dir_b, out, direction="3d_to_software", handoff_frames=2, width=32, height=18,
            )
        msg = str(ctx.exception)
        self.assertIn("dir_a", msg)
        self.assertIn("3", msg)
        self.assertIn("4", msg)
        self.assertFalse((out / "portal_manifest.json").exists())
        self.assertFalse((out / "frame_0001.png").exists())

    def test_gap_in_b_fails_before_write_and_names_missing_frame(self) -> None:
        dir_a = self.tmp / "a_ok"
        dir_b = self.tmp / "b_gap"
        out = self.tmp / "out_gap_b"
        for i in (1, 2, 3, 4):
            _write_rgb(dir_a / f"display_{i:04d}.png", (20 * i, 10, 10))
        for i in (1, 2, 4):
            _write_rgb(dir_b / f"frame_{i:04d}.png", (10, 20 * i, 10))

        with self.assertRaises(ValueError) as ctx:
            portal_bridge.build_portal_bridge(
                dir_a, dir_b, out, direction="3d_to_software", handoff_frames=2, width=32, height=18,
            )
        msg = str(ctx.exception)
        self.assertIn("dir_b", msg)
        self.assertIn("3", msg)
        self.assertFalse((out / "portal_manifest.json").exists())

    def test_missing_first_frame_does_not_fallback_to_poster_jpg(self) -> None:
        dir_a = self.tmp / "a_no_first"
        dir_b = self.tmp / "b_ok"
        out = self.tmp / "out_no_first"
        for i in (2, 3, 4):
            _write_rgb(dir_a / f"display_{i:04d}.png", (200, 10, 10))
        _write_rgb(dir_a / "poster.jpg", (255, 255, 0))
        for i in (1, 2, 3, 4):
            _write_rgb(dir_b / f"frame_{i:04d}.png", (10, 200, 10))

        with self.assertRaises(ValueError) as ctx:
            portal_bridge.build_portal_bridge(
                dir_a, dir_b, out, direction="3d_to_software", handoff_frames=2, width=32, height=18,
            )
        msg = str(ctx.exception)
        self.assertIn("dir_a", msg)
        self.assertIn("1", msg)
        self.assertNotIn("poster.jpg", msg)
        self.assertFalse((out / "portal_manifest.json").exists())

    def test_stray_images_ignored_and_total_frames_and_pixels_verified(self) -> None:
        dir_a = self.tmp / "a_stray"
        dir_b = self.tmp / "b_stray"
        out = self.tmp / "out_stray"
        for i in range(1, 5):
            _write_rgb(dir_a / f"display_{i:04d}.png", (240, 20, 20) if i == 1 else (180, 40, 40))
        _write_rgb(dir_a / "poster.jpg", (255, 255, 255))
        _write_rgb(dir_a / "thumb.png", (0, 255, 255))
        for i in range(1, 5):
            _write_rgb(dir_b / f"frame_{i:04d}.png", (20, 20, 240) if i == 4 else (40, 40, 180))
        _write_rgb(dir_b / "preview_sheet.png", (255, 0, 255))

        m = portal_bridge.build_portal_bridge(
            dir_a, dir_b, out, direction="3d_to_software", handoff_frames=2, width=32, height=18,
        )
        # 4 + 4 - 2 = 6
        self.assertEqual(m["total_frames"], 6)
        self.assertEqual(m["lead_frames"], 2)
        self.assertEqual(m["tail_frames"], 2)
        self.assertEqual(m["source_frame_map"]["dir_a_total_frames"], 4)
        self.assertEqual(m["source_frame_map"]["dir_b_total_frames"], 4)
        np.testing.assert_allclose(_read_mean_rgb(out / "frame_0001.png"), [240, 20, 20], atol=1.0)
        np.testing.assert_allclose(_read_mean_rgb(out / "frame_0006.png"), [20, 20, 240], atol=1.0)
        self.assertFalse(m["sequence_validation"]["dir_a"]["tail_completeness_verified"])

    def test_corrupt_and_single_frame_preserve_existing_valid_output(self) -> None:
        dir_a = self.tmp / "a_good"
        dir_b = self.tmp / "b_good"
        out = self.tmp / "out_preserved"
        for i in (1, 2, 3):
            _write_rgb(dir_a / f"display_{i:04d}.png", (220, 0, 0))
            _write_rgb(dir_b / f"frame_{i:04d}.png", (0, 0, 220))
        m_good = portal_bridge.build_portal_bridge(
            dir_a, dir_b, out, direction="3d_to_software", handoff_frames=2, width=32, height=18,
        )
        orig_manifest = (out / "portal_manifest.json").read_text(encoding="utf-8")
        orig_frame1 = (out / "frame_0001.png").read_bytes()
        self.assertEqual(m_good["total_frames"], 4)

        # Corrupt image in dir_b
        dir_b_bad = self.tmp / "b_corrupt"
        _write_rgb(dir_b_bad / "frame_0001.png", (0, 0, 200))
        (dir_b_bad / "frame_0002.png").write_bytes(b"not-a-valid-png")
        with self.assertRaises(ValueError) as ctx_corrupt:
            portal_bridge.build_portal_bridge(
                dir_a, dir_b_bad, out, direction="3d_to_software", handoff_frames=2, width=32, height=18,
            )
        self.assertIn("frame_0002.png", str(ctx_corrupt.exception))
        self.assertEqual((out / "portal_manifest.json").read_text(encoding="utf-8"), orig_manifest)
        self.assertEqual((out / "frame_0001.png").read_bytes(), orig_frame1)

        # Single-frame input
        dir_a_one = self.tmp / "a_one"
        _write_rgb(dir_a_one / "display_0001.png", (200, 0, 0))
        with self.assertRaises(ValueError) as ctx_one:
            portal_bridge.build_portal_bridge(
                dir_a_one, dir_b, out, direction="3d_to_software", handoff_frames=2, width=32, height=18,
            )
        self.assertIn("at least 2", str(ctx_one.exception).lower())
        self.assertEqual((out / "portal_manifest.json").read_text(encoding="utf-8"), orig_manifest)
        self.assertEqual((out / "frame_0001.png").read_bytes(), orig_frame1)

    def test_minimum_valid_two_frames_and_reverse_direction_cli(self) -> None:
        # Shortest valid 2-frame bridge: A=2, B=2, handoff=2 -> total=2
        dir_a = self.tmp / "a_rev_2"
        dir_b = self.tmp / "b_rev_2"
        out = self.tmp / "out_rev_2"
        for i in (1, 2):
            _write_rgb(dir_a / f"frame_{i:04d}.png", (0, 220, 0))
            _write_rgb(dir_b / f"display_{i:04d}.png", (0, 0, 220))

        proc = self._run_cli(
            "--dir-a", str(dir_a), "--dir-b", str(dir_b), "--out", str(out),
            "--direction", "software_to_3d", "--handoff-frames", "2", "--width", "32", "--height", "18",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        m = json.loads((out / "portal_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(m["total_frames"], 2)
        self.assertEqual(m["direction"], "software_to_3d")
        self.assertEqual(m["pat_a"], "frame_%04d.png")
        self.assertEqual(m["pat_b"], "display_%04d.png")

    def test_cli_forwards_custom_patterns_and_rejects_ambiguous_dir(self) -> None:
        dir_a = self.tmp / "a_custom"
        dir_b = self.tmp / "b_custom"
        out = self.tmp / "out_custom"
        for i in (1, 2, 3):
            _write_rgb(dir_a / f"shot_{i:04d}.png", (200, 50, 50))
            _write_rgb(dir_b / f"ui_{i:04d}.png", (50, 50, 200))

        proc = self._run_cli(
            "--dir-a", str(dir_a), "--dir-b", str(dir_b), "--out", str(out),
            "--pat-a", "shot_%04d.png", "--pat-b", "ui_%04d.png",
            "--handoff-frames", "2", "--width", "32", "--height", "18",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        m = json.loads((out / "portal_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(m["total_frames"], 4)
        self.assertEqual(m["pat_a"], "shot_%04d.png")
        self.assertEqual(m["pat_b"], "ui_%04d.png")

        # Ambiguous directory with both display_%04d.png and frame_%04d.png
        dir_amb = self.tmp / "a_ambig"
        for i in (1, 2, 3):
            _write_rgb(dir_amb / f"display_{i:04d}.png", (200, 0, 0))
            _write_rgb(dir_amb / f"frame_{i:04d}.png", (0, 200, 0))
        with self.assertRaises(ValueError) as ctx:
            portal_bridge.build_portal_bridge(
                dir_amb, dir_b, self.tmp / "out_ambig",
                direction="3d_to_software", handoff_frames=2, width=32, height=18,
                pat_b="ui_%04d.png",
            )
        self.assertIn("ambiguous", str(ctx.exception).lower())

    def test_zero_based_index_rejected_on_both_sides_and_preserves_old_output(self) -> None:
        # Prepare a valid existing output to confirm failure never corrupts it
        good_a = self.tmp / "good_a"
        good_b = self.tmp / "good_b"
        out = self.tmp / "out_zero_guard"
        for i in (1, 2, 3):
            _write_rgb(good_a / f"display_{i:04d}.png", (60 * i, 0, 0))
            _write_rgb(good_b / f"frame_{i:04d}.png", (0, 0, 60 * i))
        (good_a / "capture_manifest.json").write_text(json.dumps({"frame_count": 3}), encoding="utf-8")
        m_ok = portal_bridge.build_portal_bridge(
            good_a, good_b, out, direction="3d_to_software", handoff_frames=2, width=32, height=18,
        )
        self.assertEqual(m_ok["total_frames"], 4)
        self.assertTrue(m_ok["sequence_validation"]["dir_a"]["tail_completeness_verified"])
        orig_manifest = (out / "portal_manifest.json").read_text(encoding="utf-8")
        orig_f1 = (out / "frame_0001.png").read_bytes()

        for side_bad in ("dir_a", "dir_b"):
            for with_manifest in (True, False):
                with self.subTest(side_bad=side_bad, with_manifest=with_manifest):
                    bad_dir = self.tmp / f"bad_zero_{side_bad}_{with_manifest}"
                    pat = "display_%04d.png" if side_bad == "dir_a" else "frame_%04d.png"
                    for i in (0, 1, 2):
                        _write_rgb(bad_dir / (pat % i), (i * 50, 0, 0))
                    if with_manifest:
                        (bad_dir / "capture_manifest.json").write_text(json.dumps({"frame_count": 3}), encoding="utf-8")
                    da = bad_dir if side_bad == "dir_a" else good_a
                    db = bad_dir if side_bad == "dir_b" else good_b
                    with self.assertRaises(ValueError) as ctx:
                        portal_bridge.build_portal_bridge(
                            da, db, out, direction="3d_to_software", handoff_frames=2, width=32, height=18,
                        )
                    msg = str(ctx.exception)
                    self.assertIn(side_bad, msg)
                    self.assertIn(str(bad_dir), msg)
                    self.assertIn("0", msg)
                    self.assertEqual((out / "portal_manifest.json").read_text(encoding="utf-8"), orig_manifest)
                    self.assertEqual((out / "frame_0001.png").read_bytes(), orig_f1)

    def test_large_sparse_gap_fails_fast_with_compact_range(self) -> None:
        dir_a = self.tmp / "a_huge_gap"
        dir_b = self.tmp / "b_huge_ok"
        out = self.tmp / "out_huge_gap"
        for i in (1, 2, 9999999):
            _write_rgb(dir_a / f"display_{i:04d}.png", (100, 20, 20))
        for i in (1, 2):
            _write_rgb(dir_b / f"frame_{i:04d}.png", (20, 20, 200))
        with self.assertRaises(ValueError) as ctx:
            portal_bridge.build_portal_bridge(
                dir_a, dir_b, out, direction="3d_to_software", handoff_frames=2, width=32, height=18,
            )
        msg = str(ctx.exception)
        self.assertIn("dir_a", msg)
        self.assertIn("3..9999998", msg)

    def test_two_digit_sequence_crossing_ten_not_ambiguous(self) -> None:
        dir_a = self.tmp / "a_cross10"
        dir_b = self.tmp / "b_cross10"
        out = self.tmp / "out_cross10"
        for i in range(1, 12):
            _write_rgb(dir_a / f"frame_{i:02d}.png", (20 * i, 10, 10))
            _write_rgb(dir_b / f"display_{i:02d}.png", (10, 10, 20 * i))
        m = portal_bridge.build_portal_bridge(
            dir_a, dir_b, out, direction="software_to_3d", handoff_frames=2, width=32, height=18,
        )
        self.assertEqual(m["total_frames"], 20)
        self.assertEqual(m["pat_a"], "frame_%02d.png")
        self.assertEqual(m["pat_b"], "display_%02d.png")

    def test_tail_completeness_checked_when_manifest_or_expected_frames_present(self) -> None:
        dir_a = self.tmp / "a_tail"
        dir_b = self.tmp / "b_tail"
        out = self.tmp / "out_tail"
        for i in (1, 2, 3, 4):
            _write_rgb(dir_a / f"display_{i:04d}.png", (200, 0, 0))
            _write_rgb(dir_b / f"frame_{i:04d}.png", (0, 0, 200))

        # Explicit expected_frames_a=5 catches missing tail frame 5
        with self.assertRaises(ValueError) as ctx_exp:
            portal_bridge.build_portal_bridge(
                dir_a, dir_b, out, direction="3d_to_software", handoff_frames=2,
                width=32, height=18, expected_frames_a=5,
            )
        self.assertIn("5", str(ctx_exp.exception))
        self.assertIn("tail", str(ctx_exp.exception).lower())

        # Manifest-declared frame_count=5 catches missing tail frame 5
        (dir_b / "capture_manifest.json").write_text(
            json.dumps({"frame_count": 5, "pattern": "frame_%04d.png"}), encoding="utf-8"
        )
        with self.assertRaises(ValueError) as ctx_man:
            portal_bridge.build_portal_bridge(
                dir_a, dir_b, out, direction="3d_to_software", handoff_frames=2,
                width=32, height=18,
            )
        self.assertIn("dir_b", str(ctx_man.exception))
        self.assertIn("5", str(ctx_man.exception))


if __name__ == "__main__":
    unittest.main()
