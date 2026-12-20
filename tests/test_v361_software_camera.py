"""Regression tests for apple-product-film v3.6.1 software_camera bidirectional scale_mode override."""
from __future__ import annotations

from pathlib import Path
import json
import subprocess
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
CAM_MODULE = (REPO_ROOT / "scripts" / "software_camera.mjs").resolve()


def _run_node(js_code: str) -> dict:
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js_code],
        cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node script failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout)


class SoftwareCameraScaleModeTests(unittest.TestCase):
    def _eval_and_audit(self, script_body: str) -> dict:
        url = CAM_MODULE.as_uri()
        code = f"import * as cam from {json.dumps(url)};\n{script_body}\n"
        return _run_node(code)

    def test_bidirectional_override_inheritance_default_and_endpoints(self) -> None:
        res = self._eval_and_audit("""
const cases = [
  // [label, planMode, localMode, expectedMid]
  ['global_lin_local_exp', 'linear', 'exponential', 2.0],
  ['global_exp_local_lin', 'exponential', 'linear', 2.5],
  ['global_lin_inherit', 'linear', undefined, 2.5],
  ['global_exp_inherit', 'exponential', undefined, 2.0],
  ['both_default', undefined, undefined, 2.0],
];
const out = {};
for (const [label, pm, lm, expMid] of cases) {
  const seg = {
    id: 's1', mode: 'push_in_target', path_type: 'linear', speed_profile: 'linear',
    t_start: 0, t_end: 1,
    from: { cx: 960, cy: 540, scale: 1 },
    to: { cx: 960, cy: 540, scale: 4 },
  };
  if (lm !== undefined) seg.scale_mode = lm;
  const segPlan = { canvas: { width: 1920, height: 1080 }, segments: [seg] };
  if (pm !== undefined) segPlan.scale_mode = pm;

  const wp0 = { id: 'w0', t: 0, cx: 960, cy: 540, scale: 1, mode: 'push_in_target', path_type: 'linear', speed_profile: 'continuous_through' };
  const wp1 = { id: 'w1', t: 1, cx: 960, cy: 540, scale: 4, mode: 'push_in_target', path_type: 'linear', speed_profile: 'continuous_through' };
  if (lm !== undefined) wp0.scale_mode = lm;
  const wpPlan = { canvas: { width: 1920, height: 1080 }, waypoints: [wp0, wp1] };
  if (pm !== undefined) wpPlan.scale_mode = pm;

  out[label] = {
    expected: expMid,
    seg_start: cam.evaluateCameraAt(segPlan, 0).scale,
    seg_mid: cam.evaluateCameraAt(segPlan, 0.5).scale,
    seg_end: cam.evaluateCameraAt(segPlan, 1).scale,
    wp_start: cam.evaluateCameraAt(wpPlan, 0).scale,
    wp_mid: cam.evaluateCameraAt(wpPlan, 0.5).scale,
    wp_end: cam.evaluateCameraAt(wpPlan, 1).scale,
  };
}
console.log(JSON.stringify(out));
""")
        for label, row in res.items():
            with self.subTest(label=label):
                self.assertAlmostEqual(row["seg_start"], 1.0, places=6)
                self.assertAlmostEqual(row["seg_mid"], row["expected"], places=6)
                self.assertAlmostEqual(row["seg_end"], 4.0, places=6)
                self.assertAlmostEqual(row["wp_start"], 1.0, places=6)
                self.assertAlmostEqual(row["wp_mid"], row["expected"], places=6)
                self.assertAlmostEqual(row["wp_end"], 4.0, places=6)

    def test_spline_and_zoom_window_bidirectional_overrides(self) -> None:
        res = self._eval_and_audit("""
// Catmull-Rom waypoints with collinear log/linear differences at midpoint
const wpBase = (pm, lm) => {
  const w0 = { id: 'w0', t: 0, cx: 400, cy: 540, scale: 1, mode: 'push_in_target', path_type: 'catmull_rom', speed_profile: 'continuous_through' };
  const w1 = { id: 'w1', t: 1, cx: 800, cy: 540, scale: 1, mode: 'push_in_target', path_type: 'catmull_rom', speed_profile: 'continuous_through' };
  const w2 = { id: 'w2', t: 2, cx: 1200, cy: 540, scale: 4, mode: 'push_in_target', path_type: 'catmull_rom', speed_profile: 'continuous_through' };
  const w3 = { id: 'w3', t: 3, cx: 1600, cy: 540, scale: 4, mode: 'push_in_target', path_type: 'catmull_rom', speed_profile: 'continuous_through' };
  if (lm !== undefined) w1.scale_mode = lm;
  const p = { canvas: { width: 1920, height: 1080 }, waypoints: [w0, w1, w2, w3] };
  if (pm !== undefined) p.scale_mode = pm;
  return cam.evaluateCameraAt(p, 1.5).scale;
};

// Segment with via + independent zoom_window [0.25, 0.75] (midpoint t=0.5 -> zoomU=0.5)
const segZoomWin = (pm, lm, withVia) => {
  const seg = {
    id: 'sz', mode: 'push_in_target', path_type: withVia ? 'catmull_rom' : 'linear', speed_profile: 'linear',
    t_start: 0, t_end: 1, zoom_window: [0.25, 0.75],
    from: { cx: 400, cy: 540, scale: 1 },
    to: { cx: 1400, cy: 540, scale: 4 },
  };
  if (withVia) seg.via = [{ cx: 900, cy: 400 }];
  if (lm !== undefined) seg.scale_mode = lm;
  const p = { canvas: { width: 1920, height: 1080 }, segments: [seg] };
  if (pm !== undefined) p.scale_mode = pm;
  return {
    t0: cam.evaluateCameraAt(p, 0.0).scale,
    t025: cam.evaluateCameraAt(p, 0.25).scale,
    t05: cam.evaluateCameraAt(p, 0.5).scale,
    t075: cam.evaluateCameraAt(p, 0.75).scale,
  };
};

// Segment with via + catmull_rom (no independent zoom_window)
const segViaSpline = (pm, lm) => {
  const seg = {
    id: 'sv', mode: 'push_in_target', path_type: 'catmull_rom', speed_profile: 'linear',
    t_start: 0, t_end: 1,
    from: { cx: 400, cy: 540, scale: 1 },
    via: [{ cx: 900, cy: 420, scale: 2 }],
    to: { cx: 1400, cy: 540, scale: 4 },
  };
  if (lm !== undefined) seg.scale_mode = lm;
  const p = { canvas: { width: 1920, height: 1080 }, segments: [seg] };
  if (pm !== undefined) p.scale_mode = pm;
  return cam.evaluateCameraAt(p, 0.25).scale;
};

console.log(JSON.stringify({
  wp_spline_exp_override: wpBase('linear', 'exponential'),
  wp_spline_lin_override: wpBase('exponential', 'linear'),
  zw_exp_override: segZoomWin('linear', 'exponential', false),
  zw_lin_override: segZoomWin('exponential', 'linear', false),
  zw_via_exp_override: segZoomWin('linear', 'exponential', true),
  zw_via_lin_override: segZoomWin('exponential', 'linear', true),
  via_spline_exp_override: segViaSpline('linear', 'exponential'),
  via_spline_lin_override: segViaSpline('exponential', 'linear'),
}));
""")
        # Spline midpoints strictly differ between exp and lin and match pure formulas
        self.assertLess(res["wp_spline_exp_override"], res["wp_spline_lin_override"])
        self.assertAlmostEqual(res["wp_spline_exp_override"], 2.0, places=6)
        self.assertAlmostEqual(res["wp_spline_lin_override"], 2.5, places=6)
        # zoom_window midpoints exact (2.0 for exponential, 2.5 for linear)
        for prefix in ("zw_", "zw_via_"):
            self.assertAlmostEqual(res[f"{prefix}exp_override"]["t025"], 1.0, places=6)
            self.assertAlmostEqual(res[f"{prefix}exp_override"]["t05"], 2.0, places=6)
            self.assertAlmostEqual(res[f"{prefix}exp_override"]["t075"], 4.0, places=6)
            self.assertAlmostEqual(res[f"{prefix}lin_override"]["t025"], 1.0, places=6)
            self.assertAlmostEqual(res[f"{prefix}lin_override"]["t05"], 2.5, places=6)
            self.assertAlmostEqual(res[f"{prefix}lin_override"]["t075"], 4.0, places=6)
        self.assertNotAlmostEqual(res["via_spline_exp_override"], res["via_spline_lin_override"], places=2)

    def test_unknown_scale_mode_rejected_with_config_path_and_motion_contract_preserved(self) -> None:
        res = self._eval_and_audit("""
const badPlans = [
  ['plan.scale_mode', { canvas: { width: 1920, height: 1080 }, scale_mode: 'cubic', segments: [{ id: 's0', mode: 'push_in_target', t_start: 0, t_end: 1, from: { cx: 0, cy: 0, scale: 1 }, to: { cx: 100, cy: 0, scale: 2 } }] }],
  ['segments[0].scale_mode', { canvas: { width: 1920, height: 1080 }, segments: [{ id: 's0', mode: 'push_in_target', scale_mode: '', t_start: 0, t_end: 1, from: { cx: 0, cy: 0, scale: 1 }, to: { cx: 100, cy: 0, scale: 2 } }] }],
  ['waypoints[0].scale_mode', { canvas: { width: 1920, height: 1080 }, waypoints: [{ id: 'w0', t: 0, cx: 0, cy: 0, scale: 1, scale_mode: 123 }, { id: 'w1', t: 1, cx: 100, cy: 0, scale: 2 }] }],
];
const badResults = badPlans.map(([expectedPath, plan]) => {
  let evalErr = null;
  try { cam.evaluateCameraAt(plan, 0.5); } catch (e) { evalErr = String(e.message || e); }
  const audit = cam.auditCameraPlan(plan, 60, 60);
  return { expectedPath, evalErr, auditStatus: audit.status, issues: audit.issues };
});

// Verify motion_contract audit preserved (missing -> REVIEW, complete -> PASS)
const missingMc = cam.auditCameraPlan({
  canvas: { width: 1920, height: 1080 },
  segments: [{
    id: 'm1', mode: 'push_in_target', speed_profile: 'linear', t_start: 0, t_end: 1,
    from: { cx: 960, cy: 540, scale: 1 }, to: { cx: 960, cy: 540, scale: 2 },
    three_questions: { start_focus: 'a', motion_reveals: 'b', end_focus: 'c' },
  }],
}, 60, 60);

const validMc = cam.auditCameraPlan({
  canvas: { width: 1920, height: 1080 },
  scale_mode: 'linear',
  segments: [{
    id: 'm2', mode: 'push_in_target', speed_profile: 'linear', scale_mode: 'exponential', t_start: 0, t_end: 1,
    from: { cx: 960, cy: 540, scale: 1 }, to: { cx: 960, cy: 540, scale: 2 },
    three_questions: { start_focus: 'a', motion_reveals: 'b', end_focus: 'c' },
    motion_contract: {
      follow_target: 'hero', why_start_now: 'cue', time_base: 'timeline_sec',
      peak_speed_at_sec: 0.4, settle_before_read_sec: 0.9,
    },
  }],
}, 60, 60);

console.log(JSON.stringify({ badResults, missingMcStatus: missingMc.status, validMcStatus: validMc.status }));
""")
        for item in res["badResults"]:
            with self.subTest(path=item["expectedPath"]):
                self.assertIsNotNone(item["evalErr"], f"evaluateCameraAt did not throw for {item['expectedPath']}")
                self.assertIn(item["expectedPath"], item["evalErr"])
                self.assertEqual(item["auditStatus"], "FAIL")
                self.assertTrue(any(item["expectedPath"] in msg for msg in item["issues"]), item["issues"])
        self.assertEqual(res["missingMcStatus"], "REVIEW")
        self.assertEqual(res["validMcStatus"], "PASS")


if __name__ == "__main__":
    unittest.main()
