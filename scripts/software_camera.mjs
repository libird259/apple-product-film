#!/usr/bin/env node
/**
 * apple-product-film v3.5 — Reusable Software Camera Track & 4-Layer Motion Engine
 *
 * Separates spatial path (`linear`, `arc`, `catmull_rom`, `s_curve`, `orbit_2d`,
 * `l_dogleg`, `spiral_pull`, `whip_pan`, `magnetic_follow`) from speed curve (`hold`, `linear`,
 * `asym_cruise`, `precision_dock`, `continuous_through`, `ease_in_to_cruise`,
 * `cruise_to_settle`, `fluid_drift_chase_brake`, `fast_open_long_settle`,
 * `whip_snap`, `cinematic_breath`, `smooth`, `apple_smooth`, `apple_keynote_settle`,
 * `apple_snappy`, `apple_spring`),
 * supports all 9 software director modes:
 *   1. `push_in_target`    — Full canvas -> target control + result in same frame, settle with readable hold
 *   2. `follow_subject`    — Follow moving object across canvas while retaining a fixed boundary/ruler reference
 *   3. `control_to_result` — Pan/recompose from trigger end to result end inside the same canvas
 *   4. `locked_closeup`    — Lock critical boundary during fine delete/snap/reflow so UI owns the motion
 *   5. `light_perspective` — Subtle multi-layer tilt/parallax depth, always returning to 0° before reading/dragging
 *   6. `rack_focus_shift`  — Shift Z-depth focus plane (`focusPlane`) between foreground/background planes while locked or drifting
 *   7. `match_cut_hop`     — High-energy whip/snap transition bridging distant controls or panels with directional continuity
 *   8. `reveal_pullback`   — Exponential or spiraling pullback from macro detail to full workspace overview
 *   9. `z_layer_explode`   — 2.5D multi-layer UI depth separation (`layerExplode` + `evaluateLayerStackTransforms`)
 *
 * Also evaluates tactile micro-recoil impulses (`evaluateTactileRecoil`), Before/After optical
 * split wipes (`evaluateSplitWipe`), 3D-synced specular sweeps (`sweepSyncTrack`), and independent
 * motion blur budgets (auto-clamping to 0px whenever text/peaks/boundaries must be read clearly).
 *
 * CLI audit usage:
 *   node scripts/software_camera.mjs --plan examples/wavetrim/camera_plan_B.json --fps 60 --frames 1080 --audit
 */
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

export const DIRECTOR_MODES = [
  'push_in_target',
  'follow_subject',
  'control_to_result',
  'locked_closeup',
  'light_perspective',
  'rack_focus_shift',
  'match_cut_hop',
  'reveal_pullback',
  'z_layer_explode',
];

export const PATH_TYPES = [
  'linear',
  'arc',
  'catmull_rom',
  's_curve',
  'orbit_2d',
  'l_dogleg',
  'spiral_pull',
  'whip_pan',
  'magnetic_follow',
];

export const SCALE_MODES = ['exponential', 'linear'];

/**
 * Validate and resolve scale_mode with strict precedence:
 *   explicit local (segment or departing waypoint) > explicit global (plan.scale_mode) > 'exponential'.
 * Throws an Error naming the offending config path on any unknown or non-string explicit value.
 */
export function resolveScaleMode(localMode, planMode, localPath = 'scale_mode', planPath = 'plan.scale_mode') {
  let resolvedPlan = 'exponential';
  if (planMode !== undefined && planMode !== null) {
    if (typeof planMode !== 'string' || !SCALE_MODES.includes(planMode)) {
      throw new Error(`${planPath} has unsupported scale_mode ${JSON.stringify(planMode)} (allowed: ${SCALE_MODES.join(', ')})`);
    }
    resolvedPlan = planMode;
  }
  if (localMode !== undefined && localMode !== null) {
    if (typeof localMode !== 'string' || !SCALE_MODES.includes(localMode)) {
      throw new Error(`${localPath} has unsupported scale_mode ${JSON.stringify(localMode)} (allowed: ${SCALE_MODES.join(', ')})`);
    }
    return localMode;
  }
  return resolvedPlan;
}

export const clamp01 = (x) => Math.max(0, Math.min(1, x));
export const lerp = (a, b, t) => a + (b - a) * t;

/** Optical exponential scale interpolation (`s0 * (s1 / s0)^p`) mimicking real zoom / dolly kinematics. */
export function expScaleLerp(s0, s1, p) {
  const a = Math.max(1e-3, Number(s0 ?? 1));
  const b = Math.max(1e-3, Number(s1 ?? 1));
  return a * Math.pow(b / a, clamp01(p));
}

function interpolateScale(s0, s1, p, scaleMode = 'exponential') {
  return scaleMode === 'linear' ? lerp(s0, s1, p) : expScaleLerp(s0, s1, p);
}

/**
 * Analytical 2nd-order damped harmonic oscillator normalized to exact [0, 1] over normalized time u.
 * Grounded in WWDC18 Session 803 ("Designing Fluid Interfaces": dampingRatio = 1.0 critically damped
 * vs. < 1.0 underdamped) and WWDC23 Session 10158 ("Animate with springs": dampingRatio = 1 - bounce,
 * `.smooth` bounce = 0.0, `.snappy` bounce ~ 0.14). SwiftUI derives ω = 2π / duration for unconstrained
 * settling; here dimensionless settling frequency `sharpness` (default 6.8–7.4 rad/unit, reaching
 * ~99% settle before normalization by `rawAt(1.0)`) guarantees exact [0, 1] endpoints on arbitrary segment durations.
 */
export function evalAppleSpring(u, opts = {}) {
  const x = clamp01(u);
  if (x <= 0) return 0;
  if (x >= 1) return 1;
  const bounce = Number(opts?.bounce ?? 0);
  const drOpt = opts?.damping_ratio;
  const zeta = (drOpt !== undefined && drOpt !== null)
    ? Math.max(0.15, Number(drOpt))
    : Math.max(0.15, 1.0 - Math.max(-0.5, Math.min(0.85, bounce)));
  const w = Math.max(2.0, Number(opts?.sharpness ?? 6.8));

  const rawAt = (t) => {
    if (Math.abs(zeta - 1.0) < 1e-4) {
      return 1.0 - (1.0 + w * t) * Math.exp(-w * t);
    }
    if (zeta < 1.0) {
      const wd = w * Math.sqrt(1.0 - zeta * zeta);
      return 1.0 - Math.exp(-zeta * w * t) * (Math.cos(wd * t) + (zeta * w / wd) * Math.sin(wd * t));
    }
    const root = w * Math.sqrt(zeta * zeta - 1.0);
    const r1 = -zeta * w + root;
    const r2 = -zeta * w - root;
    const c1 = r2 / (r2 - r1);
    const c2 = -r1 / (r2 - r1);
    return 1.0 - (c1 * Math.exp(r1 * t) + c2 * Math.exp(r2 * t));
  };

  const endVal = rawAt(1.0);
  if (Math.abs(endVal) < 1e-6) return x;
  return rawAt(x) / endVal;
}

/** Smooth C1 asymmetric cruise: gentle launch -> fluid mid-cruise -> deliberate landing settle (0 overshoot). */
export function evalAsymCruise(u) {
  const x = clamp01(u);
  const split = 0.62;
  if (x <= split) {
    const s = x / split;
    return 0.68 * (0.35 * s * s * (3 - 2 * s) + 0.65 * s);
  }
  const s = (x - split) / (1 - split);
  return 0.68 + 0.32 * (1 - Math.pow(1 - s, 3));
}

/** Precision critically-damped dock: snappy launch -> long smooth zero-overshoot settle for fine alignment/splices. */
export function evalPrecisionDock(u) {
  const x = clamp01(u);
  // Smooth cubic-quartic blend with gentle start (C1 at 0) and ultra-clean settle at 1
  const s = x * x * (3 - 2 * x);
  const q = 1 - Math.pow(1 - x, 3.4);
  return clamp01(0.32 * s + 0.68 * q);
}

/** Smooth C1 ease-in-out (cubic Hermite). */
export function evalSmooth(u) {
  const x = clamp01(u);
  return x * x * (3 - 2 * x);
}

/** Ease-in only (leaves with non-zero exit velocity for chained multi-point moves). */
export function evalEaseInToCruise(u) {
  const x = clamp01(u);
  return x < 0.30 ? (x * x) / (2 * 0.30 * 0.85) : (0.15 / 0.85) + (x - 0.30) / 0.85;
}

/** Ease-out only (arrives from non-zero entry velocity and settles cleanly to rest). */
export function evalCruiseToSettle(u) {
  const x = clamp01(u);
  const decel = 0.45;
  if (x < 1 - decel) return x / (1 - decel * 0.5);
  const k = (x - (1 - decel)) / decel;
  const base = (1 - decel) / (1 - decel * 0.5);
  return base + (1 - base) * (1 - Math.pow(1 - k, 2.4));
}

/**
 * Fluid Drift -> Chase -> Early Brake (AE Speed Graph / WWDC Fluid Interfaces inspired).
 * Gentle drift launch -> smooth acceleration peaking around u~0.26 -> long graceful deceleration
 * so approaching content enters the frame naturally instead of being mechanically pinned at constant velocity.
 */
export function evalFluidDriftChaseBrake(u) {
  const x = clamp01(u);
  // Integrate a smooth non-negative speed profile v(t) analytically via piecewise Hermite / power blend
  // Anchor checkpoints: u=0->0, u=0.12->0.075, u=0.35->0.44, u=0.68->0.83, u=1.0->1.0 (C1-smooth monotonic)
  const pts = [
    { u: 0.00, y: 0.000, m: 0.35 },
    { u: 0.14, y: 0.105, m: 1.35 },
    { u: 0.34, y: 0.445, m: 1.85 },
    { u: 0.62, y: 0.805, m: 0.82 },
    { u: 0.84, y: 0.948, m: 0.42 },
    { u: 1.00, y: 1.000, m: 0.06 },
  ];
  for (let i = 0; i < pts.length - 1; i++) {
    const a = pts[i], b = pts[i + 1];
    if (x <= b.u || i === pts.length - 2) {
      const h = Math.max(1e-6, b.u - a.u);
      const t = clamp01((x - a.u) / h);
      const t2 = t * t, t3 = t2 * t;
      const h00 = 2 * t3 - 3 * t2 + 1;
      const h10 = t3 - 2 * t2 + t;
      const h01 = -2 * t3 + 3 * t2;
      const h11 = t3 - t2;
      return clamp01(h00 * a.y + h10 * h * a.m + h01 * b.y + h11 * h * b.m);
    }
  }
  return 1.0;
}

/**
 * Fast-Open, Long-Settle (for pullback workspace reveals):
 * First ~38% opens the framing crisply; final ~62% decelerates smoothly over a long runway into stillness.
 */
export function evalFastOpenLongSettle(u) {
  const x = clamp01(u);
  const s = x * x * (3 - 2 * x);
  const longOut = 1 - Math.pow(1 - x, 3.8);
  return clamp01(0.18 * s + 0.82 * longOut);
}

/**
 * High-energy symmetric Whip-Snap curve for match-cut hops and rapid cross-canvas jumps:
 * steep peak velocity centered at u=0.5 with long feather tails at both endpoints.
 */
export function evalWhipSnap(u) {
  const x = clamp01(u);
  return x < 0.5
    ? 0.5 * Math.pow(2 * x, 4.2)
    : 1 - 0.5 * Math.pow(2 * (1 - x), 4.2);
}

/**
 * Symmetric ultra-soft Cinematic Breath curve blending raised cosine and C2 quintic smootherstep:
 * ideal for ambient drifts, rack-focus plane transitions, and meditative macro holds.
 */
export function evalCinematicBreath(u) {
  const x = clamp01(u);
  const cosEase = 0.5 - 0.5 * Math.cos(Math.PI * x);
  const quintic = x * x * x * (x * (x * 6 - 15) + 10);
  return clamp01(0.5 * cosEase + 0.5 * quintic);
}

function evalRawSpeedCurve(profile, u, segOrOpts = null) {
  const x = clamp01(u);
  switch (profile) {
    case 'hold': return 0;
    case 'linear': return x;
    case 'continuous_through': return x;
    case 'ease_in_to_cruise': return clamp01(evalEaseInToCruise(x));
    case 'cruise_to_settle': return clamp01(evalCruiseToSettle(x));
    case 'fluid_drift_chase_brake': return evalFluidDriftChaseBrake(x);
    case 'fast_open_long_settle': return evalFastOpenLongSettle(x);
    case 'whip_snap': return evalWhipSnap(x);
    case 'cinematic_breath': return evalCinematicBreath(x);
    case 'precision_dock': return evalPrecisionDock(x);
    case 'smooth': return evalSmooth(x);
    case 'apple_smooth':
      return evalAppleSpring(x, { bounce: 0.0, sharpness: 6.8 });
    case 'apple_keynote_settle':
      // Gentle torque ease-in + long critically-damped deceleration tail (~85% AE influence feel, 0 overshoot)
      return clamp01(evalAppleSpring(Math.pow(x, 1.08), { bounce: 0.0, sharpness: 7.4 }));
    case 'apple_snappy':
      return evalAppleSpring(x, { bounce: 0.14, sharpness: 7.2 });
    case 'apple_spring':
      return evalAppleSpring(x, (segOrOpts && segOrOpts.spring) || segOrOpts || {});
    case 'asym_cruise':
    default:
      return evalAsymCruise(x);
  }
}

const _peakWarpGammaCache = new Map();

function solvePeakWarpGamma(profile, uTarget, segOrOpts = null) {
  const springCfg = (profile === 'apple_spring' && segOrOpts) ? (segOrOpts.spring || segOrOpts) : null;
  const springKey = springCfg
    ? `${springCfg.bounce ?? ''}:${springCfg.damping_ratio ?? ''}:${springCfg.sharpness ?? ''}`
    : '';
  const cacheKey = `${profile}|${uTarget.toFixed(4)}|${springKey}`;
  if (_peakWarpGammaCache.has(cacheKey)) {
    return _peakWarpGammaCache.get(cacheKey);
  }

  const N = 240;
  const peakUOf = (gamma) => {
    let bestK = 0;
    let bestDv = -1;
    let prev = evalRawSpeedCurve(profile, 0, segOrOpts);
    for (let k = 1; k <= N; k++) {
      const u = k / N;
      const cur = evalRawSpeedCurve(profile, Math.pow(u, gamma), segOrOpts);
      const dv = Math.abs(cur - prev);
      if (dv > bestDv) {
        bestDv = dv;
        bestK = k;
      }
      prev = cur;
    }
    return (bestK - 0.5) / N;
  };

  let lo = -1.9; // gamma ~ 0.15
  let hi = 2.8;  // gamma ~ 16.4
  for (let it = 0; it < 18; it++) {
    const mid = 0.5 * (lo + hi);
    const pMid = peakUOf(Math.exp(mid));
    if (pMid < uTarget) lo = mid;
    else hi = mid;
  }
  const gamma = Math.exp(0.5 * (lo + hi));
  if (_peakWarpGammaCache.size >= 512) _peakWarpGammaCache.clear();
  _peakWarpGammaCache.set(cacheKey, gamma);
  return gamma;
}

export const CONSTANT_VELOCITY_PROFILES = new Set(['hold', 'linear', 'continuous_through']);

export function evalSpeedCurve(profile, u, segOrOpts = null) {
  if (profile === 'hold') return 0;
  const x = clamp01(u);
  if (
    !CONSTANT_VELOCITY_PROFILES.has(profile) &&
    segOrOpts &&
    typeof segOrOpts === 'object' &&
    Number.isFinite(Number(segOrOpts.peak_time_sec)) &&
    Number.isFinite(Number(segOrOpts.t_start)) &&
    Number.isFinite(Number(segOrOpts.t_end)) &&
    Number(segOrOpts.t_end) > Number(segOrOpts.t_start)
  ) {
    const uTarget = (Number(segOrOpts.peak_time_sec) - Number(segOrOpts.t_start)) /
      Math.max(1e-6, Number(segOrOpts.t_end) - Number(segOrOpts.t_start));
    if (uTarget > 0.02 && uTarget < 0.98) {
      const gamma = solvePeakWarpGamma(profile, uTarget, segOrOpts);
      return evalRawSpeedCurve(profile, Math.pow(x, gamma), segOrOpts);
    }
  }
  return evalRawSpeedCurve(profile, x, segOrOpts);
}

/** Centripetal Catmull-Rom interpolation across scalar control points (prevents overshoot & preserves C1 flow). */
function catmullRom1D(p0, p1, p2, p3, t) {
  const t2 = t * t;
  const t3 = t2 * t;
  return 0.5 * (
    (2 * p1) +
    (-p0 + p2) * t +
    (2 * p0 - 5 * p1 + 4 * p2 - p3) * t2 +
    (-p0 + 3 * p1 - 3 * p2 + p3) * t3
  );
}

/**
 * Evaluate cursor track through a magnetic deadzone box (`deadzoneW x deadzoneH`) + critically damped
 * follower so camera holds motionless during fine local pointer moves and pans only when cursor exits the safe box.
 */
export function evaluateMagneticFollowTrack(cursorTrack, opts = {}) {
  const pts = Array.isArray(cursorTrack) && cursorTrack.length > 0
    ? [...cursorTrack].sort((a, b) => Number(a.t) - Number(b.t))
    : [{ t: 0, x: Number(opts.startX ?? 960), y: Number(opts.startY ?? 540) }];
  const tTarget = Number(opts.t ?? pts[pts.length - 1].t);
  const dt = 1 / 60;
  const hw = Math.max(0, Number(opts.deadzoneW ?? 260) * 0.5);
  const hh = Math.max(0, Number(opts.deadzoneH ?? 160) * 0.5);
  const settleSec = Math.max(0.02, Number(opts.settleSec ?? 0.16));
  const followAlpha = 1 - Math.exp(-dt / (settleSec * 0.35));

  const sampleCursor = (tVal) => {
    if (tVal <= pts[0].t) return { x: Number(pts[0].x), y: Number(pts[0].y) };
    if (tVal >= pts[pts.length - 1].t) return { x: Number(pts[pts.length - 1].x), y: Number(pts[pts.length - 1].y) };
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = pts[i], p1 = pts[i + 1];
      if (tVal >= p0.t && tVal <= p1.t) {
        const u = clamp01((tVal - p0.t) / Math.max(1e-6, p1.t - p0.t));
        return { x: lerp(Number(p0.x), Number(p1.x), u), y: lerp(Number(p0.y), Number(p1.y), u) };
      }
    }
    return { x: Number(pts[pts.length - 1].x), y: Number(pts[pts.length - 1].y) };
  };

  let goalX = Number(opts.startX ?? pts[0].x);
  let goalY = Number(opts.startY ?? pts[0].y);
  let camX = goalX;
  let camY = goalY;
  const t0 = Number(pts[0].t);
  const steps = Math.max(0, Math.round((tTarget - t0) / dt));
  for (let s = 1; s <= steps; s++) {
    const curT = t0 + s * dt;
    const c = sampleCursor(curT);
    if (c.x - goalX > hw) goalX = c.x - hw;
    else if (goalX - c.x > hw) goalX = c.x + hw;
    if (c.y - goalY > hh) goalY = c.y - hh;
    else if (goalY - c.y > hh) goalY = c.y + hh;
    camX = lerp(camX, goalX, followAlpha);
    camY = lerp(camY, goalY, followAlpha);
  }
  return { cx: camX, cy: camY, goalX, goalY };
}

/**
 * Evaluate tactile micro-recoil impulses (`{ t_sec, duration_sec, dx, dy, scale_delta }`) aligned to audio clicks/snaps.
 * Returns strictly `{ dx: 0, dy: 0, scaleDelta: 0 }` outside impulse windows.
 */
export function evaluateTactileRecoil(t, impulses) {
  if (!Array.isArray(impulses) || impulses.length === 0) {
    return { dx: 0, dy: 0, scaleDelta: 0 };
  }
  let dx = 0, dy = 0, scaleDelta = 0;
  for (const imp of impulses) {
    if (!imp) continue;
    const t0 = Number(imp.t_sec ?? 0);
    const dur = Math.max(1e-3, Number(imp.duration_sec ?? 0.085));
    if (t >= t0 && t < t0 + dur) {
      const tau = (t - t0) / dur;
      const env = Math.sin(Math.PI * tau) * Math.exp(-3.2 * tau) * 1.85;
      dx += Number(imp.dx ?? 0) * env;
      dy += Number(imp.dy ?? 0) * env;
      scaleDelta += Number(imp.scale_delta ?? 0) * env;
    }
  }
  return { dx, dy, scaleDelta };
}

/** Derive staggered 2.5D UI layer offsets/elevations from `layerExplode` + camera tilt angles. */
export function evaluateLayerStackTransforms(layerExplode, tiltX = 0, tiltY = 0, layerCount = 4) {
  const k = Math.max(0, Number(layerExplode || 0));
  const out = [];
  const count = Math.max(1, Math.round(Number(layerCount || 4)));
  for (let i = 0; i < count; i++) {
    if (k <= 1e-4) {
      out.push({ index: i, zPx: 0, txPx: 0, tyPx: 0, shadowAlpha: 0 });
    } else {
      out.push({
        index: i,
        zPx: Number((k * i * 38).toFixed(2)),
        txPx: Number((k * i * (-Number(tiltY || 0) * 3.2)).toFixed(2)),
        tyPx: Number((k * i * (Number(tiltX || 0) * 3.2 - 6.0)).toFixed(2)),
        shadowAlpha: Number((clamp01(k) * (0.12 + 0.04 * i)).toFixed(4)),
      });
    }
  }
  return out;
}

/** Evaluate optical Before/After split-wipe line position (`xPx`) & edge glow opacity at time `t`. */
export function evaluateSplitWipe(cfg, t, width = 1920) {
  if (!cfg || typeof cfg !== 'object') return null;
  const t0 = Number(cfg.t_start ?? 0);
  const t1 = Math.max(t0 + 1e-4, Number(cfg.t_end ?? t0 + 1.0));
  const u = clamp01((t - t0) / (t1 - t0));
  const p = evalSpeedCurve(cfg.speed_profile || 'apple_keynote_settle', u, cfg);
  const direction = cfg.direction === 'right_to_left' ? 'right_to_left' : 'left_to_right';
  const progress = direction === 'right_to_left' ? (1 - p) : p;
  const glowAlpha = Math.sin(Math.PI * u) * Number(cfg.glow_max_alpha ?? 0.85);
  return {
    progress: Number(progress.toFixed(5)),
    xPx: Number((progress * Number(width || 1920)).toFixed(2)),
    glowAlpha: Number(glowAlpha.toFixed(4)),
    direction,
  };
}

/**
 * Evaluate a multi-waypoint C1-continuous camera track (`plan.waypoints`) OR segmented plan (`plan.segments`).
 * Returns `{ cx, cy, scale, tiltX, tiltY, focusPlane, layerExplode, splitWipe, vx, vy, vw, vh, mode, segmentId, readable }`.
 */
export function evaluateCameraAt(plan, t) {
  const W = Number(plan.canvas?.width || 1920);
  const H = Number(plan.canvas?.height || 1080);

  let cx = W / 2, cy = H / 2, scale = 1.0, tiltX = 0, tiltY = 0, focusPlane = 1.0, layerExplode = 0.0;
  let activeSeg = null;
  let mode = 'locked_closeup';
  let segmentId = 'default';
  let readable = true;

  const planScaleMode = resolveScaleMode(undefined, plan.scale_mode, 'plan.scale_mode', 'plan.scale_mode');
  if (Array.isArray(plan.waypoints) && plan.waypoints.length >= 2) {
    const wps = plan.waypoints;
    if (t <= wps[0].t) {
      resolveScaleMode(wps[0].scale_mode, plan.scale_mode, 'waypoints[0].scale_mode', 'plan.scale_mode');
      ({ cx = W / 2, cy = H / 2, scale = 1, tilt_x: tiltX = 0, tilt_y: tiltY = 0, focus_plane: focusPlane = 1.0, layer_explode: layerExplode = 0.0 } = wps[0]);
      mode = wps[0].mode || 'locked_closeup';
      segmentId = wps[0].id || 'wp_0';
      readable = wps[0].readable !== false;
    } else if (t >= wps[wps.length - 1].t) {
      const lastIdx = wps.length - 1;
      const last = wps[lastIdx];
      resolveScaleMode(last.scale_mode, plan.scale_mode, `waypoints[${lastIdx}].scale_mode`, 'plan.scale_mode');
      ({ cx = W / 2, cy = H / 2, scale = 1, tilt_x: tiltX = 0, tilt_y: tiltY = 0, focus_plane: focusPlane = 1.0, layer_explode: layerExplode = 0.0 } = last);
      mode = last.mode || 'locked_closeup';
      segmentId = last.id || `wp_${lastIdx}`;
      readable = last.readable !== false;
    } else {
      let i = 0;
      for (let k = 0; k < wps.length - 1; k++) {
        if (t >= wps[k].t && t <= wps[k + 1].t) { i = k; break; }
      }
      const p1 = wps[i];
      const p2 = wps[i + 1];
      const p0 = wps[Math.max(0, i - 1)];
      const p3 = wps[Math.min(wps.length - 1, i + 2)];
      const u = clamp01((t - p1.t) / Math.max(1e-6, p2.t - p1.t));
      const s = evalSpeedCurve(p1.speed_profile || 'continuous_through', u, p1);
      const segScaleMode = resolveScaleMode(p1.scale_mode, planScaleMode, `waypoints[${i}].scale_mode`, 'plan.scale_mode');
      const useSpline = (p1.path_type || 'catmull_rom') === 'catmull_rom' && !p1.brake && !p2.brake;
      if (useSpline) {
        cx = catmullRom1D(p0.cx, p1.cx, p2.cx, p3.cx, s);
        cy = catmullRom1D(p0.cy, p1.cy, p2.cy, p3.cy, s);
        if (segScaleMode === 'linear') {
          scale = Math.max(1.0, catmullRom1D(p0.scale, p1.scale, p2.scale, p3.scale, s));
        } else {
          const ls = catmullRom1D(
            Math.log(Math.max(1e-3, p0.scale ?? 1)),
            Math.log(Math.max(1e-3, p1.scale ?? 1)),
            Math.log(Math.max(1e-3, p2.scale ?? 1)),
            Math.log(Math.max(1e-3, p3.scale ?? 1)),
            s,
          );
          scale = Math.max(1.0, Math.exp(ls));
        }
      } else {
        cx = lerp(p1.cx, p2.cx, s);
        cy = lerp(p1.cy, p2.cy, s);
        scale = Math.max(1.0, interpolateScale(p1.scale, p2.scale, s, segScaleMode));
      }
      tiltX = lerp(p1.tilt_x || 0, p2.tilt_x || 0, s);
      tiltY = lerp(p1.tilt_y || 0, p2.tilt_y || 0, s);
      focusPlane = lerp(Number(p1.focus_plane ?? 1.0), Number(p2.focus_plane ?? 1.0), s);
      layerExplode = lerp(Number(p1.layer_explode ?? 0.0), Number(p2.layer_explode ?? 0.0), s);
      mode = p1.mode || 'push_in_target';
      segmentId = p1.id || `wp_${i}`;
      readable = Boolean(p1.readable);
    }
  } else if (Array.isArray(plan.segments) && plan.segments.length > 0) {
    const segs = plan.segments;
    let segIdx = segs.length - 1;
    let seg = segs[segIdx];
    for (let k = 0; k < segs.length; k++) {
      const s = segs[k];
      if (t >= s.t_start && t <= s.t_end) { seg = s; segIdx = k; break; }
      if (t < s.t_start) { seg = s; segIdx = k; break; }
    }
    activeSeg = seg;
    const u = clamp01((t - seg.t_start) / Math.max(1e-6, seg.t_end - seg.t_start));
    const isHold = seg.mode === 'locked_closeup' || seg.speed_profile === 'hold';
    const segScaleMode = resolveScaleMode(seg.scale_mode, planScaleMode, `segments[${segIdx}].scale_mode`, 'plan.scale_mode');
    const rawStagger = seg.stagger_ratio ?? plan.stagger_ratio;
    const staggerRatio = (rawStagger !== undefined && rawStagger !== null && Number.isFinite(Number(rawStagger)))
      ? Math.max(0, Math.min(0.25, Number(rawStagger)))
      : 0;
    const panU = seg.pan_window
      ? clamp01((t - seg.pan_window[0]) / Math.max(1e-6, seg.pan_window[1] - seg.pan_window[0]))
      : (staggerRatio > 0 && !seg.zoom_window ? clamp01((u - staggerRatio * 0.25) / Math.max(1e-6, 1.0 - staggerRatio * 0.25)) : u);
    const zoomU = seg.zoom_window
      ? clamp01((t - seg.zoom_window[0]) / Math.max(1e-6, seg.zoom_window[1] - seg.zoom_window[0]))
      : (staggerRatio > 0 && !seg.pan_window ? clamp01(u / Math.max(1e-6, 1.0 - staggerRatio)) : u);
    const p = isHold ? 0 : evalSpeedCurve(seg.speed_profile || 'asym_cruise', u, seg);

    // Optional staggered channel timing (`pan_window`, `zoom_window`, or proportional `stagger_ratio`) so pan and zoom settle independently!
    const panSegOpts = seg.pan_window
      ? { ...seg, t_start: seg.pan_window[0], t_end: seg.pan_window[1] }
      : seg;
    const zoomSegOpts = seg.zoom_window
      ? { ...seg, t_start: seg.zoom_window[0], t_end: seg.zoom_window[1] }
      : seg;
    const pPan = isHold ? 0 : ((seg.pan_window || seg.pan_speed_profile || staggerRatio > 0)
      ? evalSpeedCurve(seg.pan_speed_profile || seg.speed_profile || 'asym_cruise', panU, panSegOpts)
      : p);
    const pZoom = isHold ? 0 : ((seg.zoom_window || seg.zoom_speed_profile || staggerRatio > 0)
      ? evalSpeedCurve(seg.zoom_speed_profile || seg.speed_profile || 'asym_cruise', zoomU, zoomSegOpts)
      : p);
    const focusU = seg.focus_window
      ? clamp01((t - seg.focus_window[0]) / Math.max(1e-6, seg.focus_window[1] - seg.focus_window[0]))
      : null;
    const pFocus = (isHold && seg.mode !== 'rack_focus_shift')
      ? 0
      : (focusU !== null
        ? evalSpeedCurve(seg.focus_speed_profile || seg.speed_profile || 'apple_smooth', focusU, seg)
        : (seg.mode === 'rack_focus_shift'
          ? evalSpeedCurve(seg.speed_profile || 'apple_smooth', u, seg)
          : pZoom));

    const a = seg.from;
    const b = seg.to || seg.from;
    const hasViaCatmull = seg.path_type === 'catmull_rom' && Array.isArray(seg.via) && seg.via.length > 0;

    if (isHold && seg.ambient_drift && typeof seg.ambient_drift === 'object') {
      const driftK = 0.5 - 0.5 * Math.cos(Math.PI * u);
      const dr = seg.ambient_drift;
      cx = (a.cx ?? W / 2) + Number(dr.dx || 0) * driftK;
      cy = (a.cy ?? H / 2) + Number(dr.dy || 0) * driftK;
      scale = Math.max(1.0, (a.scale ?? 1) + Number(dr.scale_delta || 0) * driftK);
    } else if (seg.path_type === 'arc' && seg.arc_offset) {
      // Quadratic Bezier shallow arc through midpoint + perpendicular/explicit arc_offset
      const mx = (a.cx + b.cx) * 0.5 + Number(seg.arc_offset[0] || 0);
      const my = (a.cy + b.cy) * 0.5 + Number(seg.arc_offset[1] || 0);
      const om = 1 - pPan;
      cx = om * om * a.cx + 2 * om * pPan * mx + pPan * pPan * b.cx;
      cy = om * om * a.cy + 2 * om * pPan * my + pPan * pPan * b.cy;
      scale = Math.max(1.0, interpolateScale(a.scale ?? 1, b.scale ?? 1, pZoom, segScaleMode));
    } else if (seg.path_type === 's_curve') {
      // Cubic Bezier S-inflection swing smoothly connecting distant panel diagonal transitions
      const dx = b.cx - a.cx;
      const dy = b.cy - a.cy;
      const dist = Math.hypot(dx, dy);
      const nx = dist > 1e-4 ? -dy / dist : 0;
      const ny = dist > 1e-4 ? dx / dist : -1;
      const rawOff = seg.s_curve_offset ?? seg.arc_offset;
      let ox, oy;
      if (Array.isArray(rawOff)) {
        ox = Number(rawOff[0] || 0);
        oy = Number(rawOff[1] || 0);
      } else {
        const amp = Number(rawOff ?? Math.min(180, Math.max(60, dist * 0.18)));
        ox = nx * amp;
        oy = ny * amp;
      }
      const c1x = lerp(a.cx, b.cx, 0.30) + ox;
      const c1y = lerp(a.cy, b.cy, 0.30) + oy;
      const c2x = lerp(a.cx, b.cx, 0.70) - ox;
      const c2y = lerp(a.cy, b.cy, 0.70) - oy;
      const om = 1 - pPan;
      cx = om * om * om * a.cx + 3 * om * om * pPan * c1x + 3 * om * pPan * pPan * c2x + pPan * pPan * pPan * b.cx;
      cy = om * om * om * a.cy + 3 * om * om * pPan * c1y + 3 * om * pPan * pPan * c2y + pPan * pPan * pPan * b.cy;
      scale = Math.max(1.0, interpolateScale(a.scale ?? 1, b.scale ?? 1, pZoom, segScaleMode));
    } else if (seg.path_type === 'orbit_2d') {
      // 2D orbital sweep around an anchor center (or bow arc if orbit_center omitted)
      const oc = seg.orbit_center || seg.center;
      let handledOrbit = false;
      if (oc) {
        const pcx = Array.isArray(oc) ? Number(oc[0]) : Number(oc.cx ?? W / 2);
        const pcy = Array.isArray(oc) ? Number(oc[1]) : Number(oc.cy ?? H / 2);
        const v0x = a.cx - pcx, v0y = a.cy - pcy;
        const v1x = b.cx - pcx, v1y = b.cy - pcy;
        const r0 = Math.hypot(v0x, v0y);
        const r1 = Math.hypot(v1x, v1y);
        if (r0 > 1e-3 && r1 > 1e-3) {
          const ang0 = Math.atan2(v0y, v0x);
          const ang1 = Math.atan2(v1y, v1x);
          let dAng = Math.atan2(Math.sin(ang1 - ang0), Math.cos(ang1 - ang0));
          if (Math.hypot(b.cx - a.cx, b.cy - a.cy) < 1.0 && seg.orbit_angle_deg !== undefined) {
            dAng = (Number(seg.orbit_angle_deg) * Math.PI) / 180;
          } else if (seg.orbit_angle_deg !== undefined && Number(seg.orbit_angle_deg) !== 0 && Math.sign(Number(seg.orbit_angle_deg)) !== Math.sign(dAng)) {
            dAng += Math.sign(Number(seg.orbit_angle_deg)) * Math.PI * 2;
          }
          const ang = ang0 + dAng * pPan;
          const rad = lerp(r0, r1, pPan);
          cx = pcx + rad * Math.cos(ang);
          cy = pcy + rad * Math.sin(ang);
          handledOrbit = true;
        }
      }
      if (!handledOrbit) {
        const dx = b.cx - a.cx;
        const dy = b.cy - a.cy;
        const bow = Math.sin(Math.PI * pPan) * Number(seg.orbit_bulge ?? 0.26);
        cx = lerp(a.cx, b.cx, pPan) - dy * bow;
        cy = lerp(a.cy, b.cy, pPan) + dx * bow;
      }
      scale = Math.max(1.0, interpolateScale(a.scale ?? 1, b.scale ?? 1, pZoom, segScaleMode));
    } else if (seg.path_type === 'l_dogleg') {
      // C1 filleted horizontal-then-vertical (or y_first) L-shaped pan along structured UI grids
      const r = Math.max(0.05, Math.min(0.45, Number(seg.corner_radius ?? 0.22)));
      const tx = clamp01(pPan / (0.5 + r));
      const ty = clamp01((pPan - (0.5 - r)) / (0.5 + r));
      const sx = tx * tx * (3 - 2 * tx);
      const sy = ty * ty * (3 - 2 * ty);
      if (seg.dogleg_order === 'y_first') {
        cx = lerp(a.cx, b.cx, sy);
        cy = lerp(a.cy, b.cy, sx);
      } else {
        cx = lerp(a.cx, b.cx, sx);
        cy = lerp(a.cy, b.cy, sy);
      }
      scale = Math.max(1.0, interpolateScale(a.scale ?? 1, b.scale ?? 1, pZoom, segScaleMode));
    } else if (seg.path_type === 'spiral_pull') {
      // Logarithmic spiral reveal combining rotational unwind and exponential zoom pullback/push
      const sweepRad = (Number(seg.spiral_deg ?? 28) * Math.PI) / 180;
      const vx0 = a.cx - b.cx;
      const vy0 = a.cy - b.cy;
      const ang = sweepRad * pPan;
      const cosA = Math.cos(ang);
      const sinA = Math.sin(ang);
      const swirlR = Number(seg.spiral_radius ?? (Math.hypot(vx0, vy0) < 1.0 ? 80 : 0));
      const swirlAmp = swirlR * Math.sin(Math.PI * pPan);
      cx = b.cx + (1 - pPan) * (vx0 * cosA - vy0 * sinA) + swirlAmp * Math.cos(ang);
      cy = b.cy + (1 - pPan) * (vx0 * sinA + vy0 * cosA) + swirlAmp * Math.sin(ang);
      scale = Math.max(1.0, interpolateScale(a.scale ?? 1, b.scale ?? 1, pZoom, segScaleMode));
    } else if (seg.path_type === 'whip_pan') {
      // High-velocity lateral whip with subtle mid-flight zoom breather dip
      const arcShift = Math.sin(Math.PI * pPan) * Number(seg.whip_arc ?? 0);
      const dx = b.cx - a.cx;
      const dy = b.cy - a.cy;
      const dist = Math.hypot(dx, dy);
      const nx = dist > 1e-4 ? -dy / dist : 0;
      const ny = dist > 1e-4 ? dx / dist : 0;
      cx = lerp(a.cx, b.cx, pPan) + nx * arcShift;
      cy = lerp(a.cy, b.cy, pPan) + ny * arcShift;
      const baseScale = interpolateScale(a.scale ?? 1, b.scale ?? 1, pZoom, segScaleMode);
      const dip = 1 - Math.max(0, Math.min(0.4, Number(seg.whip_zoom_dip ?? 0.08))) * Math.sin(Math.PI * pZoom);
      scale = Math.max(1.0, baseScale * dip);
    } else if (seg.path_type === 'magnetic_follow') {
      const trackPts = Array.isArray(seg.cursor_keyframes) && seg.cursor_keyframes.length >= 2
        ? seg.cursor_keyframes
        : [
            { t: seg.t_start, x: a.cx, y: a.cy },
            { t: seg.t_end, x: b.cx, y: b.cy },
          ];
      const mf = evaluateMagneticFollowTrack(trackPts, {
        t,
        startX: a.cx,
        startY: a.cy,
        deadzoneW: seg.deadzone_w ?? 260,
        deadzoneH: seg.deadzone_h ?? 160,
        settleSec: seg.follow_settle_sec ?? 0.16,
      });
      cx = mf.cx;
      cy = mf.cy;
      scale = Math.max(1.0, interpolateScale(a.scale ?? 1, b.scale ?? 1, pZoom, segScaleMode));
    } else if (hasViaCatmull) {
      const pts = [a, ...seg.via, b];
      const scaled = pPan * (pts.length - 1);
      const idx = Math.min(pts.length - 2, Math.floor(scaled));
      const localU = scaled - idx;
      const q0 = pts[Math.max(0, idx - 1)];
      const q1 = pts[idx];
      const q2 = pts[idx + 1];
      const q3 = pts[Math.min(pts.length - 1, idx + 2)];
      cx = catmullRom1D(q0.cx, q1.cx, q2.cx, q3.cx, localU);
      cy = catmullRom1D(q0.cy, q1.cy, q2.cy, q3.cy, localU);

      const hasIndependentZoom = Boolean(seg.zoom_window || seg.zoom_speed_profile || staggerRatio > 0);
      if (!hasIndependentZoom) {
        if (segScaleMode === 'linear') {
          scale = Math.max(1.0, catmullRom1D(q0.scale ?? 1, q1.scale ?? 1, q2.scale ?? 1, q3.scale ?? 1, localU));
        } else {
          const ls = catmullRom1D(
            Math.log(Math.max(1e-3, q0.scale ?? 1)),
            Math.log(Math.max(1e-3, q1.scale ?? 1)),
            Math.log(Math.max(1e-3, q2.scale ?? 1)),
            Math.log(Math.max(1e-3, q3.scale ?? 1)),
            localU,
          );
          scale = Math.max(1.0, Math.exp(ls));
        }
      } else {
        const viaScalePts = seg.via.filter(v => v && v.scale !== undefined && v.scale !== null);
        if (viaScalePts.length === 0) {
          scale = Math.max(1.0, interpolateScale(a.scale ?? 1, b.scale ?? 1, pZoom, segScaleMode));
        } else {
          const zPts = [a.scale ?? 1, ...viaScalePts.map(v => Number(v.scale)), b.scale ?? 1];
          const zScaled = pZoom * (zPts.length - 1);
          const zIdx = Math.min(zPts.length - 2, Math.floor(zScaled));
          const zLocalU = zScaled - zIdx;
          if (segScaleMode === 'linear') {
            scale = Math.max(1.0, catmullRom1D(
              zPts[Math.max(0, zIdx - 1)],
              zPts[zIdx],
              zPts[zIdx + 1],
              zPts[Math.min(zPts.length - 1, zIdx + 2)],
              zLocalU,
            ));
          } else {
            const ls = catmullRom1D(
              Math.log(Math.max(1e-3, zPts[Math.max(0, zIdx - 1)])),
              Math.log(Math.max(1e-3, zPts[zIdx])),
              Math.log(Math.max(1e-3, zPts[zIdx + 1])),
              Math.log(Math.max(1e-3, zPts[Math.min(zPts.length - 1, zIdx + 2)])),
              zLocalU,
            );
            scale = Math.max(1.0, Math.exp(ls));
          }
        }
      }
    } else {
      cx = lerp(a.cx, b.cx, pPan);
      cy = lerp(a.cy, b.cy, pPan);
      scale = Math.max(1.0, interpolateScale(a.scale ?? 1, b.scale ?? 1, pZoom, segScaleMode));
    }
    tiltX = lerp(a.tilt_x || 0, b.tilt_x || 0, pZoom);
    tiltY = lerp(a.tilt_y || 0, b.tilt_y || 0, pZoom);
    focusPlane = lerp(Number(a.focus_plane ?? 1.0), Number(b.focus_plane ?? 1.0), pFocus);
    layerExplode = lerp(Number(a.layer_explode ?? 0.0), Number(b.layer_explode ?? 0.0), seg.mode === 'z_layer_explode' ? evalSpeedCurve(seg.speed_profile || 'apple_smooth', u, seg) : pZoom);
    mode = seg.mode || 'locked_closeup';
    segmentId = seg.id || 'seg';
    readable = seg.readable !== undefined ? Boolean(seg.readable) : (mode === 'locked_closeup');
  }

  const recoil = evaluateTactileRecoil(t, [
    ...(Array.isArray(plan.recoil_impulses) ? plan.recoil_impulses : []),
    ...(activeSeg && Array.isArray(activeSeg.recoil_impulses) ? activeSeg.recoil_impulses : []),
  ]);
  cx += recoil.dx;
  cy += recoil.dy;
  scale = Math.max(1.0, scale + recoil.scaleDelta);

  const splitWipe = evaluateSplitWipe((activeSeg && activeSeg.split_wipe) || plan.split_wipe || null, t, W);

  const vw = W / scale;
  const vh = H / scale;
  const vx = Math.max(0, Math.min(W - vw, cx - vw / 2));
  const vy = Math.max(0, Math.min(H - vh, cy - vh / 2));
  const normDx = Number(((cx - W / 2) / W).toFixed(5));
  const normDy = Number(((cy - H / 2) / H).toFixed(5));
  const zoomNorm = Number((Math.log(Math.max(1.0, scale)) / Math.log(4.0)).toFixed(5));
  return { cx, cy, scale, tiltX, tiltY, focusPlane, layerExplode, splitWipe, vx, vy, vw, vh, mode, segmentId, readable, normDx, normDy, zoomNorm };
}

/**
 * Derive subtle 2.5D Keynote glass parallax & specular light sweep telemetry from consecutive camera poses.
 * Supports optional `{ sweepSyncTrack, frameIndex, continuityAnchor }` so software UI specular sweeps
 * match a 3D Blender Cycles `sweep_light` and settle smoothly onto a shared cut anchor (`{ target, blend01 }`).
 */
export function evaluateCameraParallax(camPrev, camCurr, dtSec, opts = null) {
  const dt = Math.max(1e-4, Number(dtSec || (1 / 60)));
  const panVx = (camCurr.cx - camPrev.cx) / dt;
  const panVy = (camCurr.cy - camPrev.cy) / dt;
  const panVelPxS = Math.hypot(panVx, panVy);
  const zoomVel = (camCurr.scale - camPrev.scale) / dt;
  const clampedVx = Math.max(-900, Math.min(900, panVx));
  const clampedVy = Math.max(-900, Math.min(900, panVy));
  const parallaxX = Number((-(clampedVx / 900) * 6.0).toFixed(3));
  const parallaxY = Number((-(clampedVy / 900) * 6.0 - Math.max(-1, Math.min(1, zoomVel / 2.2)) * 2.5).toFixed(3));
  const motionEnergy = clamp01((panVelPxS / 420) * 0.55 + (Math.abs(zoomVel) / 1.8) * 0.65);
  let sweepProgress = clamp01(camCurr.zoomNorm * 0.72 + (0.5 + camCurr.normDx) * 0.28);
  const rawTrack = opts && opts.sweepSyncTrack;
  if (rawTrack) {
    const arr = Array.isArray(rawTrack) ? rawTrack : rawTrack.frames;
    if (Array.isArray(arr) && arr.length > 0) {
      const fIdx = Math.max(0, Math.min(arr.length - 1, Math.round(Number(opts.frameIndex ?? 0))));
      sweepProgress = clamp01(Number(arr[fIdx] ?? sweepProgress));
    }
  }
  const anchor = opts && opts.continuityAnchor;
  if (anchor && Number.isFinite(Number(anchor.target)) && Number.isFinite(Number(anchor.blend01))) {
    sweepProgress = clamp01(lerp(sweepProgress, clamp01(Number(anchor.target)), clamp01(Number(anchor.blend01))));
  }
  const sweepFixed = Number(sweepProgress.toFixed(4));
  return {
    panVelPxS: Number(panVelPxS.toFixed(2)),
    zoomVel: Number(zoomVel.toFixed(4)),
    parallaxX,
    parallaxY,
    motionEnergy: Number(motionEnergy.toFixed(4)),
    sweepProgress: sweepFixed,
    lightSweepNorm: sweepFixed,
  };
}

/**
 * Exact arc-length parameterized clockwise perimeter sampler for a rounded rectangle.
 * Starts at the top-left tangent point `(x + rad, y)` and wraps `u` cleanly modulo 1.
 * Returns `{ x, y, tx, ty }` with unit tangent vector `(tx, ty)`.
 */
export function sampleRoundedRectPerimeter(x, y, w, h, r, u) {
  const rad = Math.max(0, Math.min(Number(r) || 0, w * 0.5, h * 0.5));
  const topLen = Math.max(0, w - 2 * rad);
  const rightLen = Math.max(0, h - 2 * rad);
  const arcLen = 0.5 * Math.PI * rad;
  const total = 2 * topLen + 2 * rightLen + 4 * arcLen;
  if (total <= 1e-6) return { x, y, tx: 1, ty: 0 };
  const uu = ((Number(u) % 1) + 1) % 1;
  let d = uu * total;

  if (d <= topLen && topLen > 0) return { x: x + rad + d, y, tx: 1, ty: 0 };
  d -= topLen;
  if (d <= arcLen && arcLen > 0) {
    const a = -Math.PI * 0.5 + (d / arcLen) * (Math.PI * 0.5);
    return { x: x + w - rad + Math.cos(a) * rad, y: y + rad + Math.sin(a) * rad, tx: -Math.sin(a), ty: Math.cos(a) };
  }
  d -= arcLen;
  if (d <= rightLen && rightLen > 0) return { x: x + w, y: y + rad + d, tx: 0, ty: 1 };
  d -= rightLen;
  if (d <= arcLen && arcLen > 0) {
    const a = (d / arcLen) * (Math.PI * 0.5);
    return { x: x + w - rad + Math.cos(a) * rad, y: y + h - rad + Math.sin(a) * rad, tx: -Math.sin(a), ty: Math.cos(a) };
  }
  d -= arcLen;
  if (d <= topLen && topLen > 0) return { x: x + w - rad - d, y: y + h, tx: -1, ty: 0 };
  d -= topLen;
  if (d <= arcLen && arcLen > 0) {
    const a = Math.PI * 0.5 + (d / arcLen) * (Math.PI * 0.5);
    return { x: x + rad + Math.cos(a) * rad, y: y + h - rad + Math.sin(a) * rad, tx: -Math.sin(a), ty: Math.cos(a) };
  }
  d -= arcLen;
  if (d <= rightLen && rightLen > 0) return { x, y: y + h - rad - d, tx: 0, ty: -1 };
  d -= rightLen;
  const a = arcLen > 0 ? Math.PI + (Math.min(d, arcLen) / arcLen) * (Math.PI * 0.5) : 1.5 * Math.PI;
  return { x: x + rad + Math.cos(a) * rad, y: y + rad + Math.sin(a) * rad, tx: -Math.sin(a), ty: Math.cos(a) };
}

/**
 * Quadratic Bezier bridge interpolation for continuous light-dot transitions between stacked cards.
 */
export function evaluateOrbBridgePoint(p0, p1, ctrlX, t01) {
  const u = clamp01(Number(t01) || 0);
  const mx = Number(ctrlX);
  const my = (Number(p0.y) + Number(p1.y)) * 0.5;
  const k = 1 - u;
  return {
    x: k * k * Number(p0.x) + 2 * k * u * mx + u * u * Number(p1.x),
    y: k * k * Number(p0.y) + 2 * k * u * my + u * u * Number(p1.y),
  };
}

/**
 * Strictly one-way staggered peel-out evaluator (`onPhone -> floating`) decoupled from `cam.layerExplode`
 * so later camera segments returning `layer_explode -> 0` (such as `return_flat_hold`) never snap floating
 * cards back onto the phone chassis.
 */
export function evaluateStaggeredPeelOut(frameIndex, cardSpecs = [], opts = {}) {
  const easeOutQuint = (t) => 1 - Math.pow(1 - clamp01(t), 5);
  const f = Math.max(0, Number(frameIndex) || 0);
  const bdDur = Math.max(1, Number(opts.backdropDurationFrames ?? 64));
  const bdMinAlpha = Number(opts.backdropMinAlpha ?? 0.14);
  const bdMinScale = Number(opts.backdropMinScale ?? 0.92);
  const rimStart = Number(opts.rimStart ?? 1.08);
  const chromeRamp = Math.max(1, Number(opts.chromeRampFrames ?? 6));

  const bgProgress = easeOutQuint(clamp01(f / bdDur));
  const cards = (Array.isArray(cardSpecs) ? cardSpecs : []).map((spec) => {
    const startF = Number(spec.startFrame ?? 0);
    const durF = Math.max(1, Number(spec.durationFrames ?? 56));
    const u = easeOutQuint(clamp01((f - startF) / durF));
    const a = spec.onPhone || { x: 0, y: 0, w: 0, h: 0, r: 0 };
    const b = spec.floating || a;
    return {
      id: spec.id,
      progress: Number(u.toFixed(6)),
      x: lerp(a.x, b.x, u),
      y: lerp(a.y, b.y, u),
      w: lerp(a.w, b.w, u),
      h: lerp(a.h, b.h, u),
      r: lerp(a.r ?? 0, b.r ?? a.r ?? 0, u),
      rimIntensity: Number(((1 - u) * rimStart).toFixed(4)),
      chromeAlpha: clamp01(f / chromeRamp),
    };
  });

  return {
    backdrop: {
      progress: Number(bgProgress.toFixed(6)),
      alpha: lerp(1.0, bdMinAlpha, bgProgress),
      scale: lerp(1.0, bdMinScale, bgProgress),
    },
    cards,
  };
}

/**
 * Compute independent motion-blur amounts (camera, cursor, UI object) with readability protection.
 * Small text, waveform peaks, and selection boundaries remain razor-sharp (`0 px` blur) during reading/judgment beats.
 */
export function evaluateMotionBlur(plan, camPrev, camCurr, dtSec, cursorVel = { vx: 0, vy: 0 }, uiVelPxS = 0) {
  const mb = plan.motion_blur || {};
  const suppressReadable = mb.suppress_on_readable !== false;
  const dt = Math.max(1e-4, dtSec);

  // Camera velocity (combined pan + zoom edge velocity in canvas px/s)
  const dcx = (camCurr.cx - camPrev.cx) / dt;
  const dcy = (camCurr.cy - camPrev.cy) / dt;
  const dScalePx = Math.abs(camCurr.scale - camPrev.scale) / dt * 420;
  const camSpeed = Math.hypot(dcx, dcy) + dScalePx;
  const camDead = Number(mb.camera_speed_deadzone_px_s ?? 220);
  const camMax = Number(mb.camera_max_px ?? 0);
  let cameraBlurPx = 0;
  if (camMax > 0 && !(suppressReadable && camCurr.readable) && camCurr.mode !== 'locked_closeup') {
    cameraBlurPx = Math.min(camMax, Math.max(0, (camSpeed - camDead) / 1100) * camMax);
  }

  // Cursor velocity (independent from camera!)
  const curSpeed = Math.hypot(cursorVel.vx || 0, cursorVel.vy || 0);
  const curDead = Number(mb.cursor_speed_deadzone_px_s ?? 360);
  const curMax = Number(mb.cursor_max_px ?? 0);
  const cursorBlurPx = curMax > 0 ? Math.min(curMax, Math.max(0, (curSpeed - curDead) / 1400) * curMax) : 0;

  // UI object velocity (e.g., sliding waveform/panel, clamped to 0 on settle!)
  const uiDead = Number(mb.ui_object_speed_deadzone_px_s ?? 320);
  const uiMax = Number(mb.ui_object_max_px ?? 0);
  const uiObjectBlurPx = uiMax > 0 ? Math.min(uiMax, Math.max(0, (Math.abs(uiVelPxS) - uiDead) / 1400) * uiMax) : 0;

  return {
    cameraBlurPx: Number(cameraBlurPx.toFixed(2)),
    cameraBlurAngleDeg: Number((Math.atan2(dcy, dcx) * 180 / Math.PI).toFixed(1)),
    cursorBlurPx: Number(cursorBlurPx.toFixed(2)),
    cursorBlurAngleDeg: Number((Math.atan2(cursorVel.vy || 0, cursorVel.vx || 0) * 180 / Math.PI).toFixed(1)),
    uiObjectBlurPx: Number(uiObjectBlurPx.toFixed(2)),
  };
}

/**
 * Audit a camera plan (supports both `segments` and `waypoints` plans) for:
 *   1. Valid director modes, finite timestamps, and 3-question storyboard brief
 *   2. Required 4-field `motion_contract` on every moving shot/transition, with finite timestamps,
 *      explicit `time_base` (`timeline_sec` | `segment_local_sec`), and bounds checking -> REVIEW if missing/invalid
 *      (Legal holds / `locked_closeup` / `intentional_hold` are exempt)
 *   3. Light-perspective return-to-orthographic before readable/locked beats
 *   4. Mechanical keyframe braking (speed dropping near 0 at non-hold intermediate junctions)
 */
export function auditCameraPlan(plan, fps = 60, totalFrames = null) {
  const issues = [];
  const warnings = [];
  const reviewItems = [];
  const unitReports = [];

  const isWaypointPlan = Array.isArray(plan.waypoints) && plan.waypoints.length >= 2;
  const segs = Array.isArray(plan.segments) ? plan.segments : [];
  const planType = isWaypointPlan ? 'waypoints' : 'segments';
  const contractOwnership = isWaypointPlan
    ? 'waypoints[i].motion_contract owns the outgoing moving span [waypoints[i].t, waypoints[i+1].t] (terminal waypoint excluded)'
    : 'segments[i].motion_contract owns moving segment [segments[i].t_start, segments[i].t_end]';

  const units = [];
  if (isWaypointPlan) {
    const wps = plan.waypoints;
    for (let i = 0; i < wps.length - 1; i++) {
      const p1 = wps[i];
      const p2 = wps[i + 1];
      const samePose =
        Math.abs((p1.cx ?? 0) - (p2.cx ?? 0)) < 1e-4 &&
        Math.abs((p1.cy ?? 0) - (p2.cy ?? 0)) < 1e-4 &&
        Math.abs((p1.scale ?? 1) - (p2.scale ?? 1)) < 1e-4 &&
        Math.abs((p1.tilt_x || 0) - (p2.tilt_x || 0)) < 1e-4 &&
        Math.abs((p1.tilt_y || 0) - (p2.tilt_y || 0)) < 1e-4;
      const mode = p1.mode || (samePose ? 'locked_closeup' : 'push_in_target');
      const speedProfile = p1.speed_profile || 'continuous_through';
      const isHold = mode === 'locked_closeup' || speedProfile === 'hold' || Boolean(p1.intentional_hold) || samePose;
      units.push({
        id: p1.id || `wp_${i}`,
        owner: `waypoints[${i}]`,
        mode,
        speed_profile: speedProfile,
        is_hold: isHold,
        t_start: Number(p1.t),
        t_end: Number(p2.t),
        readable: p1.readable !== false && isHold ? true : Boolean(p1.readable),
        from: p1,
        to: p2,
        three_questions: p1.three_questions,
        motion_contract: p1.motion_contract,
        peak_time_sec: p1.peak_time_sec,
        intentional_pause_at_end: Boolean(p1.intentional_pause_at_end || p1.brake || p2.brake),
      });
    }
  } else {
    for (let i = 0; i < segs.length; i++) {
      const s = segs[i];
      const mode = s.mode || 'locked_closeup';
      const speedProfile = s.speed_profile || 'asym_cruise';
      const sFrom = s.from || {};
      const sTo = s.to || sFrom;
      const zeroCameraTravel =
        Math.abs((sFrom.cx ?? 0) - (sTo.cx ?? 0)) < 1e-4 &&
        Math.abs((sFrom.cy ?? 0) - (sTo.cy ?? 0)) < 1e-4 &&
        Math.abs((sFrom.scale ?? 1) - (sTo.scale ?? 1)) < 1e-4 &&
        Math.abs((sFrom.tilt_x || 0) - (sTo.tilt_x || 0)) < 1e-4 &&
        Math.abs((sFrom.tilt_y || 0) - (sTo.tilt_y || 0)) < 1e-4;
      const isHold = mode === 'locked_closeup'
        || speedProfile === 'hold'
        || Boolean(s.intentional_hold)
        || ((mode === 'rack_focus_shift' || mode === 'z_layer_explode') && zeroCameraTravel);
      units.push({
        id: s.id || `seg_${i}`,
        owner: `segments[${i}]`,
        mode,
        path_type: s.path_type || null,
        speed_profile: speedProfile,
        is_hold: isHold,
        t_start: Number(s.t_start),
        t_end: Number(s.t_end),
        readable: s.readable !== undefined ? Boolean(s.readable) : (mode === 'locked_closeup' || mode === 'rack_focus_shift' || mode === 'z_layer_explode'),
        from: s.from,
        to: s.to || s.from,
        pan_window: s.pan_window,
        zoom_window: s.zoom_window,
        focus_window: s.focus_window,
        three_questions: s.three_questions,
        motion_contract: s.motion_contract,
        peak_time_sec: s.peak_time_sec,
        intentional_pause_at_end: Boolean(s.intentional_pause_at_end),
      });
    }
  }

  const pushReview = (u, field, code, message, remediation) => {
    warnings.push(`${u.id} (${u.owner}) [${field}]: ${message}`);
    reviewItems.push({
      target_id: u.id,
      owner: u.owner,
      span_sec: [u.t_start, u.t_end],
      field,
      code,
      status: 'REVIEW',
      message,
      remediation,
    });
  };

  let maxT = 0;
  for (const u of units) {
    if (!Number.isFinite(u.t_start) || !Number.isFinite(u.t_end) || u.t_end <= u.t_start) {
      issues.push(`${u.owner} '${u.id}' has invalid time span [${u.t_start}, ${u.t_end}]`);
    } else {
      maxT = Math.max(maxT, u.t_end);
    }
    if (!DIRECTOR_MODES.includes(u.mode)) {
      issues.push(`${u.owner} '${u.id}' has unknown mode '${u.mode}' (allowed: ${DIRECTOR_MODES.join(', ')})`);
    }
    if (u.path_type && !PATH_TYPES.includes(u.path_type)) {
      issues.push(`${u.owner} '${u.id}' has unknown path_type '${u.path_type}' (allowed: ${PATH_TYPES.join(', ')})`);
    }
    if ((u.readable || u.mode === 'locked_closeup') && (Math.abs(u.from?.tilt_x || 0) > 0.1 || Math.abs(u.from?.tilt_y || 0) > 0.1)) {
      issues.push(`${u.owner} '${u.id}' starts a readable/locked beat while light_perspective tilt is non-zero!`);
    }
    const rawProf = u.speed_profile || 'asym_cruise';
    if (u.peak_time_sec !== undefined && u.peak_time_sec !== null && CONSTANT_VELOCITY_PROFILES.has(rawProf)) {
      warnings.push(
        `${u.owner} '${u.id}' specifies peak_time_sec=${u.peak_time_sec} on constant-velocity speed_profile '${rawProf}', which has no interior velocity peak to warp.`
      );
    }

    const q = u.three_questions || {};
    const missingQ = ['start_focus', 'motion_reveals', 'end_focus'].filter((k) => !q[k]);
    if (missingQ.length > 0) {
      pushReview(
        u,
        'three_questions',
        'MISSING_THREE_QUESTIONS',
        `missing 3-question storyboard field(s): ${missingQ.join(', ')}`,
        `Add three_questions: { start_focus, motion_reveals, end_focus } on ${u.owner} '${u.id}'.`,
      );
    }

    // Check optional pan_window / zoom_window / focus_window bounds
    for (const wKey of ['pan_window', 'zoom_window', 'focus_window']) {
      if (u[wKey] !== undefined && u[wKey] !== null) {
        const win = u[wKey];
        const validWin = Array.isArray(win) && win.length === 2
          && typeof win[0] === 'number' && typeof win[1] === 'number'
          && Number.isFinite(win[0]) && Number.isFinite(win[1])
          && win[1] > win[0]
          && win[0] >= u.t_start - 1e-4 && win[1] <= u.t_end + 1e-4;
        if (!validWin) {
          pushReview(
            u,
            wKey,
            'INVALID_CHANNEL_WINDOW',
            `${wKey}=${JSON.stringify(win)} must be [start, end] with finite numbers inside [${u.t_start}, ${u.t_end}]`,
            `Set ${wKey} to finite timeline seconds inside [${u.t_start}, ${u.t_end}].`,
          );
        }
      }
    }

    const unitFailures = [];
    if (u.is_hold) {
      unitReports.push({
        target_id: u.id,
        owner: u.owner,
        kind: 'hold',
        mode: u.mode,
        span_sec: [u.t_start, u.t_end],
        contract_status: 'NOT_REQUIRED_HOLD',
      });
      continue;
    }

    const mc = u.motion_contract;
    const remTemplate = `Add motion_contract on ${u.owner} ('${u.id}'): { follow_target, why_start_now, peak_speed_at_sec, settle_before_read_sec } (time_base: 'timeline_sec' in [${u.t_start}, ${u.t_end}] or 'segment_local_sec' in [0, ${(u.t_end - u.t_start).toFixed(2)}]).`;

    if (!mc || typeof mc !== 'object' || Array.isArray(mc)) {
      unitFailures.push('motion_contract');
      pushReview(
        u,
        'motion_contract',
        'MISSING_MOTION_CONTRACT',
        `moving ${u.mode} shot/transition omits entire motion_contract (follow_target, why_start_now, peak_speed_at_sec, settle_before_read_sec)`,
        remTemplate,
      );
    } else {
      for (const reqStr of ['follow_target', 'why_start_now']) {
        if (typeof mc[reqStr] !== 'string' || mc[reqStr].trim() === '') {
          unitFailures.push(reqStr);
          pushReview(
            u,
            `motion_contract.${reqStr}`,
            'MISSING_CONTRACT_FIELD',
            `motion_contract.${reqStr} is missing or empty`,
            `Set a concise non-empty string for ${u.owner}.motion_contract.${reqStr}.`,
          );
        }
      }

      const rawTb = mc.time_base ?? plan.time_base ?? 'timeline_sec';
      const validTimeBases = new Set(['timeline_sec', 'segment_local_sec', 'local_sec']);
      let winLo = u.t_start;
      let winHi = u.t_end;
      if (!validTimeBases.has(rawTb)) {
        unitFailures.push('time_base');
        pushReview(
          u,
          'motion_contract.time_base',
          'INVALID_TIME_BASE',
          `unsupported time_base '${rawTb}' (expected 'timeline_sec' or 'segment_local_sec')`,
          `Set motion_contract.time_base to 'timeline_sec' (range [${u.t_start}, ${u.t_end}]) or 'segment_local_sec' (range [0, ${(u.t_end - u.t_start).toFixed(2)}]).`,
        );
      } else if (rawTb === 'segment_local_sec' || rawTb === 'local_sec') {
        winLo = 0;
        winHi = Math.max(0, u.t_end - u.t_start);
      }

      const parsedTimes = {};
      for (const reqTime of ['peak_speed_at_sec', 'settle_before_read_sec']) {
        const val = mc[reqTime];
        if (val === undefined || val === null || val === '') {
          unitFailures.push(reqTime);
          pushReview(
            u,
            `motion_contract.${reqTime}`,
            'MISSING_CONTRACT_FIELD',
            `motion_contract.${reqTime} is missing`,
            `Set finite ${rawTb} number inside [${winLo}, ${winHi}] on ${u.owner}.motion_contract.${reqTime}.`,
          );
        } else if (typeof val !== 'number' || !Number.isFinite(val)) {
          unitFailures.push(reqTime);
          pushReview(
            u,
            `motion_contract.${reqTime}`,
            'NON_FINITE_TIME',
            `motion_contract.${reqTime}=${JSON.stringify(val)} must be a finite number (time_base=${rawTb})`,
            `Replace ${reqTime} with a finite number inside [${winLo}, ${winHi}].`,
          );
        } else if (val < winLo - 1e-4 || val > winHi + 1e-4) {
          unitFailures.push(reqTime);
          pushReview(
            u,
            `motion_contract.${reqTime}`,
            'TIME_OUT_OF_RANGE',
            `motion_contract.${reqTime}=${val}s lies outside valid ${rawTb} interval [${Number(winLo.toFixed(4))}, ${Number(winHi.toFixed(4))}]s`,
            `Adjust ${reqTime} into [${Number(winLo.toFixed(4))}, ${Number(winHi.toFixed(4))}]s (or declare time_base: 'segment_local_sec' if using 0-based local seconds).`,
          );
        } else {
          parsedTimes[reqTime] = val;
        }
      }

      if (parsedTimes.peak_speed_at_sec !== undefined && parsedTimes.settle_before_read_sec !== undefined) {
        if (parsedTimes.settle_before_read_sec < parsedTimes.peak_speed_at_sec - 1e-4) {
          unitFailures.push('settle_before_read_sec');
          pushReview(
            u,
            'motion_contract.settle_before_read_sec',
            'SETTLE_BEFORE_PEAK',
            `settle_before_read_sec (${parsedTimes.settle_before_read_sec}s) occurs earlier than peak_speed_at_sec (${parsedTimes.peak_speed_at_sec}s)`,
            `Ensure settle_before_read_sec >= peak_speed_at_sec within [${winLo}, ${winHi}]s.`,
          );
        }
      }
    }

    unitReports.push({
      target_id: u.id,
      owner: u.owner,
      kind: 'moving',
      mode: u.mode,
      span_sec: [u.t_start, u.t_end],
      time_base: mc?.time_base ?? plan.time_base ?? 'timeline_sec',
      contract_status: unitFailures.length === 0 ? 'PASS' : 'REVIEW',
      missing_or_invalid_fields: unitFailures,
    });
  }

  let hasScaleModeError = false;
  try {
    resolveScaleMode(undefined, plan.scale_mode, 'plan.scale_mode', 'plan.scale_mode');
  } catch (err) {
    hasScaleModeError = true;
    issues.push(String(err.message || err));
  }
  if (isWaypointPlan) {
    for (let i = 0; i < plan.waypoints.length; i++) {
      const wp = plan.waypoints[i];
      if (wp && wp.scale_mode !== undefined && wp.scale_mode !== null) {
        try {
          resolveScaleMode(wp.scale_mode, undefined, `waypoints[${i}].scale_mode`, 'plan.scale_mode');
        } catch (err) {
          hasScaleModeError = true;
          issues.push(String(err.message || err));
        }
      }
    }
  } else {
    for (let i = 0; i < segs.length; i++) {
      const s = segs[i];
      if (s && s.scale_mode !== undefined && s.scale_mode !== null) {
        try {
          resolveScaleMode(s.scale_mode, undefined, `segments[${i}].scale_mode`, 'plan.scale_mode');
        } catch (err) {
          hasScaleModeError = true;
          issues.push(String(err.message || err));
        }
      }
    }
  }

  const nFrames = totalFrames || Math.max(2, Math.round(maxT * fps));
  const speeds = [];
  if (!hasScaleModeError) {
    let prev = evaluateCameraAt(plan, 0);
    for (let f = 1; f < nFrames; f++) {
      const cur = evaluateCameraAt(plan, f / fps);
      const v = Math.hypot((cur.cx - prev.cx) * fps, (cur.cy - prev.cy) * fps) + Math.abs(cur.scale - prev.scale) * fps * 420;
      speeds.push({ f, t: Number((f / fps).toFixed(3)), v: Number(v.toFixed(1)), seg: cur.segmentId, mode: cur.mode });
      prev = cur;
    }
  }

  // Check junctions between consecutive non-hold moving units for unintentional full stops
  const brakingJunctions = [];
  for (let i = 0; i < units.length - 1; i++) {
    const a = units[i];
    const b = units[i + 1];
    if (!a.is_hold && !b.is_hold && !a.intentional_pause_at_end) {
      const jf = Math.min(speeds.length - 2, Math.max(1, Math.round(a.t_end * fps) - 1));
      const vBefore = speeds[Math.max(0, jf - 4)]?.v ?? 0;
      const vAt = speeds[jf]?.v ?? 0;
      const vAfter = speeds[Math.min(speeds.length - 1, jf + 4)]?.v ?? 0;
      if (vBefore > 60 && vAfter > 60 && vAt < 8) {
        brakingJunctions.push({
          between: [a.id, b.id],
          t_sec: a.t_end,
          v_before: vBefore,
          v_at_junction: vAt,
          v_after: vAfter,
        });
        pushReview(
          a,
          'braking_junction',
          'MECHANICAL_BRAKE_TO_ZERO',
          `mechanical brake-to-zero detected between '${a.id}' and '${b.id}' at t=${a.t_end}s (v=${vBefore} -> ${vAt} -> ${vAfter} px/s)`,
          `Use 'catmull_rom' or 'ease_in_to_cruise'/'cruise_to_settle' across '${a.id}' -> '${b.id}', or set intentional_pause_at_end: true.`,
        );
      }
    }
  }

  const status = issues.length > 0 ? 'FAIL' : (reviewItems.length > 0 || warnings.length > 0 ? 'REVIEW' : 'PASS');
  return {
    ok: issues.length === 0,
    status,
    plan_type: planType,
    contract_ownership: contractOwnership,
    unit_count: units.length,
    segment_count: segs.length,
    waypoint_count: isWaypointPlan ? plan.waypoints.length : 0,
    moving_unit_count: units.filter((u) => !u.is_hold).length,
    hold_unit_count: units.filter((u) => u.is_hold).length,
    max_speed_px_s: Number(Math.max(0, ...speeds.map(x => x.v)).toFixed(1)),
    braking_junctions: brakingJunctions,
    unit_reports: unitReports,
    review_items: reviewItems,
    issues,
    warnings,
  };
}

// Optional CLI validator mode (disabled under `-e` / `--eval` inline imports)
const isEvalMode = process.execArgv.some((f) => f === '-e' || f === '--eval' || f === '-p' || f === '--print');
const isMain = !isEvalMode && Boolean(process.argv[1]) && pathToFileURL(path.resolve(process.argv[1])).href === import.meta.url;
if (isMain) {
  const arg = (flag, fb = null) => {
    const i = process.argv.indexOf(flag);
    return i >= 0 && process.argv[i + 1] ? process.argv[i + 1] : fb;
  };
  const planPath = arg('--plan');
  if (!planPath) {
    console.error('Usage: node scripts/software_camera.mjs --plan <camera_plan.json> [--fps 60] [--frames 1080] [--audit]');
    process.exit(1);
  }
  const plan = JSON.parse(fs.readFileSync(path.resolve(planPath), 'utf-8'));
  const fps = Number(arg('--fps', '60'));
  const frames = arg('--frames', null) ? Number(arg('--frames')) : null;
  const rep = auditCameraPlan(plan, fps, frames);
  console.log(JSON.stringify(rep, null, 2));
  if (!rep.ok || rep.status === 'FAIL') process.exit(1);
  if (rep.status === 'REVIEW') process.exit(2);
}
