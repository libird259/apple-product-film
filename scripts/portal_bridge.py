#!/usr/bin/env python3
"""v3.4 Portal Bridge: Seamless 3D Hardware <-> Software Canvas One-Take Handoff.

Generates a single frame-accurate PNG sequence (`frame_%04d.png`) + `portal_manifest.json` bridging
a 3D Cycles `portal_dive` sequence (`display_%04d.png`) into a 60Hz `web_capture` / `native_capture`
sequence (`frame_%04d.png`), or pulling back cleanly (`software_to_3d`), across a tunable exponential
scale-matched feathered handoff window (`handoff_frames`).
"""
from __future__ import annotations
from pathlib import Path
import argparse
import json
import math
import os
import re
import shutil
import tempfile
import numpy as np
from PIL import Image

NUMBERED_FRAME_RE = re.compile(r"^frame_(\d{4,})\.png$")
PRINTF_INT_RE = re.compile(r"%(0?)(\d*)d")
GENERIC_SEQ_RE = re.compile(r"^([A-Za-z0-9._-]*?)(\d+)(\.(?:png|jpg|jpeg))$", re.IGNORECASE)


def _validate_pattern(pat: str, side: str) -> tuple[re.Pattern[str], int]:
    if not isinstance(pat, str) or not pat.strip():
        raise ValueError(f"portal_bridge {side} pattern must be a non-empty string (got {pat!r})")
    if "/" in pat or "\\" in pat or ".." in pat:
        raise ValueError(f"portal_bridge {side} pattern must be a filename template without path separators: {pat!r}")
    matches = list(PRINTF_INT_RE.finditer(pat))
    if len(matches) != 1:
        raise ValueError(
            f"portal_bridge {side} pattern must contain exactly one integer printf placeholder (e.g. 'display_%04d.png'), got {pat!r}"
        )
    m = matches[0]
    prefix = re.escape(pat[:m.start()])
    suffix = re.escape(pat[m.end():])
    pad_flag, width_str = m.group(1), m.group(2)
    if pad_flag == "0" and width_str:
        w = int(width_str)
        num_pat = rf"(\d{{{w},}})"
    else:
        num_pat = r"(\d+)"
    return re.compile(rf"^{prefix}{num_pat}{suffix}$"), (int(width_str) if (pad_flag == "0" and width_str) else 0)


def _default_pattern_for(side: str, direction: str) -> str:
    if direction == "software_to_3d":
        return "frame_%04d.png" if side == "dir_a" else "display_%04d.png"
    return "display_%04d.png" if side == "dir_a" else "frame_%04d.png"


def _read_manifest_expectation(seq_dir: Path, resolved_pat: str) -> tuple[int | None, str | None, str | None]:
    for fname, count_key in (("capture_manifest.json", "frame_count"), ("portal_manifest.json", "total_frames")):
        mp = seq_dir / fname
        if not mp.is_file():
            continue
        try:
            data = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        man_pat = data.get("pattern") if isinstance(data.get("pattern"), str) else None
        if man_pat and man_pat != resolved_pat:
            continue
        raw_cnt = data.get(count_key)
        if isinstance(raw_cnt, int) and not isinstance(raw_cnt, bool) and raw_cnt >= 0:
            return raw_cnt, f"{fname}:{count_key}", man_pat
    return None, None, None


def _discover_sequence_pattern(seq_dir: Path, side: str, direction: str) -> str:
    preferred = _default_pattern_for(side, direction)
    groups: dict[tuple[str, str], list[str]] = {}
    for entry in sorted(seq_dir.iterdir(), key=lambda p: p.name):
        if not entry.is_file():
            continue
        m = GENERIC_SEQ_RE.match(entry.name)
        if not m:
            continue
        prefix, digits, ext = m.group(1), m.group(2), m.group(3)
        if not prefix and len(digits) < 1:
            continue
        groups.setdefault((prefix, ext), []).append(digits)

    if len(groups) > 1:
        listed = ", ".join(sorted(f"{pfx}%d{ext}" for pfx, ext in groups.keys()))
        raise ValueError(
            f"portal_bridge {side} ({seq_dir}) is ambiguous: multiple numbered image sequence templates detected ({listed}). "
            f"Pass --pat-a / --pat-b explicitly."
        )
    if len(groups) == 1:
        (prefix, ext), digits_list = next(iter(groups.items()))
        if any(len(d) >= 2 and d.startswith("0") for d in digits_list):
            pad_w = min(len(d) for d in digits_list)
            candidate = f"{prefix}%0{pad_w}d{ext}"
            if pad_w == 4:
                pref_rx, _ = _validate_pattern(preferred, side)
                only_files = [p.name for p in seq_dir.iterdir() if p.is_file() and GENERIC_SEQ_RE.match(p.name)]
                if only_files and all(pref_rx.match(fn) for fn in only_files):
                    return preferred
            return candidate
        # Prefer direction default template if it matches every numbered file in the single group
        pref_rx, _ = _validate_pattern(preferred, side)
        only_files = [p.name for p in seq_dir.iterdir() if p.is_file() and GENERIC_SEQ_RE.match(p.name)]
        if only_files and all(pref_rx.match(fn) for fn in only_files):
            return preferred
        return f"{prefix}%d{ext}"
    return preferred


def _discover_and_validate_sequence(
    seq_dir: Path,
    pat: str | None,
    *,
    side: str,
    direction: str,
    expected_frames: int | None = None,
) -> tuple[list[Path], str, dict]:
    if not seq_dir.exists() or not seq_dir.is_dir():
        raise FileNotFoundError(f"portal_bridge {side} directory does not exist: {seq_dir}")

    resolved_pat = pat if pat is not None else _discover_sequence_pattern(seq_dir, side, direction)
    rx, _ = _validate_pattern(resolved_pat, side)

    matched: list[tuple[int, Path]] = []
    seen_indices: dict[int, list[str]] = {}
    for entry in seq_dir.iterdir():
        if not entry.is_file():
            continue
        m = rx.match(entry.name)
        if not m:
            continue
        idx = int(m.group(1))
        try:
            canonical = resolved_pat % idx
        except (TypeError, ValueError) as exc:
            raise ValueError(f"portal_bridge {side} invalid pattern {resolved_pat!r}: {exc}") from exc
        if entry.name != canonical:
            continue
        matched.append((idx, entry))
        seen_indices.setdefault(idx, []).append(entry.name)

    if not matched:
        raise FileNotFoundError(
            f"portal_bridge {side} ({seq_dir}) contains no sequence frames matching pattern {resolved_pat!r}."
        )

    dups = {k: v for k, v in seen_indices.items() if len(v) > 1}
    if dups:
        raise ValueError(
            f"portal_bridge {side} ({seq_dir}) has duplicate frame indices for pattern {resolved_pat!r}: {dups}"
        )

    matched.sort(key=lambda pair: pair[0])
    indices = [idx for idx, _ in matched]
    invalid_low = [i for i in indices if i < 1]
    if invalid_low:
        raise ValueError(
            f"portal_bridge {side} ({seq_dir}, pattern={resolved_pat!r}) contains invalid frame index < 1: "
            f"{invalid_low[:5]} (first_index={indices[0]}, last_index={indices[-1]}). "
            f"Sequences must be contiguous starting from frame 1."
        )
    for expected_idx, actual_idx in enumerate(indices, start=1):
        if actual_idx != expected_idx:
            gap_end = actual_idx - 1
            gap_desc = str(expected_idx) if expected_idx == gap_end else f"{expected_idx}..{gap_end}"
            later_preview = [i for i in indices if i > gap_end][:5]
            raise ValueError(
                f"portal_bridge {side} ({seq_dir}, pattern={resolved_pat!r}) has missing frame(s): [{gap_desc}] "
                f"(first mismatch expected={expected_idx}, actual={actual_idx}; subsequent indices: {later_preview}). "
                f"Sequences must be contiguous starting from frame 1."
            )

    frames = [p for _, p in matched]

    exp_count: int | None = None
    exp_source: str | None = None
    if expected_frames is not None:
        if isinstance(expected_frames, bool) or not isinstance(expected_frames, int) or expected_frames < 1:
            raise ValueError(f"portal_bridge {side} expected_frames must be an integer >= 1 (got {expected_frames!r})")
        exp_count = expected_frames
        exp_source = "explicit_arg"
    else:
        exp_count, exp_source, _ = _read_manifest_expectation(seq_dir, resolved_pat)

    tail_verified = False
    if exp_count is not None:
        if len(frames) != exp_count:
            if len(frames) < exp_count:
                tail_start = len(frames) + 1
                tail_desc = str(tail_start) if tail_start == exp_count else f"{tail_start}..{exp_count}"
                raise ValueError(
                    f"portal_bridge {side} ({seq_dir}, pattern={resolved_pat!r}) is missing tail frame(s) [{tail_desc}]: "
                    f"found {len(frames)} frame(s) vs expected {exp_count} (source={exp_source})."
                )
            raise ValueError(
                f"portal_bridge {side} ({seq_dir}, pattern={resolved_pat!r}) frame count mismatch: "
                f"found {len(frames)} frame(s) vs expected {exp_count} (source={exp_source})."
            )
        if indices[0] != 1 or indices[-1] != exp_count:
            raise ValueError(
                f"portal_bridge {side} ({seq_dir}, pattern={resolved_pat!r}) index range "
                f"[{indices[0]}, {indices[-1]}] does not match expected 1-based range [1, {exp_count}] "
                f"(source={exp_source})."
            )
        tail_verified = True

    meta = {
        "dir": str(seq_dir),
        "pattern": resolved_pat,
        "frame_count": len(frames),
        "first_index": indices[0],
        "last_index": indices[-1],
        "tail_completeness_verified": tail_verified,
        "expected_frame_count": exp_count,
        "expected_count_source": exp_source,
    }
    return frames, resolved_pat, meta


def _load_resized_rgb(path: Path, width: int, height: int, side: str = "input") -> np.ndarray:
    try:
        with Image.open(path) as raw_im:
            raw_im.load()
            im = raw_im.convert("RGB")
            if im.size != (width, height):
                im = im.resize((width, height), Image.Resampling.LANCZOS)
            return np.asarray(im, dtype=np.float32)
    except Exception as exc:
        raise ValueError(f"portal_bridge {side} corrupt or unreadable image: {path} ({exc})") from exc


def _zoom_crop_rgb(arr: np.ndarray, zoom_factor: float, width: int, height: int) -> np.ndarray:
    if abs(zoom_factor - 1.0) <= 1e-4:
        return arr
    cw = max(16, int(round(width / max(1.0, zoom_factor))))
    ch = max(16, int(round(height / max(1.0, zoom_factor))))
    x0 = max(0, (width - cw) // 2)
    y0 = max(0, (height - ch) // 2)
    im = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB").crop((x0, y0, x0 + cw, y0 + ch))
    return np.asarray(im.resize((width, height), Image.Resampling.LANCZOS), dtype=np.float32)


def build_portal_bridge(
    dir_a: Path,
    dir_b: Path,
    out_dir: Path,
    direction: str = "3d_to_software",
    handoff_frames: int = 12,
    width: int = 1920,
    height: int = 1080,
    pat_a: str | None = None,
    pat_b: str | None = None,
    expected_frames_a: int | None = None,
    expected_frames_b: int | None = None,
) -> dict:
    """Build a continuous portal-handoff sequence combining sequence A and sequence B."""
    frames_a, resolved_pat_a, val_a = _discover_and_validate_sequence(
        Path(dir_a), pat_a, side="dir_a", direction=direction, expected_frames=expected_frames_a,
    )
    frames_b, resolved_pat_b, val_b = _discover_and_validate_sequence(
        Path(dir_b), pat_b, side="dir_b", direction=direction, expected_frames=expected_frames_b,
    )
    seq1, seq2 = frames_a, frames_b
    if len(seq1) < 2 or len(seq2) < 2:
        raise ValueError(
            f"portal_bridge requires at least 2 frames in both dir_a and dir_b "
            f"(got dir_a={len(seq1)}, dir_b={len(seq2)})"
        )

    hf = max(2, min(int(handoff_frames), len(seq1), len(seq2)))
    lead_a = seq1[:-hf]
    blend_a = seq1[-hf:]
    blend_b = seq2[:hf]
    tail_b = seq2[hf:]

    out_path = Path(out_dir)
    out_resolved = out_path.resolve()
    if out_resolved == Path(dir_a).resolve() or out_resolved == Path(dir_b).resolve():
        raise ValueError(f"portal_bridge out_dir must differ from input directories: {out_path}")
    out_path.mkdir(parents=True, exist_ok=True)
    stage_dir = Path(tempfile.mkdtemp(prefix=".portal_stage_", dir=str(out_path)))
    out_idx = 0
    keep_stage_for_backup = False

    try:
        def _emit_img(rgb_arr: np.ndarray) -> None:
            nonlocal out_idx
            out_idx += 1
            out_f = stage_dir / f"frame_{out_idx:04d}.png"
            Image.fromarray(np.clip(np.round(rgb_arr), 0, 255).astype(np.uint8), mode="RGB").save(out_f)

        for p in lead_a:
            _emit_img(_load_resized_rgb(p, width, height, side="dir_a"))

        for k in range(hf):
            u = (k + 0.5) / hf
            alpha = 0.5 - 0.5 * math.cos(math.pi * u)  # Smooth C1 feather cross-dissolve
            z_a = math.pow(1.06, u) if direction == "3d_to_software" else math.pow(0.94, u)
            z_b = math.pow(1.06, 1.0 - u) if direction == "software_to_3d" else 1.0
            img_a = _zoom_crop_rgb(_load_resized_rgb(blend_a[k], width, height, side="dir_a"), max(1.0, z_a), width, height)
            img_b = _zoom_crop_rgb(_load_resized_rgb(blend_b[k], width, height, side="dir_b"), max(1.0, z_b), width, height)
            blended = (1.0 - alpha) * img_a + alpha * img_b
            _emit_img(blended)

        for p in tail_b:
            _emit_img(_load_resized_rgb(p, width, height, side="dir_b"))

        manifest = {
            "schema_version": "3.5",
            "direction": direction,
            "handoff_frames": hf,
            "lead_frames": len(lead_a),
            "tail_frames": len(tail_b),
            "total_frames": out_idx,
            "resolution": [width, height],
            "pattern": "frame_%04d.png",
            "pat_a": resolved_pat_a,
            "pat_b": resolved_pat_b,
            "sequence_validation": {
                "dir_a": val_a,
                "dir_b": val_b,
            },
            "source_frame_map": {
                "dir_a_total_frames": len(frames_a),
                "dir_b_total_frames": len(frames_b),
                "dir_a_lead_range": [0, len(lead_a) - 1] if lead_a else None,
                "handoff_bridge_range": [len(lead_a), len(lead_a) + hf - 1],
                "dir_b_offset_in_bridge": len(lead_a),
                "dir_b_tail_start_local": hf,
            },
        }
        (stage_dir / "portal_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        # Verify full staged output before modifying out_path
        for idx in range(1, out_idx + 1):
            sf = stage_dir / f"frame_{idx:04d}.png"
            if not sf.is_file() or sf.stat().st_size <= 0:
                raise RuntimeError(f"Portal bridge staged frame missing/empty: {sf}")

        # Transactional 2-phase commit with full rollback so partial replacements never leave mixed old/new outputs
        backup_dir = stage_dir / "_backup"
        backup_dir.mkdir(exist_ok=True)
        new_names = [f"frame_{idx:04d}.png" for idx in range(1, out_idx + 1)] + ["portal_manifest.json"]
        stale_names = [
            existing.name
            for existing in out_path.iterdir()
            if existing.is_file()
            and (m := NUMBERED_FRAME_RE.match(existing.name))
            and int(m.group(1)) > out_idx
        ]
        affected_existing = [name for name in (*new_names, *stale_names) if (out_path / name).is_file()]

        moved_to_backup: list[str] = []
        placed_new: list[str] = []
        try:
            for name in affected_existing:
                os.replace(out_path / name, backup_dir / name)
                moved_to_backup.append(name)
            for name in new_names:
                os.replace(stage_dir / name, out_path / name)
                placed_new.append(name)
        except Exception as commit_err:
            rollback_errors: list[str] = []
            for name in reversed(placed_new):
                try:
                    dst = out_path / name
                    if dst.exists():
                        dst.unlink()
                except Exception as exc:
                    rollback_errors.append(f"unlink {name}: {exc}")
            for name in reversed(moved_to_backup):
                try:
                    src_bak = backup_dir / name
                    if src_bak.exists():
                        os.replace(src_bak, out_path / name)
                except Exception as exc:
                    rollback_errors.append(f"restore {name}: {exc}")
            if rollback_errors:
                preserved = out_path / ".portal_rollback_backup"
                if preserved.exists():
                    preserved = out_path / f".portal_rollback_backup_{os.getpid()}"
                try:
                    os.replace(backup_dir, preserved)
                    preserved_msg = str(preserved.resolve())
                except Exception:
                    keep_stage_for_backup = True
                    preserved_msg = str(backup_dir.resolve())
                raise RuntimeError(
                    f"Portal bridge commit failed ({commit_err}) and rollback hit error(s) ({'; '.join(rollback_errors)}). "
                    f"Backup preserved at: {preserved_msg}"
                ) from commit_err
            raise
    finally:
        if keep_stage_for_backup:
            for item in stage_dir.iterdir():
                if item.name == "_backup":
                    continue
                try:
                    if item.is_dir():
                        shutil.rmtree(item, ignore_errors=True)
                    else:
                        item.unlink()
                except Exception:
                    pass
        else:
            shutil.rmtree(stage_dir, ignore_errors=True)

    print(f"[portal-bridge] Built {out_idx} frames ({direction}, handoff={hf}f) -> {out_path}")
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser(description="Bridge 3D Hardware portal_dive & 2D/2.5D Software sequence seamlessly.")
    ap.add_argument("--dir-a", type=Path, required=True)
    ap.add_argument("--dir-b", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--direction", choices=["3d_to_software", "software_to_3d"], default="3d_to_software")
    ap.add_argument("--handoff-frames", type=int, default=12)
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--pat-a", type=str, default=None, help="Sequence A filename template (auto-resolved by direction when omitted)")
    ap.add_argument("--pat-b", type=str, default=None, help="Sequence B filename template (auto-resolved by direction when omitted)")
    ap.add_argument("--expected-frames-a", type=int, default=None, help="Expected total frames in dir_a for tail-completeness validation")
    ap.add_argument("--expected-frames-b", type=int, default=None, help="Expected total frames in dir_b for tail-completeness validation")
    args = ap.parse_args()
    build_portal_bridge(
        args.dir_a, args.dir_b, args.out,
        direction=args.direction, handoff_frames=args.handoff_frames,
        width=args.width, height=args.height, pat_a=args.pat_a, pat_b=args.pat_b,
        expected_frames_a=args.expected_frames_a, expected_frames_b=args.expected_frames_b,
    )


if __name__ == "__main__":
    main()
