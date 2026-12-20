#!/usr/bin/env python3
"""apple-product-film Unified Public CLI Entrypoint.

One entrypoint for ALL three tracks (`hardware` | `software` | `hybrid`) and ALL three shot sources
(`cycles_scene` | `web_capture` | `native_capture`), NEVER probing or launching Blender unless the
project actually contains 3D Cycles shots.

Commands:
  check             Probe local toolchain (`--track software|hardware|hybrid`)
  install           Install this Skill cleanly into a target skills dir (strips cache/build + leak check)
  plan              Compile film.json -> edit-plan.json
  capture           Capture 3D UI bindings, web_capture shots, or import/validate native_capture sources
  render            Render 3D Cycles OptiX shots (no-op for web_capture / native_capture)
  encode            Encode individual shot MP4s (works for all 3 shot kinds)
  build             capture -> render (3D only) -> encode -> verify
  verify            Verify shot artifacts & MP4 technical compliance
  matte             Extract 32-bit Cryptomatte alpha mattes (3D behind-subject overlays)
  overlay           Render transparent 32-bit RGBA HTML/SVG overlays via Headless Chrome
  composite         Composite overlay MP4 previews
  build-overlay     matte -> overlay -> composite
  mix               Mix 48 kHz stems (`bgm_foley` or `passthrough` 0.0 dB)
  assemble          Assemble single-generation BT.709 Master MP4, Foley-only MP4, and Clean Plate MP4
  build-edit        mix -> assemble
  qa                Run automated tri-state QA (`PASS` / `REVIEW` / `FAIL`)
  snap-audio        Snap camera recoil impulses to audio transients
  portal-bridge     Build validated seamless 3D <-> Software portal handoff sequence
  export-workbench  Bridge clean plate + editable captions + audio to video-shotcraft Motion Workbench
  export-jianying   Export editable multi-track Windows JianYing draft
"""
from __future__ import annotations
from fractions import Fraction
from pathlib import Path
import argparse
import concurrent.futures
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
VERSION = json.loads((SKILL_ROOT / "package.json").read_text(encoding="utf-8"))["version"]
sys.path.insert(0, str(SCRIPT_DIR))

import detect_toolchain  # noqa: E402
import plan as plan_mod  # noqa: E402
import extract_crypto_matte as matte_mod  # noqa: E402
import composite_overlay as comp_mod  # noqa: E402
import mix_audio as mix_mod  # noqa: E402
import assemble_edit as edit_mod  # noqa: E402
import verify_master_mp4 as qa_mod  # noqa: E402
from blender.studio import resolve_cycles_render_settings  # noqa: E402

CORE_LEAK_RE = re.compile(
    r"([A-Za-z]:\\+Users\\+[^\\\s\"'`<>]+|/Users/[^/\s\"'`<>]+|/home/[^/\s\"'`<>]+)"
)


def _load_leak_regexes() -> list[re.Pattern]:
    """Build portability leak patterns from generic host-path regex plus optional gitignored sidecar file."""
    patterns = [CORE_LEAK_RE]
    env_p = os.environ.get("APF_LEAK_PATTERNS_FILE", "").strip()
    extra_file = Path(env_p) if env_p else (SKILL_ROOT / "leak_patterns.txt")
    if extra_file.is_file():
        for raw_line in extra_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if line and not line.startswith("#"):
                patterns.append(re.compile(line))
    return patterns


def load_plan(project: Path, out_dir: Path, recompile: bool = True) -> dict:
    plan_file = out_dir / "edit-plan.json"
    if recompile or not plan_file.exists():
        return plan_mod.compile_plan(project, out_dir)
    existing = json.loads(plan_file.read_text(encoding="utf-8"))
    proj_resolved = project.resolve()
    existing_film = (
        (Path(existing["project_root"]) / existing["film_rel"]).resolve()
        if existing.get("project_root") and existing.get("film_rel")
        else None
    )
    if existing_film != proj_resolved:
        print(f"[plan-guard] edit-plan.json belongs to '{existing_film}' (expected '{proj_resolved}'), recompiling...")
        return plan_mod.compile_plan(project, out_dir)
    return existing


def select_shots(plan: dict, shot_id: str | None) -> list[dict]:
    if not shot_id:
        return plan["shots"]
    hits = [s for s in plan["shots"] if s["id"] == shot_id]
    if not hits:
        raise KeyError(f"Shot '{shot_id}' not found in edit-plan.json (available: {[s['id'] for s in plan['shots']]})")
    return hits


def _parse_ratio(frac: str | None) -> float:
    if not frac or frac == "0/0":
        return 0.0
    if "/" in frac:
        a, b = frac.split("/", 1)
        return float(a) / max(float(b), 1e-9)
    return float(frac)


def _parse_rational_pair(frac: str | None) -> tuple[int, int] | None:
    if not frac or "/" not in str(frac):
        return None
    parts = str(frac).split("/", 1)
    try:
        num, den = int(parts[0]), int(parts[1])
    except (TypeError, ValueError):
        return None
    if den <= 0:
        return None
    return (num, den)


def _parse_optional_float(val) -> float | None:
    if val in (None, "", "N/A"):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _parse_exact_fraction(val) -> Fraction | None:
    if val in (None, "", "N/A") or isinstance(val, bool):
        return None
    if isinstance(val, Fraction):
        return val
    if isinstance(val, int):
        return Fraction(val, 1)
    if isinstance(val, float):
        if not math.isfinite(val):
            return None
        return Fraction(str(val))
    s = str(val).strip()
    if "/" in s:
        parts = s.split("/", 1)
        try:
            num, den = int(parts[0].strip()), int(parts[1].strip())
        except (TypeError, ValueError):
            return None
        return Fraction(num, den) if den != 0 else None
    try:
        fval = float(s)
        if not math.isfinite(fval):
            return None
        return Fraction(s)
    except (TypeError, ValueError):
        return None


def _ceil_ticks(ticks: Fraction, snap_tol: Fraction = Fraction(1, 10**9)) -> int:
    """Compute exact ceil(t / TB) for half-open [start, end) integer-PTS bounds, absorbing IEEE-754 ULP noise."""
    n = math.floor(ticks)
    return n if (ticks - n) <= snap_tol else (n + 1)


def _extract_frame_pts(frames: list[dict], time_base: tuple[int, int] | None) -> tuple[list[tuple[int | None, Fraction]], int]:
    """Extract (integer_pts_or_none, exact_seconds_fraction) pairs for each frame."""
    entries: list[tuple[int | None, Fraction]] = []
    missing_count = 0
    tb_frac = Fraction(time_base[0], time_base[1]) if time_base is not None else None
    for frame in frames:
        raw_pts = frame.get("pts")
        if tb_frac is not None and raw_pts not in (None, "", "N/A") and not isinstance(raw_pts, bool):
            try:
                p_int = int(raw_pts)
                entries.append((p_int, p_int * tb_frac))
                continue
            except (TypeError, ValueError):
                pass
        raw_t = frame.get("pts_time")
        t_frac = _parse_exact_fraction(raw_t)
        if t_frac is not None:
            entries.append((None, t_frac))
        else:
            missing_count += 1
    return entries, missing_count


def _validate_native_override_flags(shot: dict) -> dict[str, bool]:
    allowed = plan_mod.ALLOWED_NATIVE_CAPTURE_OVERRIDES
    unknown = sorted(k for k in shot if k.startswith("allow_") and k not in allowed)
    if unknown:
        raise ValueError(
            f"native_capture '{shot['id']}' has unsupported override key(s): {', '.join(unknown)} "
            f"(supported: {', '.join(allowed)})"
        )
    flags: dict[str, bool] = {}
    for k in allowed:
        if k in shot:
            val = shot[k]
            if not isinstance(val, bool):
                raise ValueError(f"native_capture '{shot['id']}' {k} must be a boolean (got {val!r})")
            flags[k] = val
        else:
            flags[k] = False
    return flags


def import_native_capture(plan: dict, out_dir: Path, shot: dict) -> dict:
    """Import and audit a native app screen recording (MP4/MOV/MKV) or external frame sequence."""
    tc = detect_toolchain.collect_report(include_blender=False, track=plan.get("track", "software"))
    ffmpeg = tc["ffmpeg"]["executable"]
    ffprobe = tc["ffprobe"]
    if not ffmpeg or not ffprobe:
        raise RuntimeError("FFmpeg & ffprobe required for native_capture import")

    project_root = Path(plan["project_root"])
    seq_dir = out_dir / shot["plate_rel_dir"]
    manifest_path = seq_dir / "capture_manifest.json"
    dur = int(shot["duration_frames"])
    fps = int(plan["fps"])
    w, h = int(plan["resolution"][0]), int(plan["resolution"][1])
    expected_sig = shot["cache_key"]
    audit_ver = plan_mod.NATIVE_CAPTURE_AUDIT_VERSION
    audit_rev = plan_mod.NATIVE_CAPTURE_AUDIT_REVISION
    overrides = _validate_native_override_flags(shot)

    if manifest_path.exists():
        old = json.loads(manifest_path.read_text(encoding="utf-8"))
        old_audit = old.get("source_audit") if isinstance(old.get("source_audit"), dict) else {}
        audit_ok = True
        if shot.get("source_video_rel"):
            audit_ok = (
                old_audit.get("audit_version") == audit_ver
                and old_audit.get("audit_revision") == audit_rev
                and isinstance(old_audit.get("selected_video_stream_index"), int)
                and not isinstance(old_audit.get("selected_video_stream_index"), bool)
                and old_audit.get("selected_video_stream_spec") == "0:v:0"
                and isinstance(old_audit.get("audited_window_sec"), list)
                and len(old_audit.get("audited_window_sec")) == 2
                and isinstance(old_audit.get("probed_sample_count"), int)
                and old_audit.get("probed_sample_count", 0) >= 1
            )
        if old.get("cache_key") == expected_sig and old.get("frame_count") == dur and audit_ok:
            if all((seq_dir / f"frame_{i:04d}.png").exists() for i in range(1, dur + 1)):
                print(f"[native_capture] Cache HIT ({expected_sig}): {shot['plate_rel_dir']} ({dur} frames)")
                return old

    probe_summary: dict = {
        "kind": "native_capture",
        "audit_version": audit_ver,
        "audit_revision": audit_rev,
        "exceptions_enabled": sorted(k for k, v in overrides.items() if v),
    }
    extract_cmd: list[str]
    stage_parent = seq_dir.parent
    stage_parent.mkdir(parents=True, exist_ok=True)

    if shot.get("source_video_rel"):
        src_vid = (project_root / shot["source_video_rel"]).resolve()
        raw = subprocess.check_output(
            [
                ffprobe, "-v", "error", "-count_frames",
                "-show_entries",
                "stream=index,codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,nb_read_frames,start_pts,start_time,duration,time_base,sample_rate,channels:format=duration,start_time",
                "-of", "json", str(src_vid),
            ],
            text=True, encoding="utf-8",
        )
        info = json.loads(raw)
        video_streams = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
        v = video_streams[0] if video_streams else None
        a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
        if not v:
            raise ValueError(f"native_capture '{shot['id']}' source video has no video stream: {src_vid}")
        selected_v_index = int(v.get("index", 0))
        selected_v_spec = "0:v:0"

        r_fps = _parse_ratio(v.get("r_frame_rate"))
        avg_fps = _parse_ratio(v.get("avg_frame_rate"))
        exp_src_fps = float(shot.get("expected_source_fps", fps))
        is_cfr = abs(r_fps - avg_fps) < 0.25
        v_tb = _parse_rational_pair(v.get("time_base"))
        tb_frac = Fraction(v_tb[0], v_tb[1]) if v_tb is not None else None
        tb_sec = float(tb_frac) if tb_frac is not None else 0.0

        v_start_pts = v.get("start_pts")
        if tb_frac is not None and v_start_pts not in (None, "", "N/A") and not isinstance(v_start_pts, bool):
            try:
                origin_frac = int(v_start_pts) * tb_frac
            except (TypeError, ValueError):
                origin_frac = _parse_exact_fraction(v.get("start_time")) or _parse_exact_fraction((info.get("format") or {}).get("start_time")) or Fraction(0, 1)
        else:
            origin_frac = _parse_exact_fraction(v.get("start_time"))
            if origin_frac is None:
                origin_frac = _parse_exact_fraction((info.get("format") or {}).get("start_time"))
            if origin_frac is None:
                origin_frac = Fraction(0, 1)

        v_start_time = _parse_optional_float(v.get("start_time"))
        fmt_start_time = _parse_optional_float((info.get("format") or {}).get("start_time"))
        time_origin_sec = float(origin_frac)

        ss_frac = _parse_exact_fraction(shot.get("source_start_sec", 0.0))
        if ss_frac is None:
            ss_frac = Fraction(0, 1)
        req_dur_frac = Fraction(dur, fps)
        win_start_frac = origin_frac + ss_frac
        win_end_frac = win_start_frac + req_dur_frac
        ss = float(ss_frac)
        req_dur_sec = float(req_dur_frac)
        win_start = float(win_start_frac)
        win_end = float(win_end_frac)
        nom_fps_for_cov = avg_fps if avg_fps > 0 else exp_src_fps
        nom_period_sec = 1.0 / max(nom_fps_for_cov, 1.0)

        av_start_delta_ms = None
        av_dur_delta_ms = None
        if a:
            v_st = v_start_time if v_start_time is not None else 0.0
            a_st = _parse_optional_float(a.get("start_time"))
            a_st = a_st if a_st is not None else 0.0
            av_start_delta_ms = round((a_st - v_st) * 1000.0, 2)
            v_du = _parse_optional_float(v.get("duration")) or _parse_optional_float((info.get("format") or {}).get("duration")) or 0.0
            a_du = _parse_optional_float(a.get("duration"))
            a_du = a_du if a_du is not None else v_du
            av_dur_delta_ms = round((a_du - v_du) * 1000.0, 2)

        def _probe_frames(read_interval: str | None) -> tuple[list[tuple[int | None, Fraction]], int]:
            cmd = [
                ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "frame=pts,pts_time", "-of", "json",
            ]
            if read_interval:
                cmd.extend(["-read_intervals", read_interval])
            cmd.append(str(src_vid))
            pts_raw = subprocess.check_output(cmd, text=True, encoding="utf-8")
            payload = json.loads(pts_raw)
            return _extract_frame_pts(payload.get("frames") or [], v_tb)

        probe_start = max(time_origin_sec, win_start - 0.1)
        probe_end = win_end + max(0.25, 4.0 * nom_period_sec)
        probed_entries, missing_pts_count = _probe_frames(f"{probe_start:.6f}%{probe_end:.6f}")

        start_cov_tol = max(nom_period_sec * 1.5, 0.05)
        end_cov_tol = max(nom_period_sec * 2.0, 0.05)
        ranged_covered = (
            bool(probed_entries)
            and float(probed_entries[0][1]) <= win_start + start_cov_tol
            and float(probed_entries[-1][1]) >= win_end - end_cov_tol
        )
        probe_mode = "ranged"
        if not ranged_covered and probed_entries and missing_pts_count == 0:
            # Some containers/GOP structures seek imperfectly with -read_intervals; retry once with full scan.
            probed_entries, missing_pts_count = _probe_frames(None)
            probe_mode = "full_scan_fallback"

        if not probed_entries:
            if missing_pts_count > 0:
                raise ValueError(
                    f"native_capture '{shot['id']}' missing video PTS timestamps "
                    f"(window=[{ss:.6f}, {ss + req_dur_sec:.6f}), missing_frames={missing_pts_count})."
                )
            raise ValueError(
                f"native_capture '{shot['id']}' missing video PTS timestamps "
                f"(window=[{ss:.6f}, {ss + req_dur_sec:.6f}), no frame entries returned)."
            )
        if missing_pts_count > 0:
            raise ValueError(
                f"native_capture '{shot['id']}' has {missing_pts_count} frame(s) with missing PTS timestamps "
                f"while auditing window [{win_start:.6f}, {win_end:.6f})."
            )

        use_int_pts_trim = tb_frac is not None and all(e[0] is not None for e in probed_entries)
        if use_int_pts_trim:
            start_pts = _ceil_ticks(win_start_frac / tb_frac)
            end_pts = _ceil_ticks(win_end_frac / tb_frac)
            win_entries = [e for e in probed_entries if start_pts <= e[0] < end_pts]
            prev_entry = max((e for e in probed_entries if e[0] < start_pts), key=lambda e: e[0], default=None)
        else:
            start_pts = None
            end_pts = None
            tol_frac = Fraction(1, 10**9)
            win_entries = [e for e in probed_entries if (win_start_frac - tol_frac) <= e[1] < (win_end_frac - tol_frac)]
            prev_entry = max((e for e in probed_entries if e[1] < (win_start_frac - tol_frac)), key=lambda e: e[1], default=None)

        if not win_entries or (dur >= 2 and req_dur_sec >= nom_period_sec * 1.5 and len(win_entries) < 2):
            raise ValueError(
                f"native_capture '{shot['id']}' insufficient PTS coverage for requested window "
                f"[{ss:.6f}, {ss + req_dur_sec:.6f}) (audited=[{win_start:.6f}, {win_end:.6f}), "
                f"probed_range=[{float(probed_entries[0][1]):.6f}, {float(probed_entries[-1][1]):.6f}], "
                f"window_samples={len(win_entries)})."
            )
        win_pts = [float(e[1]) for e in win_entries]
        prev_pts_frac = prev_entry[1] if prev_entry is not None else None
        prev_pts = float(prev_pts_frac) if prev_pts_frac is not None else None
        left_gap_sec = float(win_entries[0][1] - win_start_frac)
        right_gap_sec = float(win_end_frac - win_entries[-1][1])
        if win_pts[0] > win_start + start_cov_tol or win_pts[-1] < win_end - end_cov_tol:
            raise ValueError(
                f"native_capture '{shot['id']}' PTS timestamps do not cover requested window "
                f"[{ss:.6f}, {ss + req_dur_sec:.6f}) (audited=[{win_start:.6f}, {win_end:.6f}), "
                f"window_pts_range=[{win_pts[0]:.6f}, {win_pts[-1]:.6f}], samples={len(win_pts)})."
            )

        pts_diffs = [float(win_entries[i][1] - win_entries[i - 1][1]) * 1000.0 for i in range(1, len(win_entries))]
        boundary_checked_diffs = list(pts_diffs)
        if left_gap_sec > 1e-9 and prev_pts_frac is not None:
            boundary_checked_diffs.insert(0, float(win_entries[0][1] - prev_pts_frac) * 1000.0)
        monotonic_pts = all(d > 0.0 for d in boundary_checked_diffs)
        nom_period_ms = 1000.0 / max(r_fps if (is_cfr and r_fps > 0) else avg_fps, 1.0)
        max_pts_jitter_ms = round(max((abs(d - nom_period_ms) for d in boundary_checked_diffs), default=0.0), 3)
        left_boundary_gap_ms = round(max(0.0, left_gap_sec) * 1000.0, 3)
        right_boundary_gap_ms = round(max(0.0, right_gap_sec) * 1000.0, 3)

        probe_summary.update({
            "source_video": str(src_vid),
            "video_stream_count": len(video_streams),
            "selected_video_stream_index": selected_v_index,
            "selected_video_stream_spec": selected_v_spec,
            "source_width": int(v.get("width", 0)),
            "source_height": int(v.get("height", 0)),
            "r_frame_rate": v.get("r_frame_rate"),
            "avg_frame_rate": v.get("avg_frame_rate"),
            "actual_fps": round(avg_fps, 3),
            "time_base": v.get("time_base"),
            "time_origin_sec": round(time_origin_sec, 6),
            "requested_window_sec": [round(ss, 6), round(ss + req_dur_sec, 6)],
            "audited_window_sec": [round(win_start, 6), round(win_end, 6)],
            "audited_pts_range": [start_pts, end_pts] if use_int_pts_trim else None,
            "probed_pts_first_sec": round(win_pts[0], 6),
            "probed_pts_last_sec": round(win_pts[-1], 6),
            "probed_sample_count": len(win_pts),
            "left_boundary_gap_ms": left_boundary_gap_ms,
            "right_boundary_gap_ms": right_boundary_gap_ms,
            "probe_mode": probe_mode,
            "is_cfr": is_cfr,
            "monotonic_pts": monotonic_pts,
            "max_pts_jitter_ms": max_pts_jitter_ms,
            "has_audio": bool(a),
            "av_start_delta_ms": av_start_delta_ms,
            "av_duration_delta_ms": av_dur_delta_ms,
        })
        if not monotonic_pts:
            raise ValueError(
                f"native_capture '{shot['id']}' has non-monotonic video PTS timestamps "
                f"in window [{win_start:.6f}, {win_end:.6f}) (samples={len(win_pts)})!"
            )
        if not overrides["allow_vfr"] and (
            (prev_pts_frac is None and left_gap_sec > tb_sec + 0.008 + 1e-6)
            or left_gap_sec > nom_period_sec + tb_sec + 0.008 + 1e-6
        ):
            raise ValueError(
                f"native_capture '{shot['id']}' failed left-boundary PTS coverage check "
                f"in window [{ss:.3f}, {ss + req_dur_sec:.3f}) (audited=[{win_start:.3f}, {win_end:.3f}), "
                f"samples={len(win_pts)}, left_boundary_gap_ms={left_boundary_gap_ms}ms, "
                f"first_window_pts={win_pts[0]:.6f}, prev_pts={prev_pts}, "
                f"max_pts_jitter_ms={max_pts_jitter_ms}ms)."
            )
        if not overrides["allow_vfr"] and right_gap_sec > nom_period_sec + tb_sec + 0.008 + 1e-6:
            raise ValueError(
                f"native_capture '{shot['id']}' failed right-boundary PTS coverage check "
                f"in window [{ss:.3f}, {ss + req_dur_sec:.3f}) (audited=[{win_start:.3f}, {win_end:.3f}), "
                f"samples={len(win_pts)}, right_boundary_gap_ms={right_boundary_gap_ms}ms, "
                f"last_window_pts={win_pts[-1]:.6f}, max_pts_jitter_ms={max_pts_jitter_ms}ms)."
            )
        if not overrides["allow_vfr"] and (not is_cfr or max_pts_jitter_ms > 8.0):
            raise ValueError(
                f"native_capture '{shot['id']}' failed CFR/PTS stability check "
                f"in window [{ss:.3f}, {ss + req_dur_sec:.3f}) (audited=[{win_start:.3f}, {win_end:.3f}), "
                f"samples={len(win_pts)}, is_cfr={is_cfr}, r_frame_rate={v.get('r_frame_rate')}, "
                f"avg_frame_rate={v.get('avg_frame_rate')}, max_pts_jitter_ms={max_pts_jitter_ms}ms > 8.0ms)."
            )
        if is_cfr and 2.0 < max_pts_jitter_ms <= 8.0:
            print(
                f"[capture][WARN] native_capture '{shot['id']}' has mild source PTS jitter "
                f"({max_pts_jitter_ms}ms) in [{win_start:.3f}, {win_end:.3f}); normalizing onto strict {fps}fps frame clock via ffmpeg."
            )
        if not overrides["allow_fps_resample"] and abs(avg_fps - exp_src_fps) > 1.0:
            raise ValueError(
                f"native_capture '{shot['id']}' source fps mismatch "
                f"(actual_fps={round(avg_fps, 3)} vs expected={exp_src_fps}) "
                f"for window [{ss:.3f}, {ss + req_dur_sec:.3f})."
            )
        if not overrides["allow_av_drift"] and a:
            if av_start_delta_ms is not None and abs(av_start_delta_ms) > 40.0:
                raise ValueError(
                    f"native_capture '{shot['id']}' audio/video start offset {av_start_delta_ms}ms exceeds 40ms!"
                )
            if av_dur_delta_ms is not None and abs(av_dur_delta_ms) > 100.0:
                raise ValueError(
                    f"native_capture '{shot['id']}' audio/video duration mismatch {av_dur_delta_ms}ms exceeds 100ms!"
                )

        if fmt_start_time is not None and abs(time_origin_sec - fmt_start_time) > 1e-3:
            extract_ss = max(0.0, win_start - fmt_start_time)
        else:
            extract_ss = ss
        fast_seek = max(0.0, extract_ss - 0.5)
        if use_int_pts_trim:
            trim_clause = f"trim=start_pts={start_pts}:end_pts={end_pts}"
        else:
            trim_start = max(0.0, win_start) if win_start >= 0.0 else win_start
            trim_clause = f"trim=start={trim_start:.6f}:end={win_end:.6f}"
        trimmed_span_sec = float(win_entries[-1][1] - win_entries[0][1]) + nom_period_sec
        if overrides["allow_vfr"] and trimmed_span_sec < req_dur_sec - 1e-4:
            setpts_clause = f"setpts=PTS-({win_start:.9f})/TB"
        else:
            setpts_clause = "setpts=PTS-STARTPTS"
        extract_cmd = [ffmpeg, "-y", "-v", "error", "-copyts"]
        if fast_seek > 0.0:
            extract_cmd.extend(["-ss", f"{fast_seek:.6f}"])
        extract_cmd.extend([
            "-i", str(src_vid),
            "-map", selected_v_spec,
            "-vf", (
                f"{trim_clause},"
                f"{setpts_clause},"
                f"fps=fps={fps}:start_time=0:eof_action=round,"
                f"scale={w}:{h}:flags=lanczos,format=rgb24"
            ),
            "-frames:v", str(dur),
        ])
    else:
        src_dir = (project_root / shot["source_sequence_rel"]).resolve()
        pat = shot.get("source_pattern", "frame_%04d.png")
        extract_cmd = [
            ffmpeg, "-y", "-v", "error",
            "-framerate", str(shot.get("expected_source_fps", fps)),
            "-start_number", str(shot.get("source_first_frame", 1)), "-start_number_range", "1",
            "-i", str(src_dir / pat),
            "-vf", f"fps={fps},scale={w}:{h}:flags=lanczos,format=rgb24",
            "-frames:v", str(dur),
        ]
        probe_summary.update({
            "source_sequence_dir": str(src_dir),
            "source_pattern": pat,
            "source_first_frame": shot.get("source_first_frame", 1),
            "actual_fps": shot.get("expected_source_fps", fps),
            "is_cfr": True,
            "monotonic_pts": True,
        })

    # Stage extraction & manifest before atomically replacing any existing valid output directory.
    stage_root = Path(tempfile.mkdtemp(prefix=f".native_stage_{shot['id']}_", dir=str(stage_parent)))
    stage_dir = stage_root / "seq"
    backup_dir = stage_root / "_backup"
    stage_dir.mkdir(parents=True, exist_ok=True)
    moved_old = False
    placed_new = False
    keep_backup = False
    try:
        subprocess.run([*extract_cmd, str(stage_dir / "frame_%04d.png")], check=True)
        actual_count = sum(1 for i in range(1, dur + 1) if (stage_dir / f"frame_{i:04d}.png").exists())
        if actual_count != dur:
            raise RuntimeError(f"native_capture '{shot['id']}' extracted {actual_count}/{dur} frames")

        sha = hashlib.sha256()
        for i in range(1, dur + 1):
            sha.update((stage_dir / f"frame_{i:04d}.png").read_bytes())

        manifest = {
            "shot_id": shot["id"],
            "shot_kind": "native_capture",
            "cache_key": expected_sig,
            "width": w,
            "height": h,
            "fps": fps,
            "frame_count": actual_count,
            "sequence_sha256": sha.hexdigest(),
            "source_audit": probe_summary,
        }
        (stage_dir / "capture_manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )

        if seq_dir.exists():
            os.replace(seq_dir, backup_dir)
            moved_old = True
        try:
            os.replace(stage_dir, seq_dir)
            placed_new = True
        except Exception as swap_err:
            if moved_old and backup_dir.exists() and not seq_dir.exists():
                try:
                    os.replace(backup_dir, seq_dir)
                except Exception as restore_err:
                    keep_backup = True
                    raise RuntimeError(
                        f"native_capture swap failed ({swap_err}) and restore failed ({restore_err}); "
                        f"previous output preserved at {backup_dir.resolve()}"
                    ) from restore_err
            raise
    finally:
        if not keep_backup:
            shutil.rmtree(stage_root, ignore_errors=True)

    print(
        f"[native_capture] Imported {actual_count} PNG frames ({w}x{h} @ {fps}fps; "
        f"src_fps={probe_summary.get('actual_fps')}, cfr={probe_summary.get('is_cfr')}, "
        f"av_start_delta_ms={probe_summary.get('av_start_delta_ms')}) -> {seq_dir}"
    )
    return manifest


def run_capture(plan: dict, out_dir: Path, shot_id: str | None) -> None:
    node = shutil.which("node")
    cap_script = SCRIPT_DIR / "capture_ui.mjs"
    project_root = Path(plan["project_root"])

    for shot in select_shots(plan, shot_id):
        skind = shot["kind"]

        if skind == "native_capture":
            import_native_capture(plan, out_dir, shot)
            continue

        if skind == "web_capture":
            if not node:
                raise RuntimeError("Node.js not found in PATH")
            seq_dir = out_dir / shot["plate_rel_dir"]
            manifest_path = seq_dir / "capture_manifest.json"
            expected_sig = shot["cache_key"]
            dur = int(shot["duration_frames"])

            if manifest_path.exists():
                old = json.loads(manifest_path.read_text(encoding="utf-8"))
                if old.get("cache_key") == expected_sig and old.get("frame_count") == dur:
                    if all((seq_dir / f"frame_{i:04d}.png").exists() for i in range(1, dur + 1)):
                        print(f"[capture:web] Cache HIT ({expected_sig}): {shot['plate_rel_dir']} ({dur} frames)")
                        continue

            if seq_dir.exists():
                shutil.rmtree(seq_dir)
            seq_dir.mkdir(parents=True, exist_ok=True)

            if shot.get("capture_script_rel"):
                custom = (project_root / shot["capture_script_rel"]).resolve()
                cmd = [
                    node, str(custom),
                    "--plan", str(out_dir / "edit-plan.json"),
                    "--shot", shot["id"],
                    "--out", str(seq_dir),
                    "--skill-dir", str(SKILL_ROOT),
                    "--cache-key", expected_sig,
                ]
                print(f"[capture:web] Running project virtual-60Hz capture script '{shot['capture_script_rel']}' ({dur} frames)...")
                subprocess.run(cmd, check=True)
            else:
                cmd = [
                    node, str(cap_script),
                    "--plan", str(out_dir / "edit-plan.json"),
                    "--shot", shot["id"],
                    "--out", str(seq_dir),
                    "--cache-key", expected_sig,
                ]
                print(f"[capture:web] Capturing web app '{shot['ui_source_id']}' for shot '{shot['id']}' ({dur} frames)...")
                subprocess.run(cmd, check=True)
            continue

        # 3D Cycles shot UI bindings
        for ub in shot.get("ui_bindings", []):
            if not node:
                raise RuntimeError("Node.js not found in PATH")
            seq_dir = out_dir / ub["sequence_rel_dir"]
            manifest_path = seq_dir / "capture_manifest.json"
            ui_spec = plan["ui_sources"][ub["ui_source_id"]]
            expected_sig = hashlib.sha256(json.dumps({
                "html_sha256": ui_spec["html_sha256"],
                "dependencies_sha256": ui_spec.get("dependencies_sha256"),
                "width": ui_spec["width"],
                "height": ui_spec["height"],
                "dpr": ui_spec["dpr"],
                "duration_frames": shot["duration_frames"],
                "pad_pre": shot["motion_pad_before"],
                "pad_post": shot["motion_pad_after"],
                "events": shot["events"],
                "binding": ub,
            }, sort_keys=True).encode("utf-8")).hexdigest()[:16]

            if manifest_path.exists():
                old = json.loads(manifest_path.read_text(encoding="utf-8"))
                if old.get("cache_key") == expected_sig and old.get("frame_count") == ub["capture_frames"]:
                    all_ok = all((seq_dir / f"frame_{i:04d}.png").exists() for i in range(1, ub["capture_frames"] + 1))
                    if all_ok:
                        print(f"[capture] Cache HIT ({expected_sig}): {ub['sequence_rel_dir']} ({ub['capture_frames']} frames)")
                        continue

            if seq_dir.exists():
                shutil.rmtree(seq_dir)
            seq_dir.mkdir(parents=True, exist_ok=True)
            cmd = [
                node, str(cap_script),
                "--plan", str(out_dir / "edit-plan.json"),
                "--shot", shot["id"],
                "--instance", ub["instance_id"],
                "--out", str(seq_dir),
                "--cache-key", expected_sig,
            ]
            print(f"[capture] Capturing real UI '{ub['ui_source_id']}' for {shot['id']}/{ub['instance_id']} ({ub['capture_frames']} frames)...")
            subprocess.run(cmd, check=True)


def shot_variant_dir(out_dir: Path, shot_id: str, variant: str, preview: bool) -> Path:
    suffix = f"{variant}_preview" if preview else variant
    return out_dir / "renders" / f"{shot_id}__{suffix}"


def effective_render_cache_key(
    plan: dict, out_dir: Path, shot: dict, variant: str, samples: int, res_scale: float, *, preview: bool = False
) -> str:
    ui_digests = {}
    for ub in shot.get("ui_bindings", []):
        mpath = out_dir / ub["sequence_rel_dir"] / "capture_manifest.json"
        if mpath.exists():
            ui_digests[ub["instance_id"]] = json.loads(mpath.read_text(encoding="utf-8")).get("sequence_sha256", "")
    payload = {
        "shot_cache_key": shot["cache_key"],
        "ui_digests": ui_digests,
        "variant": variant,
        "preview": bool(preview),
        "samples": samples,
        "res_scale": res_scale,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def frame_is_complete(shot_dir: Path, bframe: int, cache_key: str, *, require_observed_state: bool = True) -> bool:
    meta_f = shot_dir / "frames" / f"frame_{bframe:04d}.meta.json"
    beauty_f = shot_dir / "beauty" / f"beauty_{bframe:04d}.exr"
    crypto_f = shot_dir / "crypto" / f"crypto_{bframe:04d}.exr"
    disp_f = shot_dir / "display" / f"display_{bframe:04d}.png"
    if not (meta_f.exists() and beauty_f.exists() and crypto_f.exists() and disp_f.exists()):
        return False
    if beauty_f.stat().st_size < 1024 or crypto_f.stat().st_size < 1024 or disp_f.stat().st_size < 512:
        return False
    try:
        meta = json.loads(meta_f.read_text(encoding="utf-8"))
        if meta.get("cache_key") != cache_key or meta.get("blender_frame") != bframe:
            return False
        if require_observed_state and not isinstance(meta.get("observed_state"), dict):
            return False
        return True
    except Exception:
        return False


def poll_peak_vram_mib() -> int | None:
    gpu = detect_toolchain.probe_gpu_vram()
    if gpu.get("gpus"):
        return max(g["memory_used_mib"] for g in gpu["gpus"])
    return None


def shot_window(shot: dict, start: int | None, end: int | None) -> tuple[int, int]:
    duration = shot["duration_frames"]
    first = max(0, start) if start is not None else 0
    stop = min(duration, end) if end is not None else duration
    if stop <= first:
        raise ValueError(f"Empty frame range [{first}, {stop}) for shot '{shot['id']}'")
    return first, stop


def shot_output(plan: dict, shot: dict, variant: str, preview: bool, first: int, stop: int) -> tuple[str, int, int]:
    suffix = f"__{variant}_preview" if preview else ("" if variant == "default" else f"__{variant}")
    if (first, stop) != (0, shot["duration_frames"]):
        suffix += f"__f{first}-{stop}"
    width, height = plan["resolution"]
    if preview:
        # H.264 yuv420p requires even dimensions, including half-size previews.
        width, height = width // 4 * 2, height // 4 * 2
    return f"{shot['id']}{suffix}", width, height


def run_render(
    plan: dict,
    out_dir: Path,
    shot_id: str | None,
    start_local: int | None,
    end_local: int | None,
    samples_override: int | None,
    preview: bool,
    variant: str,
    batch_size: int,
    allow_cpu_preview: bool = False,
    workers: int = 1,
) -> None:
    shots = select_shots(plan, shot_id)
    shots_3d = [s for s in shots if s.get("is_3d", s.get("kind") in plan_mod.HARDWARE_SHOT_KINDS)]
    if not shots_3d:
        print("[render] Skipped Blender: selected shot(s) contain no 3D Cycles scenes (software/native track).")
        return

    if samples_override is not None:
        resolve_cycles_render_settings(samples_override, preview=preview, preserve_samples=True)

    tc = detect_toolchain.collect_report(include_blender=True, track=plan.get("track", "hybrid"))
    blender = tc["blender"]["executable"]
    if not blender:
        raise RuntimeError("Blender 4.5 LTS executable not found (required for 3D Cycles shots)")
    if not preview and not tc["stage_readiness"]["render_final_optix"]:
        raise RuntimeError("OptiX device probe FAILED! Final hardware render aborted per v3.1 contract.")
    if preview and not tc["stage_readiness"]["render_final_optix"] and not allow_cpu_preview:
        raise RuntimeError("OptiX not available; pass --allow-cpu-preview explicitly for CPU test preview.")

    entry = SCRIPT_DIR / "cycles_studio_template.py"
    for shot in shots_3d:
        s_local, e_local = shot_window(shot, start_local, end_local)

        samples = resolve_cycles_render_settings(
            samples_override if samples_override is not None else int(shot["samples"]),
            preview=preview,
            preserve_samples=(samples_override is not None),
        )["samples"]
        res_scale = 0.5 if preview else 1.0
        shot_dir = shot_variant_dir(out_dir, shot["id"], variant, preview)
        shot_dir.mkdir(parents=True, exist_ok=True)
        cache_key = effective_render_cache_key(plan, out_dir, shot, variant, samples, res_scale, preview=preview)

        key_file = shot_dir / "cache_key.txt"
        if key_file.exists() and key_file.read_text(encoding="utf-8").strip() != cache_key:
            print(f"[render] Input change detected for {shot['id']} ({variant}): invalidating stale cache ({key_file.read_text().strip()} -> {cache_key})")
            for sub in ("beauty", "crypto", "display", "frames"):
                sp = shot_dir / sub
                if sp.exists():
                    shutil.rmtree(sp)
        key_file.write_text(cache_key, encoding="utf-8")

        requested_bframes = list(range(s_local + 1, e_local + 1))
        pending = [bf for bf in requested_bframes if not frame_is_complete(shot_dir, bf, cache_key)]
        skipped = len(requested_bframes) - len(pending)
        if skipped:
            print(f"[render] Resume cache HIT: skipping {skipped}/{len(requested_bframes)} completed frames for {shot['id']} ({variant})")
        if not pending:
            print(f"[render] All {len(requested_bframes)} frames already up-to-date for {shot['id']} ({variant})")
            continue

        eff_batch_size = batch_size
        if workers > 1 and len(pending) > 1:
            eff_batch_size = min(batch_size, max(1, math.ceil(len(pending) / workers)))

        batches: list[list[int]] = []
        cur: list[int] = []
        for bf in pending:
            if cur and (bf != cur[-1] + 1 or len(cur) >= eff_batch_size):
                batches.append(cur)
                cur = [bf]
            else:
                cur.append(bf)
        if cur:
            batches.append(cur)

        metrics_file = shot_dir / "render_metrics.json"
        if metrics_file.exists():
            metrics = json.loads(metrics_file.read_text(encoding="utf-8"))
            metrics["samples"] = samples
            metrics["res_scale"] = res_scale
            metrics["cache_key"] = cache_key
            metrics["blender_version"] = tc["blender"].get("version")
            metrics["optix_devices"] = tc["blender"].get("optix_devices", [])
        else:
            metrics = {
                "shot_id": shot["id"],
                "variant": variant,
                "preview": preview,
                "blender_version": tc["blender"].get("version"),
                "optix_devices": tc["blender"].get("optix_devices", []),
                "samples": samples,
                "res_scale": res_scale,
                "cache_key": cache_key,
                "batches": [],
            }

        metrics_lock = threading.Lock()
        blend_already_exists = (shot_dir / f"{shot['id']}.blend").exists()

        def _run_batch(bi: int, batch: list[int]) -> None:
            bf_start, bf_end = batch[0], batch[-1]
            t0 = time.perf_counter()
            vram_before = poll_peak_vram_mib()
            cmd = [
                blender, "-b", "--factory-startup",
                "-P", str(entry), "--",
                "--plan", str(out_dir / "edit-plan.json"),
                "--shot", shot["id"],
                "--out", str(shot_dir),
                "--cache-key", cache_key,
                "--variant", variant,
                "--samples", str(samples),
                "--res-scale", str(res_scale),
                "--frame-start", str(bf_start),
                "--frame-end", str(bf_end),
            ]
            if preview:
                cmd.append("--preview")
            if allow_cpu_preview:
                cmd.append("--allow-cpu-preview")
            if bi > 1 and (workers > 1 or blend_already_exists):
                cmd.append("--no-save-blend")
            mode_tag = " [preview]" if preview else ""
            with metrics_lock:
                print(f"[render] {shot['id']} ({variant}){mode_tag} batch {bi}/{len(batches)}: Blender frames [{bf_start}..{bf_end}] @ {samples} spp...")
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
            peak_vram = vram_before or 0
            log_lines = []
            assert proc.stdout is not None
            for line in proc.stdout:
                log_lines.append(line)
                if "Fra:" in line and "Mem:" in line:
                    v = poll_peak_vram_mib()
                    if v and v > peak_vram:
                        peak_vram = v
                if line.startswith("[studio]") or line.startswith("[cycles]") or "Error" in line or "Traceback" in line:
                    with metrics_lock:
                        print(" ", line.rstrip())
            rc = proc.wait()
            elapsed = round(time.perf_counter() - t0, 2)
            (shot_dir / f"blender_batch_{bf_start:04d}_{bf_end:04d}.log").write_text("".join(log_lines), encoding="utf-8")
            if rc != 0:
                raise RuntimeError(f"Blender failed on frames [{bf_start}..{bf_end}] (exit {rc}); check log in {shot_dir}")

            missing = [bf for bf in batch if not frame_is_complete(shot_dir, bf, cache_key)]
            if missing:
                raise RuntimeError(f"Render incomplete! Missing frames after Blender exit: {missing[:10]}")

            n_frames = len(batch)
            with metrics_lock:
                metrics["batches"].append({
                    "blender_frames": [bf_start, bf_end],
                    "count": n_frames,
                    "elapsed_sec": elapsed,
                    "sec_per_frame": round(elapsed / n_frames, 3),
                    "peak_vram_mib_sampled": peak_vram or None,
                })
                metrics["disk_bytes"] = sum(f.stat().st_size for f in shot_dir.rglob("*") if f.is_file())
                metrics_file.write_text(json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8")
                print(f"[render] Batch {bi}/{len(batches)} done: {n_frames} frames in {elapsed}s ({elapsed/n_frames:.2f}s/f) | sampled VRAM={peak_vram} MiB")

        if workers > 1 and len(batches) > 1:
            n_workers = min(workers, len(batches))
            print(f"[render] Launching {n_workers} parallel Blender OptiX workers across {len(batches)} batches...")
            with concurrent.futures.ThreadPoolExecutor(max_workers=n_workers) as pool:
                futs = [pool.submit(_run_batch, bi, batch) for bi, batch in enumerate(batches, start=1)]
                for fut in concurrent.futures.as_completed(futs):
                    fut.result()
        else:
            for bi, batch in enumerate(batches, start=1):
                _run_batch(bi, batch)


def run_encode(plan: dict, out_dir: Path, shot_id: str | None, variant: str, preview: bool, start_local: int | None = None, end_local: int | None = None) -> list[Path]:
    tc = detect_toolchain.collect_report(include_blender=False, track=plan.get("track", "hybrid"))
    ff = tc["ffmpeg"]["executable"]
    if not ff:
        raise RuntimeError("FFmpeg executable not found")
    outputs = []
    for shot in select_shots(plan, shot_id):
        is_3d = shot.get("is_3d", shot.get("kind") in plan_mod.HARDWARE_SHOT_KINDS)
        if is_3d:
            shot_dir = shot_variant_dir(out_dir, shot["id"], variant, preview)
            seq_dir, pat = shot_dir / "display", "display_%04d.png"
        else:
            seq_dir, pat = edit_mod.resolve_shot_plate(plan, out_dir, shot["id"])

        s0, s1 = shot_window(shot, start_local, end_local)
        dur = s1 - s0
        missing = [f for f in range(s0 + 1, s1 + 1) if not (seq_dir / (pat % f)).exists()]
        if missing:
            raise FileNotFoundError(f"Cannot encode {shot['id']} ({variant}): missing {len(missing)} frames (first: {pat % missing[0]})")

        mp4_dir = out_dir / "mp4"
        mp4_dir.mkdir(parents=True, exist_ok=True)
        stem, w, h = shot_output(plan, shot, variant, preview, s0, s1)
        target = mp4_dir / f"{stem}.mp4"
        tmp = mp4_dir / f".{stem}.tmp.mp4"
        vf_scale = f"scale={w}:{h}:flags=lanczos," if preview or not is_3d else ""
        cmd = [
            ff, "-v", "error", "-y",
            "-framerate", str(plan["fps"]),
            "-start_number", str(s0 + 1),
            "-i", str(seq_dir / pat),
            "-frames:v", str(dur),
            "-vf", f"{vf_scale}scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709",
            "-c:v", "libx264",
            "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709:range=tv",
            "-preset", "veryfast" if preview else "medium",
            "-crf", "20" if preview else "16",
            "-profile:v", "high", "-level:v", "4.2",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
            "-movflags", "+faststart",
            str(tmp),
        ]
        subprocess.run(cmd, check=True)
        tmp.replace(target)
        print(f"[encode] Published atomic MP4 -> {target} ({target.stat().st_size / (1024*1024):.2f} MB)")
        outputs.append(target)
    return outputs


def iter_mp4_atoms(path: Path) -> list[str]:
    names = []
    with path.open("rb") as f:
        f.seek(0, 2)
        end = f.tell()
        pos = 0
        while pos + 8 <= end:
            f.seek(pos)
            size, kind = struct.unpack(">I4s", f.read(8))
            hdr = 8
            if size == 1:
                size = struct.unpack(">Q", f.read(8))[0]
                hdr = 16
            elif size == 0:
                size = end - pos
            if size < hdr or pos + size > end:
                raise ValueError(f"Corrupt MP4 atom at {pos}")
            names.append(kind.decode("latin1"))
            pos += size
    return names


def run_verify(plan: dict, out_dir: Path, shot_id: str | None, variant: str, preview: bool,
               start_local: int | None = None, end_local: int | None = None) -> None:
    tc = detect_toolchain.collect_report(include_blender=False, track=plan.get("track", "hybrid"))
    ff = tc["ffmpeg"]["executable"]
    ffprobe = tc["ffprobe"]
    results = []
    failed = False

    for shot in select_shots(plan, shot_id):
        is_3d = shot.get("is_3d", shot.get("kind") in plan_mod.HARDWARE_SHOT_KINDS)
        first, stop = shot_window(shot, start_local, end_local)
        stem, exp_w, exp_h = shot_output(plan, shot, variant, preview, first, stop)
        mp4 = out_dir / "mp4" / f"{stem}.mp4"
        dur = stop - first
        frame_numbers = range(first + 1, stop + 1)

        checks = {}
        if is_3d:
            shot_dir = shot_variant_dir(out_dir, shot["id"], variant, preview)
            exr_ok = all((shot_dir / "beauty" / f"beauty_{i:04d}.exr").exists() for i in frame_numbers)
            cry_ok = all((shot_dir / "crypto" / f"crypto_{i:04d}.exr").exists() for i in frame_numbers)
            blend_ok = (shot_dir / f"{shot['id']}.blend").exists()
            checks["exr_beauty_sequence"] = "PASS" if exr_ok else "FAIL"
            checks["exr_crypto_32f_sequence"] = "PASS" if cry_ok else "FAIL"
            checks["editable_blend"] = "PASS" if blend_ok else "FAIL"
        else:
            seq_dir, pat = edit_mod.resolve_shot_plate(plan, out_dir, shot["id"])
            checks["source_sequence_complete"] = "PASS" if all((seq_dir / (pat % i)).exists() for i in frame_numbers) else "FAIL"
            checks["capture_manifest"] = "PASS" if (seq_dir / "capture_manifest.json").exists() else "FAIL"

        if mp4.exists():
            atoms = iter_mp4_atoms(mp4)
            checks["mp4_faststart"] = "PASS" if ("moov" in atoms and "mdat" in atoms and atoms.index("moov") < atoms.index("mdat")) else "FAIL"
            dec = subprocess.run([ff, "-v", "error", "-xerror", "-i", str(mp4), "-f", "null", "-"])
            checks["ffmpeg_strict_decode"] = "PASS" if dec.returncode == 0 else "FAIL"

            if ffprobe:
                raw = subprocess.check_output(
                    [ffprobe, "-v", "quiet", "-print_format", "json", "-show_streams", "-show_format", "-count_frames", str(mp4)],
                    text=True,
                )
                probe = json.loads(raw)
                v = next(s for s in probe["streams"] if s["codec_type"] == "video")
                nb_frames = int(v.get("nb_read_frames") or v.get("nb_frames") or 0)
                checks["ffprobe_stream"] = {
                    "status": "PASS" if (
                        v.get("width") == exp_w and v.get("height") == exp_h
                        and v.get("r_frame_rate") == "60/1" and v.get("avg_frame_rate") == "60/1"
                        and nb_frames == dur
                        and v.get("codec_name") == "h264" and v.get("pix_fmt") == "yuv420p"
                        and v.get("color_space") == "bt709" and v.get("color_primaries") == "bt709"
                        and v.get("color_transfer") == "bt709" and v.get("color_range") == "tv"
                    ) else "FAIL",
                    "width": v.get("width"),
                    "height": v.get("height"),
                    "r_frame_rate": v.get("r_frame_rate"),
                    "avg_frame_rate": v.get("avg_frame_rate"),
                    "nb_read_frames": nb_frames,
                    "duration_sec": float(probe["format"].get("duration", 0)),
                    "codec": v.get("codec_name"),
                    "pix_fmt": v.get("pix_fmt"),
                    "color_space": v.get("color_space"),
                    "color_primaries": v.get("color_primaries"),
                    "color_transfer": v.get("color_transfer"),
                    "color_range": v.get("color_range"),
                }
            else:
                checks["ffprobe_stream"] = {"status": "FAIL", "reason": "ffprobe binary not installed"}
        else:
            checks["mp4_exists"] = "FAIL"

        shot_pass = all(
            (v == "PASS" if isinstance(v, str) else v.get("status") == "PASS")
            for v in checks.values()
        )
        if not shot_pass:
            failed = True
        results.append({"shot_id": shot["id"], "kind": shot["kind"], "variant": variant, "mp4": str(mp4), "checks": checks, "status": "PASS" if shot_pass else "FAIL"})

    scope = "_preview" if preview else ""
    if start_local is not None or end_local is not None:
        scope += f"__f{start_local or 0}-{end_local if end_local is not None else 'end'}"
    rep_path = out_dir / f"verify_{shot_id or 'all'}_{variant}{scope}.json"
    rep_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(results, indent=2, ensure_ascii=False))
    if failed:
        sys.exit(1)


def select_overlays(plan: dict, overlay_id: str | None) -> list[dict]:
    overlays = plan.get("overlays", [])
    if not overlay_id:
        return overlays
    hits = [o for o in overlays if o["id"] == overlay_id]
    if not hits:
        raise KeyError(f"Overlay '{overlay_id}' not found in edit-plan.json (available: {[o['id'] for o in overlays]})")
    return hits


def run_matte(plan: dict, out_dir: Path, overlay_id: str | None) -> None:
    for ov in select_overlays(plan, overlay_id):
        if not ov.get("matte_rel_dir") or not ov.get("matte_cache_key"):
            continue
        matte_dir = out_dir / ov["matte_rel_dir"]
        manifest_p = matte_dir / "matte_manifest.json"
        dur = int(ov["duration_frames"])
        expected_key = ov["matte_cache_key"]
        if manifest_p.exists():
            old = json.loads(manifest_p.read_text(encoding="utf-8"))
            if old.get("cache_key") == expected_key and old.get("frame_count") == dur:
                if all((matte_dir / f"matte_{i:04d}.png").exists() for i in range(1, dur + 1)):
                    print(f"[matte] Cache HIT ({expected_key}): {ov['matte_rel_dir']} ({dur} frames) — skipped 32-bit EXR extraction")
                    continue
        if matte_dir.exists():
            shutil.rmtree(matte_dir)
        exr_dir = out_dir / "renders" / f"{ov['plate_shot_id']}__default" / "crypto"
        print(f"[matte] Extracting {dur} frames from 32-bit Cryptomatte EXR -> {matte_dir} ...")
        matte_mod.extract_batch(
            exr_dir=exr_dir,
            frame_start=1,
            frame_end=dur,
            objects=ov["matte_objects"],
            out_dir=matte_dir,
            cache_key=expected_key,
        )


def run_overlay(plan: dict, out_dir: Path, overlay_id: str | None, start_local: int | None = None, end_local: int | None = None) -> None:
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node.js not found in PATH")
    script = SCRIPT_DIR / "render_overlay.mjs"
    for ov in select_overlays(plan, overlay_id):
        if not ov.get("html_rel"):
            print(f"[overlay] Skipping HTML render for pre-rendered overlay '{ov['id']}' ({ov.get('overlay_rel_dir')})")
            continue
        ov_dir = out_dir / ov["overlay_rel_dir"]
        manifest_p = ov_dir / "overlay_manifest.json"
        dur = int(ov["duration_frames"])
        expected_key = ov["overlay_cache_key"]
        full_range = (start_local is None and end_local is None)
        if full_range and manifest_p.exists():
            old = json.loads(manifest_p.read_text(encoding="utf-8"))
            if old.get("cache_key") == expected_key and old.get("frame_count") == dur:
                if all((ov_dir / f"frame_{i:04d}.png").exists() for i in range(1, dur + 1)):
                    print(f"[overlay] Cache HIT ({expected_key}): {ov['overlay_rel_dir']} ({dur} frames)")
                    continue
            print(f"[overlay] Input/copy change detected for '{ov['id']}': invalidating overlay cache ({old.get('cache_key')} -> {expected_key})")
        if full_range and ov_dir.exists():
            shutil.rmtree(ov_dir)
        ov_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            node, str(script),
            "--plan", str(out_dir / "edit-plan.json"),
            "--overlay", ov["id"],
            "--out", str(ov_dir),
            "--cache-key", expected_key,
        ]
        if start_local is not None:
            cmd.extend(["--start", str(start_local)])
        if end_local is not None:
            cmd.extend(["--end", str(end_local)])
        print(f"[overlay] Rendering transparent RGBA overlay '{ov['id']}' ({ov['html_rel']})...")
        subprocess.run(cmd, check=True)


def run_composite(plan: dict, out_dir: Path, overlay_id: str | None) -> None:
    for ov in select_overlays(plan, overlay_id):
        comp_mod.composite_overlay(plan, out_dir, ov["id"])


def run_mix(plan: dict, out_dir: Path, bgm_override: Path | None = None) -> dict:
    return mix_mod.mix_edit_audio(plan, out_dir, bgm_override=bgm_override)


def run_assemble(plan: dict, out_dir: Path) -> dict:
    return edit_mod.assemble_edit(plan, out_dir)


def run_qa(project: Path, out_dir: Path, label: str = "delivery") -> dict:
    return qa_mod.run_qa(out_dir=out_dir, project_path=project, case_label=label)


def run_install(dest: Path, force: bool) -> None:
    src_root = SKILL_ROOT.resolve()
    dest_dir = dest.resolve()
    target = (dest_dir / "apple-product-film").resolve()
    if target == src_root or src_root in target.parents or target in src_root.parents:
        raise ValueError(
            f"Refusing to install over active source tree: target={target}, source={src_root}. "
            "Pass a --dest outside the current skill directory."
        )
    if target.exists() and not force:
        raise FileExistsError(f"Target already exists: {target} (pass --force to replace)")

    dest_dir.mkdir(parents=True, exist_ok=True)
    skip_dirs = {"__pycache__", ".git", "build", "out", "dist", "node_modules"}
    skip_files = {"leak_patterns.txt"}

    def ignore_fn(_src, names):
        out = []
        for n in names:
            if (
                n in skip_dirs
                or n in skip_files
                or n.endswith(".pyc")
                or n.startswith(".chrome_")
                or n.startswith(".cdp_60fps_")
                or n.startswith(".apf_install_stage_")
            ):
                out.append(n)
        return out

    tmp_dir = Path(tempfile.mkdtemp(prefix=".apf_install_stage_", dir=str(dest_dir)))
    stage_target = tmp_dir / "apple-product-film"
    backup_target = tmp_dir / "_old_backup"
    backup_moved = False
    swapped_new = False
    restored_old = False
    try:
        shutil.copytree(src_root, stage_target, ignore=ignore_fn)

        leak_regexes = _load_leak_regexes()
        leaks = []
        for p in stage_target.rglob("*"):
            if not p.is_file() or "examples" in p.parts:
                continue
            if p.name in ("film.py", "run_qa_suite.py"):
                continue
            if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".glb", ".wav", ".mp4", ".exr"):
                continue
            txt = p.read_text(encoding="utf-8", errors="ignore")
            for pat in leak_regexes:
                for m in pat.finditer(txt):
                    leaks.append(f"{p.relative_to(stage_target)}: {m.group(0)}")
        if leaks:
            raise RuntimeError("Portability leak check FAILED:\n  " + "\n  ".join(leaks))

        if target.exists():
            target.rename(backup_target)
            backup_moved = True
        try:
            stage_target.rename(target)
            swapped_new = True
        except Exception as swap_err:
            if backup_moved and backup_target.exists():
                if not target.exists():
                    try:
                        backup_target.rename(target)
                        restored_old = True
                    except Exception as restore_err:
                        raise RuntimeError(
                            f"Install swap failed ({swap_err}) and restoring previous installation failed ({restore_err}). "
                            f"Previous installation backup is preserved at: {backup_target.resolve()}"
                        ) from restore_err
                else:
                    raise RuntimeError(
                        f"Install swap failed ({swap_err}) and target path is now occupied ({target}). "
                        f"Previous installation backup is preserved at: {backup_target.resolve()}"
                    ) from swap_err
            raise
    finally:
        # Only preserve backup_target when an existing install was moved out and neither swapped nor restored.
        if not backup_moved or swapped_new or restored_old:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        elif stage_target.exists():
            shutil.rmtree(stage_target, ignore_errors=True)

    file_count = sum(1 for p in target.rglob("*") if p.is_file())
    print(f"[install] Installed clean apple-product-film v{VERSION} -> {target} ({file_count} files, portability PASS)")


def main() -> None:
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    ap = argparse.ArgumentParser(description=f"apple-product-film v{VERSION} Unified Public CLI")
    ap.add_argument("--version", action="version", version=f"apple-product-film v{VERSION}")
    ap.add_argument(
        "command",
        choices=[
            "check", "install",
            "plan", "capture", "render", "encode", "build", "verify",
            "matte", "overlay", "composite", "build-overlay",
            "mix", "assemble", "build-edit", "qa",
            "snap-audio", "portal-bridge",
            "export-workbench", "export-jianying",
        ],
    )
    ap.add_argument("--project", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--dest", type=Path, default=None, help="Target skills directory for `install`")
    ap.add_argument("--force", action="store_true", help="Overwrite existing target on `install`")
    ap.add_argument("--track", choices=["software", "hardware", "hybrid"], default="hybrid")
    ap.add_argument("--shot", type=str, default=None)
    ap.add_argument("--overlay", type=str, default=None)
    ap.add_argument("--bgm", type=Path, default=None)
    ap.add_argument("--wav", type=Path, default=None, help="Audio WAV path for `snap-audio`")
    ap.add_argument("--camera-plan", type=Path, default=None, help="Camera plan JSON path for `snap-audio`")
    ap.add_argument("--dir-a", type=Path, default=None, help="Sequence A directory for `portal-bridge`")
    ap.add_argument("--dir-b", type=Path, default=None, help="Sequence B directory for `portal-bridge`")
    ap.add_argument("--handoff-frames", type=int, default=12, help="Blend frames for `portal-bridge`")
    ap.add_argument("--direction", choices=["3d_to_software", "software_to_3d"], default="3d_to_software")
    ap.add_argument("--pat-a", type=str, default=None, help="Sequence A filename template for `portal-bridge` (e.g. display_%%04d.png)")
    ap.add_argument("--pat-b", type=str, default=None, help="Sequence B filename template for `portal-bridge` (e.g. frame_%%04d.png)")
    ap.add_argument("--width", type=int, default=None, help="Output width for `portal-bridge` (default: 1920)")
    ap.add_argument("--height", type=int, default=None, help="Output height for `portal-bridge` (default: 1080)")
    ap.add_argument("--expected-frames-a", type=int, default=None, help="Expected total frame count for dir-a tail check")
    ap.add_argument("--expected-frames-b", type=int, default=None, help="Expected total frame count for dir-b tail check")
    ap.add_argument("--label", type=str, default="delivery")
    ap.add_argument("--start", type=int, default=None)
    ap.add_argument("--end", type=int, default=None)
    ap.add_argument("--samples", type=int, default=None)
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--allow-cpu-preview", action="store_true")
    ap.add_argument("--variant", type=str, default="default", choices=["default", "fixed_light", "screen_off"])
    ap.add_argument("--batch-size", type=int, default=45)
    ap.add_argument("--workers", type=int, default=1, help="Parallel Blender worker processes for multi-batch GPU saturation (default: 1)")
    ap.add_argument("--export-out", type=Path, default=None, help="Output folder for export-workbench / export-jianying")
    ap.add_argument("--draft-name", type=str, default=None, help="Draft name for export-jianying")
    ap.add_argument("--install-draft", action="store_true", help="Install JianYing draft into local JianYingPro root")
    args = ap.parse_args()
    if args.command in ("render", "build"):
        if args.samples is not None and args.samples < 1:
            ap.error("samples must be an integer >= 1")
        if args.batch_size < 1:
            ap.error("--batch-size must be an integer >= 1")
        if args.workers < 1:
            ap.error("--workers must be an integer >= 1")

    if args.command == "check":
        rep = detect_toolchain.collect_report(include_blender=(args.track != "software"), track=args.track)
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return
    if args.command == "install":
        if not args.dest:
            ap.error("install requires --dest <target_skills_dir>")
        run_install(args.dest, args.force)
        return

    if args.command == "snap-audio":
        if not args.wav or not args.camera_plan or not args.out:
            ap.error("'snap-audio' requires --wav, --camera-plan, and --out")
        subprocess.run([
            sys.executable, str(SCRIPT_DIR / "transient_snap.py"),
            "--wav", str(args.wav), "--camera-plan", str(args.camera_plan), "--out", str(args.out),
        ], check=True)
        return
    if args.command == "portal-bridge":
        if not args.dir_a or not args.dir_b or not args.out:
            ap.error("'portal-bridge' requires --dir-a, --dir-b, and --out")
        pb_cmd = [
            sys.executable, str(SCRIPT_DIR / "portal_bridge.py"),
            "--dir-a", str(args.dir_a), "--dir-b", str(args.dir_b), "--out", str(args.out),
            "--direction", args.direction, "--handoff-frames", str(args.handoff_frames),
        ]
        if args.pat_a is not None:
            pb_cmd.extend(["--pat-a", args.pat_a])
        if args.pat_b is not None:
            pb_cmd.extend(["--pat-b", args.pat_b])
        if args.width is not None:
            pb_cmd.extend(["--width", str(args.width)])
        if args.height is not None:
            pb_cmd.extend(["--height", str(args.height)])
        if args.expected_frames_a is not None:
            pb_cmd.extend(["--expected-frames-a", str(args.expected_frames_a)])
        if args.expected_frames_b is not None:
            pb_cmd.extend(["--expected-frames-b", str(args.expected_frames_b)])
        subprocess.run(pb_cmd, check=True)
        return

    if not args.project or not args.out:
        ap.error(f"'{args.command}' requires --project and --out")
    out_dir = args.out.resolve()

    if args.command == "plan":
        plan_mod.compile_plan(args.project, out_dir)
    elif args.command == "capture":
        p = load_plan(args.project, out_dir)
        run_capture(p, out_dir, args.shot)
    elif args.command == "render":
        p = load_plan(args.project, out_dir)
        run_render(p, out_dir, args.shot, args.start, args.end, args.samples, args.preview, args.variant, args.batch_size, args.allow_cpu_preview, workers=args.workers)
    elif args.command == "encode":
        p = load_plan(args.project, out_dir, recompile=False)
        run_encode(p, out_dir, args.shot, args.variant, args.preview, args.start, args.end)
    elif args.command == "verify":
        p = load_plan(args.project, out_dir, recompile=False)
        run_verify(p, out_dir, args.shot, args.variant, args.preview, args.start, args.end)
    elif args.command == "matte":
        p = load_plan(args.project, out_dir)
        run_matte(p, out_dir, args.overlay)
    elif args.command == "overlay":
        p = load_plan(args.project, out_dir)
        run_overlay(p, out_dir, args.overlay, args.start, args.end)
    elif args.command == "composite":
        p = load_plan(args.project, out_dir)
        run_composite(p, out_dir, args.overlay)
    elif args.command == "build-overlay":
        p = load_plan(args.project, out_dir)
        run_matte(p, out_dir, args.overlay)
        run_overlay(p, out_dir, args.overlay)
        run_composite(p, out_dir, args.overlay)
    elif args.command == "mix":
        p = load_plan(args.project, out_dir)
        run_mix(p, out_dir, args.bgm)
    elif args.command == "assemble":
        p = load_plan(args.project, out_dir)
        run_assemble(p, out_dir)
    elif args.command == "build-edit":
        p = load_plan(args.project, out_dir)
        run_mix(p, out_dir, args.bgm)
        run_assemble(p, out_dir)
    elif args.command == "qa":
        rep = run_qa(args.project, out_dir, label=args.label)
        if rep["overall_status"] != "PASS":
            sys.exit(2 if rep["overall_status"] == "REVIEW" else 1)
    elif args.command == "build":
        p = load_plan(args.project, out_dir)
        run_capture(p, out_dir, args.shot)
        run_render(p, out_dir, args.shot, args.start, args.end, args.samples, args.preview, args.variant, args.batch_size, args.allow_cpu_preview, workers=args.workers)
        run_encode(p, out_dir, args.shot, args.variant, args.preview, args.start, args.end)
        run_verify(p, out_dir, args.shot, args.variant, args.preview, args.start, args.end)
    elif args.command == "export-workbench":
        p = load_plan(args.project, out_dir, recompile=False)
        node = shutil.which("node")
        if not node:
            raise RuntimeError("Node.js required for export-workbench")
        wb_out = (args.export_out or (out_dir / "workbench_project")).resolve()
        subprocess.run(
            [node, str(SCRIPT_DIR / "bridge_to_workbench.mjs"), "--plan", str(out_dir / "edit-plan.json"), "--build", str(out_dir), "--out", str(wb_out)],
            check=True,
        )
    elif args.command == "export-jianying":
        p = load_plan(args.project, out_dir, recompile=False)
        jy_out = (args.export_out or (out_dir / "jianying_draft")).resolve()
        dname = args.draft_name or p["edit"]["master_id"]
        cmd = [
            sys.executable, str(SCRIPT_DIR / "export_jianying_win.py"),
            "--plan", str(out_dir / "edit-plan.json"),
            "--build", str(out_dir),
            "--out", str(jy_out),
            "--name", dname,
        ]
        if args.install_draft:
            cmd.append("--install")
        subprocess.run(cmd, check=True)


if __name__ == "__main__":
    main()
