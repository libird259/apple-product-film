#!/usr/bin/env python3
"""v3.1 Unified Frame-Clock Compiler: film.json (+ optional product.json) -> read-only edit-plan.json.

Supports three first-class shot sources on ONE shared 60/1 fps / 48 kHz (800 samples/frame) timeline:
  1. `cycles_scene` (and backwards-compatible `hardware_macro`, `dual_device_studio`): 3D Cycles OptiX + AgX
  2. `web_capture`: real interactive web or desktop frontend captured at monotonic 60.000 fps (ZERO Blender)
  3. `native_capture`: native app screen recording (MP4/MOV/MKV) or external image sequence (ZERO Blender)

Old v3.0 `film.json` files (such as `examples/fan/film.json`) compile unchanged with 100% compatibility.
"""
from __future__ import annotations
from collections import deque
from pathlib import Path
import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess

SCRIPT_DIR = Path(__file__).resolve().parent
HARDWARE_SHOT_KINDS = ("cycles_scene", "hardware_macro", "dual_device_studio")
ALL_SHOT_KINDS = (*HARDWARE_SHOT_KINDS, "web_capture", "native_capture")

EXCLUDED_DIR_NAMES = {
    "build", "out", "dist", "__pycache__", ".git", "node_modules", ".cache", ".tmp", ".pytest_cache",
    ".next", ".nuxt", ".svelte-kit", ".vite", "_site", "_build", ".turbo", ".parcel-cache", ".output",
}
EXCLUDED_PREFIXES = (".chrome_", ".cdp_60fps_")
EXCLUDED_FILE_NAMES = {"edit-plan.json", "render_metrics.json"}
ALLOWED_MOTION_CADENCES = ("continuous_60hz", "periodic_1hz")
SUPPORTED_TRANSITION_KINDS = ("dissolve", "fade", "fade_black", "fade_white")
ALLOWED_NATIVE_CAPTURE_OVERRIDES = ("allow_vfr", "allow_fps_resample", "allow_av_drift")
NATIVE_CAPTURE_AUDIT_VERSION = "3.6.1"
NATIVE_CAPTURE_AUDIT_REVISION = 3
GENERATOR_VERSION = json.loads((SCRIPT_DIR.parent / "package.json").read_text(encoding="utf-8"))["version"]


def plate_ranges(edit: dict) -> dict[str, tuple[int, int]]:
    """Partition the flattened plate. Incoming clips own overlaps, the last owns the hold."""
    clips = edit["clips"]
    ranges = {}
    for i, clip in enumerate(clips):
        start = clip["edit_range"][0]
        end = clips[i + 1]["edit_range"][0] if i + 1 < len(clips) else edit["total_frames"]
        if start < end:
            ranges[clip["clip_id"]] = (start, end)
    return ranges


def _check_ids(items: list[dict], key: str, kind: str) -> None:
    seen = set()
    for item in items:
        value = item.get(key)
        if not isinstance(value, str) or not value.strip() or value in seen:
            raise ValueError(f"{kind} {key} must be a unique nonempty string (got {value!r})")
        seen.add(value)


def parse_cut_max_mad(chk: dict, default: float = 6.0) -> tuple[float | None, str | None]:
    """Validate `cut_continuity_checks[].max_mad` strictly as a finite non-negative JSON number."""
    if "max_mad" not in chk:
        return float(default), None
    raw = chk["max_mad"]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None, f"invalid max_mad={raw!r}; must be a finite non-negative number"
    val = float(raw)
    if not math.isfinite(val) or val < 0.0:
        return None, f"invalid max_mad={raw!r}; must be a finite non-negative number"
    return val, None


ASSET_EXT_RE = r"(?:css|js|mjs|cjs|json|svg|png|jpe?g|webp|gif|avif|woff2?|ttf|otf|eot|wav|mp3|ogg|flac|m4a|mp4|webm)"
HTML_ATTR_RE = re.compile(r"""(?:href|xlink:href|src|poster|data)\s*=\s*["']([^"'\n]+)["']""", re.IGNORECASE)
CSS_URL_RE = re.compile(r"""url\(\s*["']?([^"')\s\n]+)["']?\s*\)""", re.IGNORECASE)
CSS_IMPORT_RE = re.compile(r"""@import\s+(?:url\(\s*)?["']([^"'\n]+)["']\s*\)?""", re.IGNORECASE)
JS_IMPORT_RE = re.compile(r"""(?:import\s+[^;]*?from\s*|import\s*\(\s*)["']([^"'\n]+)["']""")
ASSET_STR_RE = re.compile(rf"""["']([^"'\n]+?\.{ASSET_EXT_RE}(?:[?#][^"'\n]*)?)["']""", re.IGNORECASE)
PATH_JOIN_RE = re.compile(r"""path\.(?:join|resolve)\(\s*[^,)]+((?:\s*,\s*["'][^"'\n]+["'])+)\s*\)""")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_obj(obj: object) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def sequence_digest(folder: Path, pattern: str, first: int, count: int) -> tuple[str, int]:
    if "%" in pattern:
        paths = (folder / (pattern % i) for i in range(first, first + count))
    else:
        paths = sorted(p for p in folder.iterdir() if p.is_file())
    files = [{"name": p.name, "sha256": sha256_file(p)} for p in paths]
    return sha256_obj(files), len(files)


def rel_posix(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def _is_ignored_dep_path(
    path: Path,
    project_root: Path,
    out_dir: Path | None,
    extra_excluded_dirs: set[str] | None = None,
) -> bool:
    rp = path.resolve()
    if out_dir is not None:
        ro = out_dir.resolve()
        if rp == ro or rp.is_relative_to(ro):
            return True
    try:
        rel_parts = rp.relative_to(project_root.resolve()).parts
    except ValueError:
        rel_parts = rp.parts
    excluded_dirs = EXCLUDED_DIR_NAMES if not extra_excluded_dirs else (EXCLUDED_DIR_NAMES | extra_excluded_dirs)
    for part in rel_parts[:-1]:
        if part in excluded_dirs or part.startswith(EXCLUDED_PREFIXES):
            return True
    name = rp.name
    if name in EXCLUDED_FILE_NAMES:
        return True
    if name.startswith(("qa_report_", "verify_")) and name.endswith((".json", ".md")):
        return True
    if name.endswith((".tmp", ".pyc")) or ".tmp." in name:
        return True
    return False


def _resolve_local_ref(
    ref: str,
    base_dir: Path,
    static_root: Path | None,
    project_root: Path,
    out_dir: Path | None,
    extra_excluded_dirs: set[str] | None = None,
) -> Path | None:
    s = ref.strip()
    if not s or s.startswith(("#", "//", "http://", "https://", "data:", "blob:", "mailto:", "javascript:", "__")):
        return None
    s = s.split("#", 1)[0].split("?", 1)[0].strip()
    if not s:
        return None
    if os.path.isabs(s) and not s.startswith("/"):
        return None

    roots: list[Path] = []
    rel_s = s.lstrip("/")
    if s.startswith("/"):
        if static_root is not None:
            roots.append(static_root / rel_s)
        roots.append(project_root / rel_s)
        roots.append(base_dir / rel_s)
    else:
        roots.append(base_dir / s)
        if static_root is not None:
            roots.append(static_root / s)
        roots.append(project_root / s)

    p_root = project_root.resolve()
    s_root = static_root.resolve() if static_root is not None else None
    for cand in roots:
        try:
            rc = cand.resolve()
        except OSError:
            continue
        if not (rc.is_relative_to(p_root) or (s_root is not None and rc.is_relative_to(s_root))):
            continue
        if rc.exists() and rc.is_file() and not _is_ignored_dep_path(rc, project_root, out_dir, extra_excluded_dirs):
            return rc
    return None


def _extract_refs_from_file(fp: Path) -> list[str]:
    ext = fp.suffix.lower()
    if ext not in (".html", ".htm", ".css", ".js", ".mjs", ".cjs", ".svg"):
        return []
    text = fp.read_text(encoding="utf-8", errors="ignore")
    refs: list[str] = []
    if ext in (".html", ".htm", ".svg"):
        refs.extend(HTML_ATTR_RE.findall(text))
        refs.extend(CSS_IMPORT_RE.findall(text))
        refs.extend(CSS_URL_RE.findall(text))
        refs.extend(JS_IMPORT_RE.findall(text))
        refs.extend(ASSET_STR_RE.findall(text))
    elif ext == ".css":
        refs.extend(CSS_IMPORT_RE.findall(text))
        refs.extend(CSS_URL_RE.findall(text))
    elif ext in (".js", ".mjs", ".cjs"):
        refs.extend(JS_IMPORT_RE.findall(text))
        refs.extend(ASSET_STR_RE.findall(text))
        for m in PATH_JOIN_RE.finditer(text):
            segs = re.findall(r"""["']([^"'\n]+)["']""", m.group(1))
            if segs:
                refs.append("/".join(segs))
    return refs


def _expand_explicit_deps(
    patterns: list[str] | None,
    project_root: Path,
    out_dir: Path | None,
    extra_excluded_dirs: set[str] | None = None,
) -> list[Path]:
    found: list[Path] = []
    for raw in patterns or []:
        pat = str(raw).strip()
        if not pat:
            continue
        if any(ch in pat for ch in ("*", "?", "[")):
            cands = sorted(project_root.glob(pat))
        else:
            cands = [(project_root / pat)]
        for c in cands:
            try:
                rc = c.resolve()
            except OSError:
                continue
            if rc.is_file() and not _is_ignored_dep_path(rc, project_root, out_dir, extra_excluded_dirs):
                found.append(rc)
            elif rc.is_dir() and not _is_ignored_dep_path(rc, project_root, out_dir, extra_excluded_dirs):
                for sub in sorted(rc.rglob("*")):
                    if sub.is_file() and not _is_ignored_dep_path(sub, project_root, out_dir, extra_excluded_dirs):
                        found.append(sub.resolve())
    return found


def _collect_dependency_digests(
    entry_files: list[Path],
    static_root: Path | None,
    project_root: Path,
    out_dir: Path | None,
    explicit_patterns: list[str] | None = None,
    exclude_files: set[Path] | None = None,
    extra_excluded_dirs: set[str] | None = None,
) -> tuple[list[dict], str]:
    """Deterministically resolve and digest frontend + capture-script + explicit dependencies."""
    excl = {p.resolve() for p in (exclude_files or set())}
    visited: set[Path] = set()
    queue: deque[Path] = deque(p.resolve() for p in entry_files if p.exists() and p.is_file())
    explicit_resolved = _expand_explicit_deps(explicit_patterns, project_root, out_dir, extra_excluded_dirs)
    for ep in explicit_resolved:
        queue.append(ep)

    collected: dict[str, str] = {}
    while queue:
        cur = queue.popleft().resolve()
        if cur in visited or _is_ignored_dep_path(cur, project_root, out_dir, extra_excluded_dirs):
            continue
        visited.add(cur)
        if cur not in excl:
            collected[rel_posix(cur, project_root)] = sha256_file(cur)
        for ref in _extract_refs_from_file(cur):
            dep = _resolve_local_ref(ref, cur.parent, static_root, project_root, out_dir, extra_excluded_dirs)
            if dep is not None and dep not in visited:
                queue.append(dep)

    deps = [{"path": k, "sha256": collected[k]} for k in sorted(collected)]
    return deps, sha256_obj(deps)


def _audit_camera_plan_file(cp_path: Path, fps: int, dur: int) -> dict | None:
    node = shutil.which("node")
    cam_script = SCRIPT_DIR / "software_camera.mjs"
    if not node or not cam_script.exists():
        reason = "node runtime not found on PATH" if not node else f"missing {cam_script.name}"
        print(f"[plan][WARN] Skipping camera_plan audit for {cp_path.name}: {reason}.")
        return None
    proc = subprocess.run(
        [node, str(cam_script), "--plan", str(cp_path), "--fps", str(fps), "--frames", str(dur), "--audit"],
        capture_output=True, text=True, encoding="utf-8",
    )
    if proc.returncode not in (0, 2) and not proc.stdout.strip():
        raise RuntimeError(f"software_camera.mjs --audit failed on {cp_path}: {proc.stderr.strip()}")
    if proc.stdout.strip():
        return json.loads(proc.stdout)
    return None


ALLOWED_AUDIO_CUE_KINDS = (
    "mechanical_switch_click",
    "mechanical_switch_release",
    "capacitive_glass_tap",
    "wireless_sync_confirm",
    "ui_reel_tick",
)
ALLOWED_EDGE_MODES = (
    "luma_above",
    "luma_below",
    "target_rgb",
    "diff_from_border",
    "matte_dir",
)
DISALLOWED_EVIDENCE_BASENAMES = frozenset({
    "film.json",
    "edit-plan.json",
    "copy.json",
    "product_specs.json",
    "creative_brief.json",
})


def _is_finite_num(val) -> bool:
    return type(val) in (int, float) and math.isfinite(val)


def _reject_explicit_none(chk: dict, key: str, prefix: str, errs: list[str]) -> bool:
    if key in chk and chk[key] is None:
        errs.append(f"{prefix} {key} cannot be null (omit the field to use default)")
        return True
    return False


def _validate_roi_box(roi, res_w: int, res_h: int, owner: str) -> str | None:
    if not isinstance(roi, (list, tuple)) or len(roi) != 4 or any(not _is_finite_num(v) for v in roi):
        return f"{owner} invalid roi={roi!r}; expected [x, y, w, h] numbers"
    rx, ry, rw, rh = [int(v) for v in roi]
    x0, y0 = max(0, rx), max(0, ry)
    x1, y1 = min(res_w, rx + rw), min(res_h, ry + rh)
    if rw <= 0 or rh <= 0 or x1 <= x0 or y1 <= y0:
        return f"{owner} roi={roi!r} is out of bounds or empty for frame size {res_w}x{res_h}."
    return None


def _validate_frame_idx_value(
    raw_val, total_ef: int | None, owner: str, field_name: str, *, allow_end: bool = False
) -> tuple[int | None, str | None]:
    if raw_val is None:
        return None, None
    if isinstance(raw_val, bool) or not isinstance(raw_val, int):
        return None, f"{owner} {field_name}={raw_val!r} must be an integer frame index"
    upper = total_ef if allow_end else (total_ef - 1 if total_ef is not None else None)
    if total_ef is not None and (raw_val < 0 or raw_val > upper):
        return None, f"{owner} {field_name}={raw_val} out of range [0, {upper}]"
    return int(raw_val), None


def is_disallowed_evidence_path(
    path: Path | str,
    *,
    disallowed_paths: set[Path] | None = None,
) -> str | None:
    """Reject project config/plan files masquerading as observed runtime evidence."""
    try:
        rp = Path(path).resolve()
    except OSError:
        rp = Path(path)
    name_low = rp.name.lower()
    if name_low in DISALLOWED_EVIDENCE_BASENAMES or (name_low.startswith("product_") and name_low.endswith(".json")):
        return f"'{rp.name}' is a project configuration/plan file and cannot serve as observed evidence"
    if disallowed_paths:
        for dp in disallowed_paths:
            try:
                if rp == dp.resolve():
                    return f"'{rp.name}' matches project configuration/plan path and cannot serve as observed evidence"
            except OSError:
                continue
    return None


def _evidence_selector_key(chk: dict, side: str) -> tuple[object, object]:
    rid = chk.get(f"{side}_record_id")
    ridx = chk.get(f"{side}_record_index")
    return (None if rid is None else str(rid), None if ridx is None else int(ridx) if not isinstance(ridx, bool) and isinstance(ridx, int) else ridx)


def validate_state_continuity_check(
    chk,
    res_w: int,
    res_h: int,
    total_ef: int | None = None,
    *,
    project_root: Path | None = None,
    disallowed_paths: set[Path] | None = None,
    owner: str | None = None,
) -> list[str]:
    if not isinstance(chk, dict):
        return [f"{owner or 'state_continuity_checks'}: expected a dict"]
    lbl = str(chk.get("label") or owner or "state_check")
    prefix = f"qa_declarations.state_continuity_checks '{lbl}'"
    errs: list[str] = []

    ttype = str(chk.get("transition_type", "continuous"))
    if ttype not in ("continuous", "causal_response", "reset", "match"):
        errs.append(f"{prefix} unsupported transition_type={ttype!r}")

    resolved_sides: dict[str, Path] = {}
    for side in ("from", "to"):
        pkey = f"{side}_evidence_path"
        rkey = f"resolved_{side}_evidence_path"
        raw_p = chk.get(rkey) or chk.get(pkey)
        if not isinstance(raw_p, str) or not raw_p.strip():
            errs.append(f"{prefix} missing required non-empty {pkey}")
            continue
        p_obj = Path(raw_p.strip())
        if not p_obj.is_absolute() and project_root is not None:
            p_obj = (project_root / p_obj).resolve()
        else:
            try:
                p_obj = p_obj.resolve()
            except OSError:
                pass
        resolved_sides[side] = p_obj
        dis = is_disallowed_evidence_path(p_obj, disallowed_paths=disallowed_paths)
        if dis:
            errs.append(f"{prefix} {pkey}: {dis}")

        fld_key = f"{side}_evidence_field"
        if not _reject_explicit_none(chk, fld_key, prefix, errs) and fld_key in chk:
            fld = chk[fld_key]
            if not isinstance(fld, str) or not fld.strip():
                errs.append(f"{prefix} {fld_key} must be a non-empty string")
            else:
                fs = fld.strip()
                if "." in fs and not (fs == "observed_state" or fs.startswith("observed_state.")):
                    errs.append(
                        f"{prefix} {fld_key}={fs!r} cannot target fields outside observed_state"
                    )

        rid_key = f"{side}_record_id"
        ridx_key = f"{side}_record_index"
        has_rid = (rid_key in chk) and not _reject_explicit_none(chk, rid_key, prefix, errs)
        has_ridx = (ridx_key in chk) and not _reject_explicit_none(chk, ridx_key, prefix, errs)
        if rid_key in chk and ridx_key in chk:
            errs.append(f"{prefix}: specify at most one of {rid_key} or {ridx_key}, not both")
        if has_rid:
            rid = chk[rid_key]
            if isinstance(rid, bool) or not isinstance(rid, (str, int)) or (isinstance(rid, str) and not rid.strip()):
                errs.append(f"{prefix} {rid_key}={rid!r} must be a non-empty string or integer")
        if has_ridx:
            ridx = chk[ridx_key]
            if isinstance(ridx, bool) or not isinstance(ridx, int) or ridx < 0:
                errs.append(f"{prefix} {ridx_key}={ridx!r} must be a non-negative integer")

        occ_key = f"{side}_occurrence"
        if not _reject_explicit_none(chk, occ_key, prefix, errs) and occ_key in chk:
            occ = chk[occ_key]
            if isinstance(occ, bool) or not isinstance(occ, int) or occ < 0:
                errs.append(f"{prefix} {occ_key}={occ!r} must be a non-negative integer")

    if "from" in resolved_sides and "to" in resolved_sides:
        if resolved_sides["from"] == resolved_sides["to"] and _evidence_selector_key(chk, "from") == _evidence_selector_key(chk, "to"):
            errs.append(
                f"{prefix}: from and to reference the same evidence record; provide two distinct evidence files or distinct record_index/record_id selectors"
            )

    for fk in ("from_frame", "to_frame"):
        if not _reject_explicit_none(chk, fk, prefix, errs) and fk in chk:
            _, ferr = _validate_frame_idx_value(chk[fk], total_ef, prefix, fk)
            if ferr:
                errs.append(ferr)
    if not _reject_explicit_none(chk, "roi", prefix, errs) and "roi" in chk:
        rerr = _validate_roi_box(chk["roi"], res_w, res_h, prefix)
        if rerr:
            errs.append(rerr)

    if not _reject_explicit_none(chk, "min_latency_sec", prefix, errs) and "min_latency_sec" in chk:
        ml = chk["min_latency_sec"]
        if not _is_finite_num(ml) or float(ml) < 0.0:
            errs.append(f"{prefix} min_latency_sec={ml!r} must be a finite non-negative number >= 0")

    if not _reject_explicit_none(chk, "visual_content_check", prefix, errs) and "visual_content_check" in chk:
        vc = chk["visual_content_check"]
        if not isinstance(vc, dict):
            errs.append(f"{prefix} visual_content_check must be a dict")
        else:
            vp = f"{prefix} visual_content_check"
            if vc.get("frame") is None:
                errs.append(f"{vp} missing integer frame")
            else:
                _, vferr = _validate_frame_idx_value(vc.get("frame"), total_ef, vp, "frame")
                if vferr:
                    errs.append(vferr)
            if vc.get("roi") is None:
                errs.append(f"{vp} missing roi")
            else:
                vrerr = _validate_roi_box(vc.get("roi"), res_w, res_h, vp)
                if vrerr:
                    errs.append(vrerr)
            exp_t = vc.get("resolved_expected_template_path") or vc.get("expected_template_path")
            if not isinstance(exp_t, str) or not exp_t.strip():
                errs.append(f"{vp} missing non-empty expected_template_path")
            if not _reject_explicit_none(vc, "wrong_template_paths", vp, errs) and "wrong_template_paths" in vc:
                wtps = vc["wrong_template_paths"]
                if not isinstance(wtps, list) or any(not isinstance(w, str) or not w.strip() for w in wtps):
                    errs.append(f"{vp} wrong_template_paths must be a list of non-empty paths")
            for nf in ("min_expected_corr", "min_margin", "min_luma_std"):
                if not _reject_explicit_none(vc, nf, vp, errs) and nf in vc and not _is_finite_num(vc[nf]):
                    errs.append(f"{vp} {nf}={vc[nf]!r} must be a finite number")
    return errs


def validate_audio_cue_match_check(chk, *, owner: str | None = None) -> list[str]:
    if not isinstance(chk, dict):
        return [f"{owner or 'audio_cue_match_checks'}: expected a dict"]
    lbl = str(chk.get("label") or owner or "audio_cue")
    prefix = f"qa_declarations.audio_cue_match_checks '{lbl}'"
    errs: list[str] = []

    t0 = 0.0
    if not _reject_explicit_none(chk, "search_start_sec", prefix, errs) and "search_start_sec" in chk:
        t0 = chk["search_start_sec"]
        if not _is_finite_num(t0) or float(t0) < 0:
            errs.append(f"{prefix} invalid search_start_sec={t0!r} (expected finite >= 0)")
    if not _reject_explicit_none(chk, "search_end_sec", prefix, errs) and "search_end_sec" in chk:
        t1 = chk["search_end_sec"]
        if not _is_finite_num(t1) or (_is_finite_num(t0) and float(t1) <= float(t0)):
            errs.append(f"{prefix} search_end_sec={t1!r} must be a finite number > search_start_sec={t0!r}")

    has_wav_key = not _reject_explicit_none(chk, "reference_wav_path", prefix, errs) and ("reference_wav_path" in chk or "resolved_reference_wav_path" in chk)
    has_ck_key = not _reject_explicit_none(chk, "cue_kind", prefix, errs) and ("cue_kind" in chk)
    wav_p = chk.get("resolved_reference_wav_path") or chk.get("reference_wav_path")
    ck = chk.get("cue_kind")
    if has_wav_key and (not isinstance(wav_p, str) or not wav_p.strip()):
        errs.append(f"{prefix} reference_wav_path must be a non-empty string")
    if has_ck_key and ck not in ALLOWED_AUDIO_CUE_KINDS:
        errs.append(f"{prefix} unsupported cue_kind={ck!r} (allowed: {', '.join(ALLOWED_AUDIO_CUE_KINDS)})")
    if not (isinstance(wav_p, str) and wav_p.strip()) and ck not in ALLOWED_AUDIO_CUE_KINDS:
        errs.append(f"{prefix} requires either non-empty reference_wav_path or valid cue_kind")

    if not _reject_explicit_none(chk, "seed", prefix, errs) and "seed" in chk:
        if isinstance(chk["seed"], bool) or not isinstance(chk["seed"], int):
            errs.append(f"{prefix} seed={chk['seed']!r} must be an integer")
    if not _reject_explicit_none(chk, "expected_sec", prefix, errs) and "expected_sec" in chk:
        if not _is_finite_num(chk["expected_sec"]) or float(chk["expected_sec"]) < 0:
            errs.append(f"{prefix} invalid expected_sec={chk['expected_sec']!r}")
    for pos_key in ("tol_sec", "min_peak_separation_sec"):
        if not _reject_explicit_none(chk, pos_key, prefix, errs) and pos_key in chk:
            if not _is_finite_num(chk[pos_key]) or float(chk[pos_key]) <= 0:
                errs.append(f"{prefix} {pos_key}={chk[pos_key]!r} must be finite > 0")
    if not _reject_explicit_none(chk, "min_ncc", prefix, errs) and "min_ncc" in chk:
        if not _is_finite_num(chk["min_ncc"]) or not (0.0 < float(chk["min_ncc"]) <= 1.0):
            errs.append(f"{prefix} min_ncc={chk['min_ncc']!r} must be in (0, 1]")
    if not _reject_explicit_none(chk, "min_snr_db", prefix, errs) and "min_snr_db" in chk:
        if not _is_finite_num(chk["min_snr_db"]) or float(chk["min_snr_db"]) < 0:
            errs.append(f"{prefix} min_snr_db={chk['min_snr_db']!r} must be finite >= 0")
    if not _reject_explicit_none(chk, "min_uniqueness_ratio", prefix, errs) and "min_uniqueness_ratio" in chk:
        if not _is_finite_num(chk["min_uniqueness_ratio"]) or float(chk["min_uniqueness_ratio"]) < 1.0:
            errs.append(f"{prefix} min_uniqueness_ratio={chk['min_uniqueness_ratio']!r} must be finite >= 1.0")
    if not _reject_explicit_none(chk, "min_signal_rms", prefix, errs) and "min_signal_rms" in chk:
        if not _is_finite_num(chk["min_signal_rms"]) or float(chk["min_signal_rms"]) < 0:
            errs.append(f"{prefix} min_signal_rms={chk['min_signal_rms']!r} must be finite >= 0")
    return errs


def validate_frame_edge_clearance_check(
    chk,
    res_w: int,
    res_h: int,
    total_ef: int | None = None,
    *,
    owner: str | None = None,
) -> list[str]:
    if not isinstance(chk, dict):
        return [f"{owner or 'frame_edge_clearance_checks'}: expected a dict"]
    lbl = str(chk.get("label") or owner or "edge_check")
    prefix = f"qa_declarations.frame_edge_clearance_checks '{lbl}'"
    errs: list[str] = []

    if _reject_explicit_none(chk, "mode", prefix, errs):
        mode = None
    else:
        mode = str(chk.get("mode", "luma_above"))
        if mode not in ALLOWED_EDGE_MODES:
            errs.append(f"{prefix} unsupported mode={mode!r} (allowed: {', '.join(ALLOWED_EDGE_MODES)})")
    if mode == "target_rgb":
        trgb = chk.get("target_rgb")
        if not isinstance(trgb, (list, tuple)) or len(trgb) != 3 or any(not _is_finite_num(c) or not (0.0 <= float(c) <= 255.0) for c in trgb):
            errs.append(f"{prefix} mode='target_rgb' requires target_rgb=[R, G, B] in [0, 255] (got {trgb!r})")
        if not _reject_explicit_none(chk, "rgb_tol", prefix, errs) and "rgb_tol" in chk:
            if not _is_finite_num(chk["rgb_tol"]) or float(chk["rgb_tol"]) < 0:
                errs.append(f"{prefix} invalid rgb_tol={chk['rgb_tol']!r}")
    elif mode == "matte_dir":
        mdir = chk.get("resolved_matte_dir") or chk.get("matte_dir")
        if not isinstance(mdir, str) or not mdir.strip():
            errs.append(f"{prefix} mode='matte_dir' requires non-empty matte_dir")
        if not _reject_explicit_none(chk, "matte_pattern", prefix, errs) and "matte_pattern" in chk:
            if not isinstance(chk["matte_pattern"], str) or not chk["matte_pattern"].strip():
                errs.append(f"{prefix} matte_pattern must be a non-empty string")
        if not _reject_explicit_none(chk, "matte_scale_mode", prefix, errs) and "matte_scale_mode" in chk:
            sm = chk["matte_scale_mode"]
            if sm not in ("exact", "stretch"):
                errs.append(f"{prefix} invalid matte_scale_mode={sm!r} (expected 'exact' or 'stretch')")
        if not _reject_explicit_none(chk, "alpha_threshold", prefix, errs) and "alpha_threshold" in chk:
            if not _is_finite_num(chk["alpha_threshold"]) or not (0 <= float(chk["alpha_threshold"]) <= 255):
                errs.append(f"{prefix} invalid alpha_threshold={chk['alpha_threshold']!r}")
    elif mode in ("luma_above", "luma_below"):
        if not _reject_explicit_none(chk, "threshold", prefix, errs) and "threshold" in chk:
            if not _is_finite_num(chk["threshold"]) or not (0 <= float(chk["threshold"]) <= 255):
                errs.append(f"{prefix} invalid threshold={chk['threshold']!r} (expected [0, 255])")
    elif mode == "diff_from_border":
        if not _reject_explicit_none(chk, "color_tol", prefix, errs) and "color_tol" in chk:
            if not _is_finite_num(chk["color_tol"]) or float(chk["color_tol"]) < 0:
                errs.append(f"{prefix} invalid color_tol={chk['color_tol']!r}")

    sf, sf_err = _validate_frame_idx_value(chk.get("start_frame"), total_ef, prefix, "start_frame")
    ef, ef_err = _validate_frame_idx_value(chk.get("end_frame"), total_ef, prefix, "end_frame", allow_end=True)
    if sf_err:
        errs.append(sf_err)
    if ef_err:
        errs.append(ef_err)
    if not sf_err and not ef_err and (sf is None or ef is None or ef <= sf):
        errs.append(f"{prefix} requires integer 0 <= start_frame < end_frame (got {sf}, {ef})")

    if not _reject_explicit_none(chk, "min_area_px", prefix, errs) and "min_area_px" in chk:
        ma = chk["min_area_px"]
        if isinstance(ma, bool) or not isinstance(ma, int) or ma <= 0:
            errs.append(f"{prefix} min_area_px={ma!r} must be a positive integer")
    for ek in ("min_top_px", "min_bottom_px", "min_left_px", "min_right_px"):
        if not _reject_explicit_none(chk, ek, prefix, errs) and ek in chk:
            if not _is_finite_num(chk[ek]) or float(chk[ek]) < 0:
                errs.append(f"{prefix} {ek}={chk[ek]!r} must be finite >= 0")

    if not _reject_explicit_none(chk, "search_roi", prefix, errs) and "search_roi" in chk:
        rerr = _validate_roi_box(chk["search_roi"], res_w, res_h, prefix)
        if rerr:
            errs.append(rerr)
    if not _reject_explicit_none(chk, "exclude_boxes", prefix, errs) and "exclude_boxes" in chk:
        eb = chk["exclude_boxes"]
        if not isinstance(eb, list):
            errs.append(f"{prefix} exclude_boxes must be a list of [x, y, w, h]")
        else:
            for idx_b, box in enumerate(eb):
                berr = _validate_roi_box(box, res_w, res_h, f"{prefix} exclude_boxes[{idx_b}]")
                if berr:
                    errs.append(berr)
    return errs


def compile_plan(film_path: Path, out_dir: Path) -> dict:
    film_path = film_path.resolve()
    project_root = film_path.parent
    film = json.loads(film_path.read_text(encoding="utf-8"))

    # schema_version '3.0': legacy hardware/hybrid contract; '3.1': adds native_capture, web_capture, qa_declarations, creative_brief_path, and exclude_dirs
    schema_ver = str(film.get("schema_version", "")).strip()
    if schema_ver not in ("3.0", "3.1"):
        raise ValueError(f"Unsupported film schema_version: {schema_ver!r} (expected '3.0' or '3.1')")
    if film["fps"] != 60 or film["audio_sample_rate"] != 48000:
        raise ValueError(f"v3.1 contract requires 60 fps and 48000 Hz audio "
                         f"(got {film['fps']!r} fps, {film['audio_sample_rate']!r} Hz)")
    fps, sr = 60, 48000
    samples_per_frame = sr // fps  # exact 800
    _check_ids(film["shots"], "id", "shot")
    _check_ids(film.get("overlays", []), "id", "overlay")
    _check_ids((film.get("edit") or {}).get("clips", []), "clip_id", "edit clip")

    film_excl_dirs = {str(x).strip("/\\") for x in (film.get("exclude_dirs") or []) if str(x).strip()}
    # Load and digest optional 3D product definitions (NOT required for pure-software tracks!)
    products_compiled = {}
    for pid, rel_p in (film.get("products") or {}).items():
        p_file = (project_root / rel_p).resolve()
        if not p_file.exists():
            raise FileNotFoundError(f"Product spec '{pid}' not found: {p_file}")
        p_data = json.loads(p_file.read_text(encoding="utf-8"))
        if str(p_data.get("schema_version", "")).strip() not in ("3.0", "3.1"):
            raise ValueError(f"Product '{pid}' schema_version must be '3.0' or '3.1'")
        model_file = (p_file.parent / p_data["model_path"]).resolve()
        if not model_file.exists():
            raise FileNotFoundError(f"Product '{pid}' model_path missing: {model_file}")
        products_compiled[pid] = {
            "product_id": pid,
            "spec_rel": rel_posix(p_file, project_root),
            "spec_sha256": sha256_file(p_file),
            "model_rel": rel_posix(model_file, project_root),
            "model_sha256": sha256_file(model_file),
            "spec": p_data,
        }

    # Digest all declared UI HTML sources (supports static_root, external CSS/JS/font/img deps & explicit declarations)
    ui_compiled = {}
    for uid, uspec in (film.get("ui_sources") or {}).items():
        html_file = (project_root / uspec["html_path"]).resolve()
        if not html_file.exists():
            raise FileNotFoundError(f"UI source '{uid}' HTML missing: {html_file}")
        static_rel = None
        s_dir = None
        if uspec.get("static_root"):
            s_dir = (project_root / uspec["static_root"]).resolve()
            if not s_dir.exists():
                raise FileNotFoundError(f"UI source '{uid}' static_root missing: {s_dir}")
            static_rel = rel_posix(s_dir, project_root)
        ui_excl = film_excl_dirs | {str(x).strip("/\\") for x in (uspec.get("exclude_dirs") or []) if str(x).strip()}
        ui_deps, ui_deps_sha = _collect_dependency_digests(
            [html_file],
            static_root=s_dir,
            project_root=project_root,
            out_dir=out_dir,
            explicit_patterns=uspec.get("dependencies") or uspec.get("watch_files"),
            exclude_files={html_file},
            extra_excluded_dirs=ui_excl,
        )
        ui_compiled[uid] = {
            **uspec,
            "clock_mode": uspec.get("clock_mode", "frame_callback"),
            "html_rel": rel_posix(html_file, project_root),
            "static_root_rel": static_rel,
            "html_sha256": sha256_file(html_file),
            "dependencies": ui_deps,
            "dependencies_sha256": ui_deps_sha,
        }

    # Compile shots onto unified half-open global timeline [in, out)
    cursor = 0
    compiled_shots = []
    requires_blender = False

    for shot in film["shots"]:
        sid = shot["id"]
        skind = shot["kind"]
        if skind not in ALL_SHOT_KINDS:
            raise ValueError(f"Shot '{sid}' has unsupported kind {skind!r} (expected one of {ALL_SHOT_KINDS})")
        dur = shot["duration_frames"]
        if type(dur) is not int or dur < 1:
            raise ValueError(f"Shot '{sid}' duration_frames must be a positive integer")
        is_3d = skind in HARDWARE_SHOT_KINDS
        if is_3d:
            requires_blender = True

        if is_3d:
            pad_pre = int(shot.get("motion_pad_before", 2))
            pad_post = int(shot.get("motion_pad_after", 2))
            inst_map = {}
            for inst in shot.get("instances", []):
                iid = inst["instance_id"]
                pid = inst["product_id"]
                if pid not in products_compiled:
                    raise KeyError(f"Shot '{sid}' instance '{iid}' references unknown product '{pid}'")
                inst_map[iid] = pid
            if not inst_map:
                raise ValueError(f"3D shot '{sid}' ({skind}) must declare at least one instance in 'instances'")

            compiled_events = []
            for ev in shot.get("events", []):
                iid = ev["instance_id"]
                role = ev["role"]
                if iid not in inst_map:
                    raise KeyError(f"Shot '{sid}' event '{ev['event_id']}' references unknown instance '{iid}'")
                prod = products_compiled[inst_map[iid]]["spec"]
                if not prod["roles"].get(role):
                    raise ValueError(
                        f"Preflight FAIL: Shot '{sid}' event '{ev['event_id']}' requires role '{role}' on product '{prod['product_id']}', but it is unbound!"
                    )
                lf = int(ev["local_frame"])
                if not (0 <= lf < dur):
                    raise ValueError(f"Event '{ev['event_id']}' local_frame {lf} out of range [0, {dur})")
                compiled_events.append({
                    **ev,
                    "global_frame": cursor + lf,
                    "blender_frame": lf + 1,
                    "audio_sample": (cursor + lf) * samples_per_frame,
                })

            compiled_ui = []
            for ub in shot.get("ui_bindings", []):
                iid = ub["instance_id"]
                uid = ub["ui_source_id"]
                if iid not in inst_map:
                    raise KeyError(f"Shot '{sid}' ui_binding references unknown instance '{iid}'")
                if uid not in ui_compiled:
                    raise KeyError(f"Shot '{sid}' ui_binding references unknown ui_source '{uid}'")
                prod = products_compiled[inst_map[iid]]["spec"]
                if not prod["roles"].get("display") or not prod.get("display_spec"):
                    raise ValueError(f"Preflight FAIL: Shot '{sid}' binds UI to '{iid}', which has no 'display' role/display_spec!")
                compiled_ui.append({
                    **ub,
                    "sequence_rel_dir": f"ui_captures/{sid}_{iid}",
                    "capture_frames": dur + pad_pre + pad_post,
                    "blender_frame_offset": pad_pre,
                })

            cache_inputs = {
                "shot": shot,
                "products": {
                    pid: {
                        "spec_sha256": products_compiled[pid]["spec_sha256"],
                        "model_sha256": products_compiled[pid]["model_sha256"],
                    }
                    for pid in sorted(set(inst_map.values()))
                },
                "ui_sources": {
                    ub["ui_source_id"]: {
                        "html_sha256": ui_compiled[ub["ui_source_id"]]["html_sha256"],
                        "dependencies_sha256": ui_compiled[ub["ui_source_id"]]["dependencies_sha256"],
                        "width": ui_compiled[ub["ui_source_id"]]["width"],
                        "height": ui_compiled[ub["ui_source_id"]]["height"],
                        "dpr": ui_compiled[ub["ui_source_id"]]["dpr"],
                    }
                    for ub in compiled_ui
                },
                "resolution": film["resolution"],
                "fps": fps,
            }
            shot_cache_key = sha256_obj(cache_inputs)[:16]

            compiled_shots.append({
                "id": sid,
                "kind": skind,
                "is_3d": True,
                "description": shot.get("description", ""),
                "global_range": [cursor, cursor + dur],
                "local_range": [0, dur],
                "duration_frames": dur,
                "duration_sec": round(dur / fps, 4),
                "motion_pad_before": pad_pre,
                "motion_pad_after": pad_post,
                "blender_frame_start": 1,
                "blender_frame_end": dur,
                "blender_eval_range": [1 - pad_pre, dur + pad_post],
                "samples": int(shot.get("samples", 48)),
                "shutter_angle_deg": float(shot.get("shutter_angle_deg", 180)),
                "shutter_frames": round(float(shot.get("shutter_angle_deg", 180)) / 360.0, 4),
                "instances": shot["instances"],
                "camera": shot["camera"],
                "studio": shot["studio"],
                "events": compiled_events,
                "ui_bindings": compiled_ui,
                "plate_rel_dir": f"renders/{sid}__default/display",
                "plate_pattern": "display_%04d.png",
                "cache_key": shot_cache_key,
            })

        elif skind == "web_capture":
            pad_pre = int(shot.get("motion_pad_before", 0))
            pad_post = int(shot.get("motion_pad_after", 0))
            uid = shot.get("ui_source_id")
            cap_script_rel = None
            cap_script_sha = None
            cap_script_path = None
            cam_plan_rel = None
            cam_plan_sha = None
            cam_plan_audit = None
            cam_engine_sha = None
            ui_choreo_rel = None
            ui_choreo_sha = None
            excl_shot_deps: set[Path] = set()
            if uid:
                if uid not in ui_compiled:
                    raise KeyError(f"web_capture shot '{sid}' references unknown ui_source_id '{uid}'")
            if shot.get("capture_script"):
                cs = (project_root / shot["capture_script"]).resolve()
                if not cs.exists():
                    raise FileNotFoundError(f"web_capture shot '{sid}' capture_script missing: {cs}")
                cap_script_path = cs
                cap_script_rel = rel_posix(cs, project_root)
                cap_script_sha = sha256_file(cs)
                excl_shot_deps.add(cs)
            if shot.get("camera_plan"):
                cp = (project_root / shot["camera_plan"]).resolve()
                if not cp.exists():
                    raise FileNotFoundError(f"web_capture shot '{sid}' camera_plan missing: {cp}")
                cam_plan_rel = rel_posix(cp, project_root)
                cam_plan_sha = sha256_file(cp)
                cam_plan_audit = _audit_camera_plan_file(cp, fps, dur)
                cam_eng = SCRIPT_DIR / "software_camera.mjs"
                if cam_eng.exists():
                    cam_engine_sha = sha256_file(cam_eng)
                excl_shot_deps.add(cp)
            if shot.get("ui_choreography"):
                uc = (project_root / shot["ui_choreography"]).resolve()
                if not uc.exists():
                    raise FileNotFoundError(f"web_capture shot '{sid}' ui_choreography missing: {uc}")
                ui_choreo_rel = rel_posix(uc, project_root)
                ui_choreo_sha = sha256_file(uc)
                excl_shot_deps.add(uc)
            if not uid and not cap_script_rel:
                raise ValueError(f"web_capture shot '{sid}' must specify 'ui_source_id' and/or 'capture_script'")

            ui_sroot = (
                (project_root / ui_compiled[uid]["static_root_rel"]).resolve()
                if (uid and ui_compiled[uid].get("static_root_rel")) else None
            )
            shot_excl = film_excl_dirs | {str(x).strip("/\\") for x in (shot.get("exclude_dirs") or []) if str(x).strip()}
            shot_deps, shot_deps_sha = _collect_dependency_digests(
                [cap_script_path] if cap_script_path else [],
                static_root=ui_sroot,
                project_root=project_root,
                out_dir=out_dir,
                explicit_patterns=shot.get("dependencies") or shot.get("watch_files") or shot.get("input_files"),
                exclude_files=excl_shot_deps,
                extra_excluded_dirs=shot_excl,
            )

            compiled_events = []
            for ev in shot.get("events", []):
                lf = int(ev["local_frame"])
                if not (0 <= lf < dur):
                    raise ValueError(f"Event '{ev.get('event_id')}' local_frame {lf} out of range [0, {dur})")
                compiled_events.append({
                    **ev,
                    "global_frame": cursor + lf,
                    "audio_sample": (cursor + lf) * samples_per_frame,
                })

            seq_rel = shot.get("capture_frames_dir") or f"ui_captures/{sid}"
            cache_inputs = {
                "shot": shot,
                "ui_source": ui_compiled[uid] if uid else None,
                "capture_script_sha256": cap_script_sha,
                "camera_plan_sha256": cam_plan_sha,
                "camera_engine_sha256": cam_engine_sha,
                "ui_choreography_sha256": ui_choreo_sha,
                "dependencies_sha256": shot_deps_sha,
                "resolution": film["resolution"],
                "fps": fps,
            }
            shot_cache_key = sha256_obj(cache_inputs)[:16]

            compiled_shots.append({
                "id": sid,
                "kind": skind,
                "is_3d": False,
                "description": shot.get("description", ""),
                "global_range": [cursor, cursor + dur],
                "local_range": [0, dur],
                "duration_frames": dur,
                "duration_sec": round(dur / fps, 4),
                "motion_pad_before": pad_pre,
                "motion_pad_after": pad_post,
                "ui_source_id": uid,
                "capture_script_rel": cap_script_rel,
                "capture_script_sha256": cap_script_sha,
                "camera_plan_rel": cam_plan_rel,
                "camera_plan_sha256": cam_plan_sha,
                "camera_plan_audit": cam_plan_audit,
                "ui_choreography_rel": ui_choreo_rel,
                "ui_choreography_sha256": ui_choreo_sha,
                "dependencies": shot_deps,
                "dependencies_sha256": shot_deps_sha,
                "camera": shot.get("camera", {}),
                "events": compiled_events,
                "ui_bindings": [],
                "plate_rel_dir": seq_rel,
                "plate_pattern": "frame_%04d.png",
                "cache_key": shot_cache_key,
            })

        elif skind == "native_capture":
            src_video_rel = None
            src_video_sha = None
            src_seq_rel = None
            src_seq_sha = None
            src_seq_count = 0
            start_sec = shot.get("source_start_sec", 0)
            exp_src_fps = shot.get("expected_source_fps", fps)
            for field, value, minimum in (("source_start_sec", start_sec, 0), ("expected_source_fps", exp_src_fps, 1)):
                if type(value) not in (int, float) or not math.isfinite(value) or value < minimum:
                    raise ValueError(f"native_capture '{sid}' {field} must be a finite number >= {minimum}")
            unknown_allow = sorted(k for k in shot if k.startswith("allow_") and k not in ALLOWED_NATIVE_CAPTURE_OVERRIDES)
            if unknown_allow:
                raise ValueError(
                    f"native_capture '{sid}' has unsupported override key(s): {', '.join(unknown_allow)} "
                    f"(supported: {', '.join(ALLOWED_NATIVE_CAPTURE_OVERRIDES)})"
                )
            override_flags: dict[str, bool] = {}
            for ov_key in ALLOWED_NATIVE_CAPTURE_OVERRIDES:
                if ov_key in shot:
                    ov_val = shot[ov_key]
                    if not isinstance(ov_val, bool):
                        raise ValueError(
                            f"native_capture '{sid}' {ov_key} must be a boolean (got {ov_val!r})"
                        )
                    override_flags[ov_key] = ov_val
                else:
                    override_flags[ov_key] = False
            first_frame = 1 + math.floor(start_sec * exp_src_fps + 0.5)
            if shot.get("source_video"):
                sv = (project_root / shot["source_video"]).resolve()
                if not sv.exists():
                    raise FileNotFoundError(f"native_capture shot '{sid}' source_video missing: {sv}")
                src_video_rel = rel_posix(sv, project_root)
                src_video_sha = sha256_file(sv)
            elif shot.get("source_sequence_dir"):
                sd = (project_root / shot["source_sequence_dir"]).resolve()
                if not sd.exists():
                    raise FileNotFoundError(f"native_capture shot '{sid}' source_sequence_dir missing: {sd}")
                src_seq_rel = rel_posix(sd, project_root)
                pat = shot.get("source_pattern", "frame_%04d.png")
                need_n = math.ceil(dur * exp_src_fps / fps)
                src_seq_sha, src_seq_count = sequence_digest(sd, pat, first_frame, need_n)
            else:
                raise ValueError(f"native_capture shot '{sid}' must specify 'source_video' or 'source_sequence_dir'")

            seq_rel = f"ui_captures/{sid}"
            cache_inputs = {
                "shot": shot,
                "native_capture_audit_version": NATIVE_CAPTURE_AUDIT_VERSION,
                "native_capture_audit_revision": NATIVE_CAPTURE_AUDIT_REVISION,
                "source_video_sha256": src_video_sha,
                "source_sequence_rel": src_seq_rel,
                "source_sequence_sha256": src_seq_sha,
                "resolution": film["resolution"],
                "fps": fps,
            }
            if src_seq_rel and first_frame != 1:
                cache_inputs["source_first_frame"] = first_frame
            shot_cache_key = sha256_obj(cache_inputs)[:16]

            compiled_shots.append({
                "id": sid,
                "kind": skind,
                "is_3d": False,
                "description": shot.get("description", ""),
                "global_range": [cursor, cursor + dur],
                "local_range": [0, dur],
                "duration_frames": dur,
                "duration_sec": round(dur / fps, 4),
                "motion_pad_before": 0,
                "motion_pad_after": 0,
                "source_video_rel": src_video_rel,
                "source_video_sha256": src_video_sha,
                "source_sequence_rel": src_seq_rel,
                "source_sequence_sha256": src_seq_sha,
                "source_sequence_file_count": src_seq_count,
                "source_pattern": shot.get("source_pattern", "frame_%04d.png"),
                "source_start_sec": float(start_sec),
                "source_first_frame": first_frame if src_seq_rel else None,
                "expected_source_fps": float(exp_src_fps),
                "allow_vfr": override_flags["allow_vfr"],
                "allow_fps_resample": override_flags["allow_fps_resample"],
                "allow_av_drift": override_flags["allow_av_drift"],
                "events": shot.get("events", []),
                "ui_bindings": [],
                "plate_rel_dir": seq_rel,
                "plate_pattern": "frame_%04d.png",
                "cache_key": shot_cache_key,
            })

        cursor += dur

    # Compile Module 2 overlays (strictly decoupled from plate cache keys so copy edits NEVER re-render plates!)
    copy_data = {}
    copy_rel = None
    if film.get("copy_path"):
        copy_file = (project_root / film["copy_path"]).resolve()
        copy_data = json.loads(copy_file.read_text(encoding="utf-8"))
        copy_rel = rel_posix(copy_file, project_root)

    specs_data = {}
    specs_rel = None
    if film.get("product_specs_path"):
        specs_file = (project_root / film["product_specs_path"]).resolve()
        specs_data = json.loads(specs_file.read_text(encoding="utf-8"))
        specs_rel = rel_posix(specs_file, project_root)

    creative_brief_data = None
    creative_brief_rel = None
    creative_brief_sha = None
    if film.get("creative_brief_path"):
        cb_file = (project_root / film["creative_brief_path"]).resolve()
        if not cb_file.exists():
            raise FileNotFoundError(f"creative_brief_path not found: {cb_file}")
        creative_brief_data = json.loads(cb_file.read_text(encoding="utf-8"))
        creative_brief_rel = rel_posix(cb_file, project_root)
        creative_brief_sha = sha256_file(cb_file)

    shot_by_id = {s["id"]: s for s in compiled_shots}
    compiled_overlays = []
    for ov in film.get("overlays", []):
        oid = ov["id"]
        ov_kind = ov["kind"]
        raw_html_path = ov.get("html_path")
        if raw_html_path:
            ov_html = (project_root / raw_html_path).resolve()
            if not ov_html.exists():
                raise FileNotFoundError(f"Overlay '{oid}' HTML not found: {ov_html}")
            ov_html_rel = rel_posix(ov_html, project_root)
            ov_html_sha = sha256_file(ov_html)
            ov_deps, ov_deps_sha = _collect_dependency_digests(
                [ov_html],
                static_root=None,
                project_root=project_root,
                out_dir=out_dir,
                explicit_patterns=ov.get("dependencies") or ov.get("watch_files"),
                exclude_files={ov_html},
                extra_excluded_dirs=film_excl_dirs,
            )
        elif ov_kind == "spatial_weave":
            ov_html_rel = None
            ov_html_sha = None
            ov_deps = []
            ov_deps_sha = None
        else:
            raise KeyError(f"Overlay '{oid}' missing required 'html_path'")

        copy_overlays = copy_data.get("overlays") if isinstance(copy_data.get("overlays"), dict) else {}
        copy_key_missing = bool(ov_html_rel and copy_overlays and oid not in copy_overlays)
        if copy_key_missing:
            print(
                f"[plan:warn] Overlay '{oid}' not found in copy.json['overlays'] "
                f"(available: {sorted(copy_overlays.keys())})"
            )
        ov_copy = copy_overlays.get(oid, {})
        plate_sid = ov.get("plate_shot_id")
        if plate_sid and plate_sid not in shot_by_id:
            raise KeyError(f"Overlay '{oid}' references unknown plate_shot_id '{plate_sid}'")
        dur = int(ov.get("duration_frames") or (shot_by_id[plate_sid]["duration_frames"] if plate_sid else 120))
        matte_objects = ov.get("matte_objects", [])

        matte_cache_key = None
        if plate_sid and matte_objects:
            matte_cache_key = sha256_obj({
                "plate_shot_id": plate_sid,
                "plate_shot_cache_key": shot_by_id[plate_sid]["cache_key"],
                "matte_objects": matte_objects,
                "duration_frames": dur,
            })[:16]

        overlay_rel_dir = str(ov.get("overlay_rel_dir") or ov.get("overlay_dir") or f"overlays/{oid}").replace("\\", "/")
        matte_rel_raw = ov.get("matte_rel_dir") or ov.get("matte_dir")
        matte_rel_dir = (
            str(matte_rel_raw).replace("\\", "/")
            if matte_rel_raw
            else (f"mattes/{oid}" if (matte_cache_key or ov_kind in ("behind_subject_title", "spatial_weave")) else None)
        )
        front_rel_raw = ov.get("front_overlay_rel_dir") or ov.get("front_overlay_dir")
        front_overlay_rel_dir = (
            str(front_rel_raw).replace("\\", "/")
            if front_rel_raw
            else (f"overlays/{oid}_front" if ov_kind == "spatial_weave" else None)
        )

        overlay_cache_key = sha256_obj({
            "id": oid,
            "kind": ov_kind,
            "html_sha256": ov_html_sha,
            "dependencies_sha256": ov_deps_sha,
            "copy": ov_copy,
            "product_specs": specs_data,
            "duration_frames": dur,
            "resolution": film["resolution"],
            "fps": fps,
            "overlay_rel_dir": overlay_rel_dir,
            "matte_rel_dir": matte_rel_dir,
            "front_overlay_rel_dir": front_overlay_rel_dir,
        })[:16]

        compiled_overlays.append({
            "id": oid,
            "kind": ov_kind,
            "description": ov.get("description", ""),
            "html_rel": ov_html_rel,
            "html_sha256": ov_html_sha,
            "dependencies": ov_deps,
            "dependencies_sha256": ov_deps_sha,
            "plate_shot_id": plate_sid,
            "duration_frames": dur,
            "duration_sec": round(dur / fps, 4),
            "matte_objects": matte_objects,
            "matte_rel_dir": matte_rel_dir,
            "matte_cache_key": matte_cache_key,
            "overlay_rel_dir": overlay_rel_dir,
            "front_overlay_rel_dir": front_overlay_rel_dir,
            "overlay_cache_key": overlay_cache_key,
            "background_color": ov.get("background_color", "#07090E"),
            "copy": ov_copy,
            "copy_key_missing": copy_key_missing,
            "product_specs": specs_data,
        })

    # Module 3: Compile edit timeline, source-frame -> edit-frame mapping, and audio config
    ov_by_id = {o["id"]: o for o in compiled_overlays}
    compiled_edit = None
    if film.get("edit"):
        ed = film["edit"]
        raw_hold = ed.get("tail_hold_frames", 0)
        if isinstance(raw_hold, bool) or not isinstance(raw_hold, int) or raw_hold < 0:
            raise ValueError(f"edit.tail_hold_frames must be an integer >= 0 (got {raw_hold!r})")
        tail_hold_frames = int(raw_hold)
        edit_cursor = 0
        prev_cid: str | None = None
        prev_clip_dur = 0
        prev_in_overlap = 0
        compiled_clips = []
        clip_by_id = {}
        for ci, c in enumerate(ed.get("clips", [])):
            cid = c["clip_id"]
            skind = c["source_kind"]
            sid = c["source_id"]
            if skind == "shot":
                if sid not in shot_by_id:
                    raise KeyError(f"Edit clip '{cid}' references unknown shot '{sid}'")
                src_dur = int(shot_by_id[sid]["duration_frames"])
                src_cache = shot_by_id[sid]["cache_key"]
            elif skind == "overlay":
                if sid not in ov_by_id:
                    raise KeyError(f"Edit clip '{cid}' references unknown overlay '{sid}'")
                src_dur = int(ov_by_id[sid]["duration_frames"])
                src_cache = ov_by_id[sid]["overlay_cache_key"]
            else:
                raise ValueError(f"Edit clip '{cid}' has unsupported source_kind '{skind}'")

            s0 = int(c.get("src_start_frame", 0))
            s1 = int(c.get("src_end_frame", src_dur))
            if not (0 <= s0 < s1 <= src_dur):
                raise ValueError(f"Edit clip '{cid}' invalid src range [{s0}, {s1}) for source duration {src_dur}")
            cdur = s1 - s0

            raw_trans = c.get("transition_in")
            if raw_trans is not None:
                if ci == 0:
                    raise ValueError(f"Edit clip '{cid}' is the first clip and cannot declare transition_in")
                if not isinstance(raw_trans, dict):
                    raise ValueError(f"Edit clip '{cid}' transition_in must be an object (got {raw_trans!r})")
                t_kind = str(raw_trans.get("kind", "dissolve")).strip()
                if t_kind not in SUPPORTED_TRANSITION_KINDS:
                    raise ValueError(
                        f"Edit clip '{cid}' has unsupported transition_in.kind {t_kind!r}; "
                        f"expected one of {SUPPORTED_TRANSITION_KINDS}"
                    )
                raw_tf = raw_trans.get("frames", 6)
                if isinstance(raw_tf, bool) or not isinstance(raw_tf, int) or raw_tf < 1:
                    raise ValueError(f"Edit clip '{cid}' transition_in.frames must be an integer >= 1 (got {raw_tf!r})")
                if prev_in_overlap + raw_tf > prev_clip_dur:
                    raise ValueError(
                        f"Edit clip '{prev_cid}' cannot absorb overlapping transitions "
                        f"(in={prev_in_overlap} + out={raw_tf} = {prev_in_overlap + raw_tf} > duration={prev_clip_dur}); "
                        f"only pairwise transitions are supported"
                    )
                if raw_tf > cdur:
                    raise ValueError(
                        f"Edit clip '{cid}' transition_in.frames ({raw_tf}) exceeds clip duration ({cdur})"
                    )
                overlap = raw_tf
                compiled_trans = {"kind": t_kind, "frames": overlap}
            else:
                overlap = 0
                compiled_trans = None

            e_in = edit_cursor - overlap
            e_out = e_in + cdur
            edit_cursor = e_out
            prev_cid = cid
            prev_clip_dur = cdur
            prev_in_overlap = overlap

            clip_obj = {
                "clip_id": cid,
                "source_kind": skind,
                "source_id": sid,
                "source_cache_key": src_cache,
                "src_range": [s0, s1],
                "edit_range": [e_in, e_out],
                "duration_frames": cdur,
                "duration_sec": round(cdur / fps, 4),
                "speed_ratio": 1.0,
                "intent": c.get("intent", "standard"),
                "max_duration_sec": c.get("max_duration_sec"),
                "note": c.get("note", ""),
            }
            if compiled_trans is not None:
                clip_obj["transition_in"] = compiled_trans
            compiled_clips.append(clip_obj)
            clip_by_id[cid] = clip_obj

        if tail_hold_frames > 0 and not compiled_clips:
            raise ValueError("edit.tail_hold_frames > 0 requires at least one clip")
        total_frames = edit_cursor + tail_hold_frames

        def map_source_to_edit(cid: str, src_local_f: int, allow_end: bool = False) -> tuple[int, float, int]:
            if cid not in clip_by_id:
                raise KeyError(f"Audio anchor references unknown clip_id '{cid}'")
            cl = clip_by_id[cid]
            s0, s1 = cl["src_range"]
            hi_ok = (src_local_f <= s1) if allow_end else (src_local_f < s1)
            if not (s0 <= src_local_f and hi_ok):
                raise ValueError(
                    f"Source frame {src_local_f} out of clip '{cid}' range [{s0}, {s1}{']' if allow_end else ')'}"
                )
            ef = cl["edit_range"][0] + (src_local_f - s0)
            return ef, round(ef / fps, 6), ef * samples_per_frame

        ed_audio = ed.get("audio", {})
        audio_mode = ed_audio.get("mode", "bgm_foley")
        bgm_cfg = ed_audio.get("bgm", {})
        bgm_resolved = None
        bgm_sha = None
        if bgm_cfg.get("source_path"):
            bp = (project_root / bgm_cfg["source_path"]).resolve()
            bgm_resolved = str(bp)
            if bp.exists():
                bgm_sha = sha256_file(bp)[:16]

        passthrough_resolved = None
        passthrough_sha = None
        if ed_audio.get("source_path"):
            pp = (project_root / ed_audio["source_path"]).resolve()
            passthrough_resolved = str(pp)
            if pp.exists():
                passthrough_sha = sha256_file(pp)[:16]

        mapped_ducks = []
        for dw in bgm_cfg.get("duck_windows", []):
            ef, t_sec, samp = map_source_to_edit(dw["anchor_clip_id"], int(dw["anchor_source_local_frame"]))
            mapped_ducks.append({
                **dw,
                "anchor_edit_frame": ef,
                "anchor_time_sec": t_sec,
                "anchor_sample": samp,
            })

        mapped_cues = []
        for cue in ed_audio.get("foley_cues", []):
            ef, t_sec, samp = map_source_to_edit(cue["clip_id"], int(cue["source_local_frame"]))
            item = {
                **cue,
                "edit_frame": ef,
                "time_sec": t_sec,
                "sample_index": samp,
            }
            if "end_source_local_frame" in cue and cue["end_source_local_frame"] is not None:
                end_cid = cue.get("end_clip_id") or cue["clip_id"]
                ef_end, t_end, samp_end = map_source_to_edit(end_cid, int(cue["end_source_local_frame"]), allow_end=True)
                if ef_end <= ef:
                    raise ValueError(
                        f"Audio cue '{cue.get('cue_id')}' end_edit_frame {ef_end} must exceed start edit_frame {ef}"
                    )
                item["end_clip_id"] = end_cid
                item["end_edit_frame"] = ef_end
                item["end_time_sec"] = t_end
                item["end_sample_index"] = samp_end
            mapped_cues.append(item)

        edit_cache_key = sha256_obj({
            "master_id": ed.get("master_id", "master"),
            "clips": compiled_clips,
            "tail_hold_frames": tail_hold_frames,
            "audio_mode": audio_mode,
            "source_sha": passthrough_sha,
            "bgm": {k: v for k, v in bgm_cfg.items() if k != "duck_windows"},
            "bgm_sha": bgm_sha,
            "duck_windows": mapped_ducks,
            "foley_cues": mapped_cues,
            "fps": fps,
            "sr": sr,
            "resolution": film["resolution"],
        })[:16]

        compiled_edit = {
            "master_id": ed.get("master_id", "master"),
            "description": ed.get("description", ""),
            "total_frames": total_frames,
            "total_duration_sec": round(total_frames / fps, 4),
            "total_audio_samples": total_frames * samples_per_frame,
            "tail_hold_frames": tail_hold_frames,
            "edit_cache_key": edit_cache_key,
            "clips": compiled_clips,
            "audio": {
                "mode": audio_mode,
                "source_path": ed_audio.get("source_path"),
                "resolved_source_path": passthrough_resolved,
                "source_sha256_16": passthrough_sha,
                "same_gain_metadata": ed_audio.get("same_gain_metadata"),
                "bgm": {
                    **{k: v for k, v in bgm_cfg.items() if k != "duck_windows"},
                    "resolved_path": bgm_resolved,
                    "source_sha256_16": bgm_sha,
                    "duck_windows": mapped_ducks,
                },
                "foley_cues": mapped_cues,
            },
            "workbench_captions": ed.get("workbench_captions", []),
        }

    # Resolve any relative file paths inside qa_declarations (e.g. same_gain_audit.source_raw_wav)
    qa_decl = json.loads(json.dumps(film.get("qa_declarations") or {}))
    for mw in (qa_decl.get("motion_windows") or []):
        cadence_val = mw.get("cadence", "continuous_60hz")
        if cadence_val not in ALLOWED_MOTION_CADENCES:
            raise ValueError(
                f"Unsupported qa_declarations.motion_windows cadence {cadence_val!r} on '{mw.get('label', 'unnamed')}' "
                f"(allowed: {', '.join(ALLOWED_MOTION_CADENCES)})"
            )
    sga = qa_decl.get("same_gain_audit")
    if isinstance(sga, dict):
        for path_key in ("source_raw_wav", "source_cut_wav"):
            if sga.get(path_key):
                sga[f"resolved_{path_key}"] = str((project_root / sga[path_key]).resolve())

    res_w, res_h = int(film["resolution"][0]), int(film["resolution"][1])
    total_ef = int(compiled_edit["total_frames"]) if compiled_edit is not None else None
    disallowed_ev_paths: set[Path] = {film_path, (out_dir.resolve() / "edit-plan.json")}
    for c_rel in (copy_rel, creative_brief_rel, specs_rel):
        if c_rel:
            disallowed_ev_paths.add((project_root / c_rel).resolve())
    for p_item in products_compiled.values():
        if p_item.get("spec_rel"):
            disallowed_ev_paths.add((project_root / p_item["spec_rel"]).resolve())

    def _validate_qa_roi(roi, owner: str) -> None:
        if roi is None:
            return
        err = _validate_roi_box(roi, res_w, res_h, owner)
        if err:
            raise ValueError(err)

    def _validate_qa_frame_idx(raw_val, owner: str, field_name: str, *, allow_end: bool = False) -> int | None:
        val, err = _validate_frame_idx_value(raw_val, total_ef, owner, field_name, allow_end=allow_end)
        if err:
            raise ValueError(err)
        return val

    cut_checks = qa_decl.get("cut_continuity_checks") or []
    if cut_checks:
        if not isinstance(cut_checks, list):
            raise ValueError("qa_declarations.cut_continuity_checks must be a list")
        ranges = plate_ranges(compiled_edit) if compiled_edit else {}
        for idx_c, chk in enumerate(cut_checks):
            if not isinstance(chk, dict):
                raise ValueError(f"qa_declarations.cut_continuity_checks[{idx_c}] must be a dict")
            lbl = str(chk.get("label") or f"{chk.get('from_clip_id', '?')}->{chk.get('to_clip_id', '?')}")
            _, mad_err = parse_cut_max_mad(chk)
            if mad_err:
                raise ValueError(f"qa_declarations.cut_continuity_checks '{lbl}': {mad_err}")

            idx_a = _validate_qa_frame_idx(chk.get("frame_a"), f"qa_declarations.cut_continuity_checks '{lbl}'", "frame_a")
            idx_b = _validate_qa_frame_idx(chk.get("frame_b"), f"qa_declarations.cut_continuity_checks '{lbl}'", "frame_b")
            if compiled_edit is not None:
                if idx_a is None and chk.get("from_clip_id"):
                    cid_a = chk["from_clip_id"]
                    if not isinstance(cid_a, str) or cid_a not in ranges:
                        raise ValueError(
                            f"qa_declarations.cut_continuity_checks '{lbl}' from_clip_id '{cid_a}' has no primary output frames"
                        )
                    idx_a = ranges[cid_a][1] - 1
                if idx_b is None and chk.get("to_clip_id"):
                    cid_b = chk["to_clip_id"]
                    if not isinstance(cid_b, str) or cid_b not in ranges:
                        raise ValueError(
                            f"qa_declarations.cut_continuity_checks '{lbl}' to_clip_id '{cid_b}' has no primary output frames"
                        )
                    idx_b = ranges[cid_b][0]

                if idx_a is None or idx_b is None:
                    raise ValueError(f"cut_continuity_checks '{lbl}' requires a frame index or clip ID on both sides")

            if idx_a is not None and idx_b is not None and idx_a == idx_b:
                raise ValueError(
                    f"qa_declarations.cut_continuity_checks '{lbl}' compares identical frames "
                    f"(frame_a={idx_a}, frame_b={idx_b}); two distinct frame indices are required."
                )

            _validate_qa_roi(chk.get("roi"), f"qa_declarations.cut_continuity_checks '{lbl}'")

    state_checks = qa_decl.get("state_continuity_checks") or []
    if state_checks:
        if not isinstance(state_checks, list):
            raise ValueError("qa_declarations.state_continuity_checks must be a list")
        for idx_s, chk in enumerate(state_checks):
            errs = validate_state_continuity_check(
                chk, res_w, res_h, total_ef,
                project_root=project_root, disallowed_paths=disallowed_ev_paths, owner=f"state_check_{idx_s}",
            )
            if errs:
                raise ValueError(errs[0])
            for pkey, rkey in (
                ("from_evidence_path", "resolved_from_evidence_path"),
                ("to_evidence_path", "resolved_to_evidence_path"),
            ):
                if chk.get(pkey):
                    chk[rkey] = str((project_root / chk[pkey]).resolve())
            vc = chk.get("visual_content_check")
            if isinstance(vc, dict):
                if vc.get("expected_template_path"):
                    vc["resolved_expected_template_path"] = str((project_root / vc["expected_template_path"]).resolve())
                if vc.get("wrong_template_paths"):
                    vc["resolved_wrong_template_paths"] = [
                        str((project_root / p).resolve()) for p in vc["wrong_template_paths"]
                    ]

    audio_cue_checks = qa_decl.get("audio_cue_match_checks") or []
    if audio_cue_checks:
        if not isinstance(audio_cue_checks, list):
            raise ValueError("qa_declarations.audio_cue_match_checks must be a list")
        for idx_a, chk in enumerate(audio_cue_checks):
            errs = validate_audio_cue_match_check(chk, owner=f"audio_cue_{idx_a}")
            if errs:
                raise ValueError(errs[0])
            if chk.get("reference_wav_path"):
                chk["resolved_reference_wav_path"] = str((project_root / chk["reference_wav_path"]).resolve())

    edge_checks = qa_decl.get("frame_edge_clearance_checks") or []
    if edge_checks:
        if not isinstance(edge_checks, list):
            raise ValueError("qa_declarations.frame_edge_clearance_checks must be a list")
        for idx_e, chk in enumerate(edge_checks):
            errs = validate_frame_edge_clearance_check(chk, res_w, res_h, total_ef, owner=f"edge_check_{idx_e}")
            if errs:
                raise ValueError(errs[0])
            if chk.get("matte_dir"):
                chk["resolved_matte_dir"] = str((project_root / chk["matte_dir"]).resolve())

    track = film.get("track")
    if not track:
        has_3d = requires_blender
        has_ui = bool(ui_compiled) or any(s["kind"] in ("web_capture", "native_capture") for s in compiled_shots)
        track = "hybrid" if (has_3d and has_ui) else ("hardware" if has_3d else "software")

    plan = {
        "schema_version": schema_ver,
        "generator_version": GENERATOR_VERSION,
        "project_id": film["project_id"],
        "track": track,
        "requires_blender": requires_blender,
        "project_root": str(project_root),
        "film_rel": rel_posix(film_path, project_root),
        "film_sha256": sha256_file(film_path),
        "copy_rel": copy_rel,
        "copy_sha256": sha256_file(copy_file) if copy_rel else None,
        "creative_brief_rel": creative_brief_rel,
        "creative_brief_sha256": creative_brief_sha,
        "creative_brief": creative_brief_data,
        "product_specs_rel": specs_rel,
        "product_specs_sha256": sha256_file(specs_file) if specs_rel else None,
        "fps": fps,
        "resolution": film["resolution"],
        "audio_sample_rate": sr,
        "audio_samples_per_frame": samples_per_frame,
        "total_frames": cursor,
        "total_duration_sec": round(cursor / fps, 4),
        "total_audio_samples": cursor * samples_per_frame,
        "frame_clock_contract": {
            "global_indexing": "0-based half-open [in, out)",
            "local_indexing": "0-based half-open [0, duration_frames)",
            "blender_frame_formula": "blender_frame = local_frame + 1",
            "audio_sample_formula": "sample = global_frame * 800",
            "edit_frame_formula": "edit_frame = clip.edit_range[0] + (source_local_frame - clip.src_range[0])",
        },
        "color_pipeline": film.get("color_pipeline", {
            "view_transform": "AgX" if requires_blender else "sRGB",
            "look": "AgX - Medium High Contrast" if requires_blender else "None",
            "delivery_color_space": "bt709",
        }),
        "products": products_compiled,
        "ui_sources": ui_compiled,
        "shots": compiled_shots,
        "overlays": compiled_overlays,
        "edit": compiled_edit,
        "qa_declarations": qa_decl,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    plan_file = out_dir / "edit-plan.json"
    plan_file.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
    for s in compiled_shots:
        ca = s.get("camera_plan_audit")
        if ca and ca.get("status") in ("REVIEW", "FAIL"):
            print(f"[plan] [{ca['status']}] shot '{s['id']}' camera_plan '{s.get('camera_plan_rel')}':")
            for item in (ca.get("review_items") or []):
                print(f"  - {item.get('target_id')} [{item.get('field')}]: {item.get('message')}")
            for iss in (ca.get("issues") or []):
                print(f"  - ISSUE: {iss}")
    return plan


def main() -> None:
    ap = argparse.ArgumentParser(description="Compile film.json (+ optional product.json) -> edit-plan.json")
    ap.add_argument("--project", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    plan = compile_plan(args.project, args.out)
    print(
        f"[plan] Compiled '{plan['project_id']}' (track={plan['track']}, requires_blender={plan['requires_blender']}) "
        f"| {len(plan['shots'])} shots | {plan['total_frames']} frames ({plan['total_duration_sec']}s @ {plan['fps']} fps)"
    )
    for s in plan["shots"]:
        print(f"  - {s['id']} ({s['kind']}): global={s['global_range']} local={s['local_range']} cache={s['cache_key']}")


if __name__ == "__main__":
    main()
