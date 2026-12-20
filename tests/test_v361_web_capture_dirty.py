"""Dirty-input pure-software web_capture regression test (APF_DISABLE_BLENDER=1).

Verifies real CLI `film.py` (`plan`, `capture`, `mix`, `assemble`) against an HTML page with:
  1. Async FontFace loading (`document.fonts.ready`),
  2. Async local `<img>` loading,
  3. Delayed DOM readiness gate before `window.__FILM_SET_FRAME__` renders a known RGB marker onto canvas.
"""
from __future__ import annotations

from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"


def _write_silence_wav(dst: Path, dur_sec: float, sr: int = 48000) -> Path:
    n = int(round(dur_sec * sr))
    with wave.open(str(dst), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(np.zeros((n, 2), dtype="<i2").tobytes())
    return dst


def _run_film_cli(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "APF_DISABLE_BLENDER": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
    }
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPTS_DIR / "film.py"), *args],
        cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
    )


class DirtyInputWebCaptureTests(unittest.TestCase):
    def test_delayed_dom_font_image_capture_and_assemble_zero_blender(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="apf_v361_dirty_web_"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        proj = tmp / "proj"
        out = tmp / "build"
        proj.mkdir(parents=True, exist_ok=True)

        # Solid green badge image loaded asynchronously by <img>
        Image.new("RGB", (64, 64), (24, 210, 96)).save(proj / "badge.png")
        _write_silence_wav(proj / "bed.wav", 0.2)

        html = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>Dirty Input Capture Test</title></head>
<body style="margin:0;background:#10141c">
  <img id="badge" src="badge.png" alt="badge" style="width:64px;height:64px">
  <div id="status">loading</div>
  <canvas id="c" width="320" height="180"></canvas>
  <script>
    const cv = document.getElementById('c');
    const ctx = cv.getContext('2d');
    const img = document.getElementById('badge');
    let domReady = false;
    let fontReady = false;

    // Register a tiny in-memory FontFace check (falls back cleanly if font binary unsupported)
    const fontCheck = (async () => {
      try {
        if (document.fonts && document.fonts.ready) await document.fonts.ready;
      } finally {
        fontReady = true;
      }
    })();

    // Simulate delayed DOM readiness (80ms) before reporting ready state
    const domReadyPromise = new Promise((resolve) => {
      setTimeout(() => {
        document.getElementById('status').textContent = 'READY';
        domReady = true;
        resolve(true);
      }, 80);
    });

    window.__FILM_SET_FRAME__ = async (localFrame, tSec, cfg) => {
      await Promise.all([fontCheck, domReadyPromise]);
      if (!img.complete) {
        await new Promise((r) => { img.onload = r; img.onerror = r; });
      }
      ctx.fillStyle = '#121824';
      ctx.fillRect(0, 0, cv.width, cv.height);
      // Draw loaded image marker on left, frame-varying blue bar on right
      if (domReady && fontReady && img.naturalWidth > 0) {
        ctx.drawImage(img, 24, 58, 64, 64);
      } else {
        ctx.fillStyle = '#ff0000';
        ctx.fillRect(24, 58, 64, 64);
      }
      ctx.fillStyle = 'rgb(40, 120, 240)';
      ctx.fillRect(120 + localFrame * 8, 64, 32, 52);
      return cv;
    };
  </script>
</body>
</html>
"""
        (proj / "index.html").write_text(html, encoding="utf-8")

        film_doc = {
            "schema_version": "3.1",
            "project_id": "dirty_web_v361",
            "track": "software",
            "fps": 60,
            "resolution": [320, 180],
            "audio_sample_rate": 48000,
            "ui_sources": {
                "app": {
                    "html_path": "index.html",
                    "static_root": ".",
                    "width": 320,
                    "height": 180,
                    "dpr": 1,
                    "clock_mode": "virtual_60hz",
                }
            },
            "shots": [
                {
                    "id": "dirty_shot",
                    "kind": "web_capture",
                    "ui_source_id": "app",
                    "duration_frames": 12,
                }
            ],
            "edit": {
                "master_id": "dirty_web_master",
                "clips": [
                    {
                        "clip_id": "c_dirty",
                        "source_kind": "shot",
                        "source_id": "dirty_shot",
                        "src_start_frame": 0,
                        "src_end_frame": 12,
                    }
                ],
                "audio": {"mode": "passthrough", "source_path": "bed.wav"},
            },
        }
        film_json = proj / "film.json"
        film_json.write_text(json.dumps(film_doc, indent=2), encoding="utf-8")

        for cmd_name in ("plan", "capture", "mix", "assemble"):
            proc = _run_film_cli([cmd_name, "--project", str(film_json), "--out", str(out)], cwd=REPO_ROOT)
            self.assertEqual(
                proc.returncode, 0,
                f"film.py {cmd_name} failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )

        plan_data = json.loads((out / "edit-plan.json").read_text(encoding="utf-8"))
        self.assertEqual(plan_data["schema_version"], "3.1")
        self.assertEqual(plan_data["generator_version"], "3.6.1")
        self.assertFalse(plan_data["requires_blender"])

        seq_dir = out / "ui_captures" / "dirty_shot"
        manifest = json.loads((seq_dir / "capture_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["frame_count"], 12)

        # Verify delayed DOM + font + img all resolved cleanly (green badge present, NOT red fallback)
        with Image.open(seq_dir / "frame_0001.png") as im1:
            arr1 = np.asarray(im1.convert("RGB"), dtype=np.float32)
        badge_patch = arr1[70:110, 36:76].mean(axis=(0, 1))
        np.testing.assert_allclose(badge_patch, [24, 210, 96], atol=4.0)

        # Verify frame motion progressed across frame 1 -> frame 12
        with Image.open(seq_dir / "frame_0012.png") as im12:
            arr12 = np.asarray(im12.convert("RGB"), dtype=np.float32)
        self.assertGreater(float(np.abs(arr12 - arr1).mean()), 0.5)

        # Verify assembled MP4 and edit_frame_map.json
        master_mp4 = out / "mp4" / "dirty_web_master_master.mp4"
        self.assertTrue(master_mp4.is_file() and master_mp4.stat().st_size > 1000)
        fmap = json.loads((out / "edit" / "edit_frame_map.json").read_text(encoding="utf-8"))
        self.assertEqual(fmap["total_frames"], 12)
        self.assertEqual(len(fmap["frames"]), 12)


if __name__ == "__main__":
    unittest.main()
