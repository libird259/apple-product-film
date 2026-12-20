#!/usr/bin/env python3
"""Module 3 — Lossless Frame-Exact Timeline Assembler & Post-Mux Verification (v3.1).

Supports ALL 3 shot sources on one shared 60/1 fps frame map:
  - `cycles_scene` (`hardware_macro` / `dual_device_studio`): `renders/<id>__default/display/display_%04d.png`
  - `web_capture` / `native_capture`: `ui_captures/<id>/frame_%04d.png`
  - Overlays: `behind_subject_title` (32-bit Cryptomatte), `standalone_bento`, `foreground_overlay` (over ANY plate shot!)

Publishes:
  - `edit/edit_frame_map.json`
  - `edit/<master_id>_clean_plate.mp4` (title-free clean plate whenever foreground/behind overlays are used, ready for Workbench & JianYing!)
  - `mp4/<master_id>_master.mp4` (Full Mix or Passthrough)
  - `mp4/<master_id>_foley_only.mp4` (Foley-only stem, bit-identical video via `-c:v copy`)

Transition support (v3.5.8):
  Clips may declare `"transition_in": {"kind": <str>, "frames": <int>}` to replace the hard cut at
  their leading edge with a soft transition rendered by ffmpeg xfade.  Supported kinds:
    - "dissolve"   — standard cross-dissolve (xfade=transition=dissolve)
    - "fade"       — direct crossfade (xfade=transition=fade)
    - "fade_black" — outgoing fades to black, incoming fades from black (xfade=transition=fadeblack)
    - "fade_white" — same via white (xfade=transition=fadewhite)
  Transitions are strictly pairwise: each clip's `in_overlap + out_overlap <= clip_duration`, so
  overlapping transitions spanning 3+ clips simultaneously are rejected cleanly rather than losing
  per-frame source attribution.  The frame map always records exact output edit frames
  0 .. total_frames - 1, including overlap annotations and any `tail_hold_frames` cloned tail frames.
"""
from __future__ import annotations
from pathlib import Path
import argparse
import hashlib
import json
import math
import subprocess
import sys
import wave
import numpy as np

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import detect_toolchain  # noqa: E402
import mix_audio  # noqa: E402


def check_frame_clock(timestamps: list[int | None], time_base: str, fps: int) -> dict:
    """Check presentation order on the target grid, allowing time-base rounding."""
    evidence = {
        "frame_count": len(timestamps),
        "time_base": time_base,
        "confirmed": False,
        "error": None,
        "frame": None,
    }
    num, den = map(int, time_base.split("/"))
    tick = num * fps
    if not timestamps or tick <= 0 or den <= 0:
        evidence["error"] = "Missing presentation timestamps or invalid time base"
        return evidence
    low = high = 0
    previous = None
    for i, pts in enumerate(timestamps):
        if not isinstance(pts, int) or (previous is not None and pts <= previous):
            evidence.update(error="Missing or non-increasing presentation timestamp", frame=i)
            return evidence
        # Quantizing a uniform timeline to integer ticks can spread the rounding
        # residuals by less than one tick. Checking their span also catches drift.
        residual = (pts - timestamps[0]) * tick - i * den
        low, high = min(low, residual), max(high, residual)
        if high - low >= tick:
            evidence.update(error=f"Presentation timestamp off the {fps} fps grid", frame=i)
            return evidence
        previous = pts
    evidence["confirmed"] = len(timestamps) > 1
    return evidence


def ffprobe_streams(ffprobe: str, mp4_path: Path, *, check_fps: int | None = None) -> dict:
    entries = "stream=index,codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,time_base,nb_read_frames,pix_fmt,color_space,color_primaries,color_transfer,color_range,sample_rate,channels,duration:format=duration,size"
    if check_fps is not None:
        entries += ":frame=stream_index,pts"
    cmd = [
        ffprobe, "-v", "error", "-count_frames",
        "-show_entries",
        entries,
        "-of", "json", str(mp4_path),
    ]
    data = json.loads(subprocess.check_output(cmd, text=True, encoding="utf-8"))
    v = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    a = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), {})
    fmt = data.get("format", {})
    result = {
        "file": str(mp4_path),
        "size_mb": round(int(fmt.get("size", 0)) / (1024 * 1024), 3),
        "format_duration_sec": round(float(fmt.get("duration", 0.0)), 4),
        "video": {
            "codec": v.get("codec_name"),
            "width": int(v.get("width", 0)),
            "height": int(v.get("height", 0)),
            "r_frame_rate": v.get("r_frame_rate"),
            "avg_frame_rate": v.get("avg_frame_rate"),
            "nb_read_frames": int(v.get("nb_read_frames", 0)),
            "pix_fmt": v.get("pix_fmt"),
            "color_space": v.get("color_space"),
            "color_primaries": v.get("color_primaries"),
            "color_transfer": v.get("color_transfer"),
            "color_range": v.get("color_range"),
            "duration_sec": round(float(v.get("duration", 0.0)), 4),
        },
        "audio": {
            "codec": a.get("codec_name"),
            "sample_rate": int(a.get("sample_rate", 0)),
            "channels": int(a.get("channels", 0)),
            "duration_sec": round(float(a.get("duration", 0.0)), 4),
        } if a else None,
    }
    if check_fps is not None:
        pts = [f.get("pts") for f in data.get("frames", []) if f.get("stream_index") == v.get("index")]
        clock = check_frame_clock(pts, v.get("time_base", "0/1"), check_fps)
        if len(pts) != result["video"]["nb_read_frames"]:
            clock.update(confirmed=False, error="Presentation timestamp count differs from decoded frame count")
        result["video"]["frame_clock"] = clock
    return result


def resolve_shot_plate(plan: dict, out_dir: Path, shot_id: str) -> tuple[Path, str]:
    """Return (sequence_dir, printf_pattern) for any shot kind (cycles_scene / web_capture / native_capture)."""
    shot = next((s for s in plan.get("shots", []) if s["id"] == shot_id), None)
    if not shot:
        raise KeyError(f"Shot '{shot_id}' not found in edit-plan.json")
    rel_dir = shot.get("plate_rel_dir")
    pattern = shot.get("plate_pattern")
    if rel_dir and pattern:
        return out_dir / rel_dir, pattern
    if shot.get("is_3d", shot.get("kind") in ("cycles_scene", "hardware_macro", "dual_device_studio")):
        return out_dir / "renders" / f"{shot_id}__default" / "display", "display_%04d.png"
    return out_dir / "ui_captures" / shot_id, "frame_%04d.png"


def build_frame_map(plan: dict) -> dict:
    ed = plan["edit"]
    fps = int(plan["fps"])
    spf = int(plan["audio_samples_per_frame"])
    ov_by_id = {o["id"]: o for o in plan.get("overlays", [])}

    clip_durs = [int(cl["src_range"][1]) - int(cl["src_range"][0]) for cl in ed["clips"]]
    specs = validate_pairwise_transitions(ed["clips"], clip_durs)

    # Emit one row per output edit frame (0 .. total_frames - 1), accounting for xfade overlaps and tail_hold_frames.
    edit_cursor = 0
    rows_by_ef: dict[int, dict] = {}
    for cl, (_, overlap) in zip(ed["clips"], specs):
        s0, s1 = cl["src_range"]
        dur = s1 - s0
        trans = cl.get("transition_in")
        edit_cursor = max(0, edit_cursor - overlap)
        e0 = edit_cursor
        plate_shot = None
        if cl["source_kind"] == "overlay":
            plate_shot = ov_by_id[cl["source_id"]].get("plate_shot_id")
        for offset in range(dur):
            ef = e0 + offset
            slf = s0 + offset
            row = {
                "edit_frame": ef,
                "time_sec": round(ef / fps, 6),
                "audio_sample": ef * spf,
                "clip_id": cl["clip_id"],
                "source_kind": cl["source_kind"],
                "source_id": cl["source_id"],
                "plate_shot_id": plate_shot,
                "source_local_frame": slf,
                "blender_frame": slf + 1,
            }
            if offset < overlap:
                row["transition_in"] = {"kind": trans.get("kind", "dissolve").strip(), "frames": overlap}
                prev_row = rows_by_ef.get(ef)
                if prev_row is not None:
                    row["outgoing_clip_id"] = prev_row["clip_id"]
                    row["outgoing_source_local_frame"] = prev_row["source_local_frame"]
            rows_by_ef[ef] = row
        edit_cursor = e0 + dur

    tail_hold = int(ed.get("tail_hold_frames", 0))
    if tail_hold > 0 and edit_cursor > 0 and (edit_cursor - 1) in rows_by_ef:
        last_row = rows_by_ef[edit_cursor - 1]
        for h_i in range(tail_hold):
            ef = edit_cursor + h_i
            held = {k: v for k, v in last_row.items() if k not in ("transition_in", "outgoing_clip_id", "outgoing_source_local_frame")}
            held["edit_frame"] = ef
            held["time_sec"] = round(ef / fps, 6)
            held["audio_sample"] = ef * spf
            held["tail_hold"] = True
            rows_by_ef[ef] = held

    rows = [rows_by_ef[ef] for ef in sorted(rows_by_ef)]

    return {
        "schema_version": plan.get("schema_version", "3.1"),
        "master_id": ed["master_id"],
        "fps": fps,
        "audio_sample_rate": int(plan["audio_sample_rate"]),
        "audio_samples_per_frame": spf,
        "total_frames": len(rows),
        "total_duration_sec": round(len(rows) / fps, 6),
        "total_audio_samples": len(rows) * spf,
        "clips": ed["clips"],
        "mapped_cues": ed["audio"]["foley_cues"],
        "mapped_duck_windows": ed["audio"]["bgm"]["duck_windows"],
        "frames": rows,
    }


def write_frame_map(plan: dict, out_dir: Path) -> Path:
    payload = build_frame_map(plan)
    edit_dir = out_dir / "edit"
    edit_dir.mkdir(parents=True, exist_ok=True)
    map_path = edit_dir / "edit_frame_map.json"
    map_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return map_path


def _assert_seq_exists(seq_dir: Path, pattern_fmt: str, start_num: int, count: int) -> None:
    missing = [i for i in range(start_num, start_num + count) if not (seq_dir / (pattern_fmt % i)).exists()]
    if missing:
        raise FileNotFoundError(f"Missing {len(missing)} frames in {seq_dir} (first missing: {pattern_fmt % missing[0]})")


def _collect_3d_plate_render_sig(plan: dict, out_dir: Path, shot_id: str, s0: int, s1: int) -> dict | None:
    """Summarize actual rendered 3D outputs/metadata on disk so higher-sample/color updates invalidate video cache."""
    shot = next((s for s in plan.get("shots", []) if s.get("id") == shot_id), None)
    if not shot or not shot.get("is_3d", shot.get("kind") in ("cycles_scene", "hardware_macro", "dual_device_studio")):
        return None
    plate_dir, plate_pat = resolve_shot_plate(plan, out_dir, shot_id)
    render_root = plate_dir.parent if plate_dir.name == "display" else (out_dir / "renders" / f"{shot_id}__default")
    if not render_root.exists():
        return None

    metrics_sig = None
    metrics_p = render_root / "render_metrics.json"
    if metrics_p.exists():
        try:
            m = json.loads(metrics_p.read_text(encoding="utf-8"))
            metrics_sig = {
                "cache_key": m.get("cache_key"),
                "samples": m.get("samples"),
                "res_scale": m.get("res_scale"),
            }
        except Exception:
            metrics_sig = {"error": True}

    frame_sigs = []
    for bf in range(int(s0) + 1, int(s1) + 1):
        meta_p = render_root / "frames" / f"frame_{bf:04d}.meta.json"
        disp_rel = (plate_pat % bf) if "%" in plate_pat else plate_pat
        disp_p = plate_dir / disp_rel
        meta_sig = None
        if meta_p.exists():
            try:
                fm = json.loads(meta_p.read_text(encoding="utf-8"))
                meta_sig = {
                    "cache_key": fm.get("cache_key"),
                    "samples": fm.get("samples"),
                    "res_scale": fm.get("res_scale"),
                }
            except Exception:
                meta_sig = {"error": True}
        disp_sha = hashlib.sha256(disp_p.read_bytes()).hexdigest()[:16] if disp_p.is_file() else None
        frame_sigs.append({"bf": bf, "meta": meta_sig, "display_sha256_16": disp_sha})
    return {"metrics": metrics_sig, "frames": frame_sigs}


def _collect_seq_frames_sig(seq_dir: Path | None, pat: str, s0: int, s1: int) -> list[dict] | None:
    """Hash actual rendered overlay/matte PNG frame bytes on disk so in-place edits invalidate cache."""
    if seq_dir is None or not seq_dir.exists():
        return None
    out = []
    for bf in range(int(s0) + 1, int(s1) + 1):
        rel = (pat % bf) if "%" in pat else pat
        fp = seq_dir / rel
        f_sha = hashlib.sha256(fp.read_bytes()).hexdigest()[:16] if fp.is_file() else None
        out.append({"bf": bf, "sha256_16": f_sha})
    return out


def video_clips_cache_key(plan: dict, clean_plate: bool = False, out_dir: Path | None = None) -> str:
    ed = plan["edit"]
    shot_by_id = {s["id"]: s for s in plan.get("shots", [])}
    ov_by_id = {o["id"]: o for o in plan.get("overlays", [])}
    clip_sigs = []
    for cl in ed["clips"]:
        sig = dict(cl)
        s0, s1 = cl["src_range"]
        if cl.get("source_kind") == "shot" and out_dir is not None:
            shot_obj = shot_by_id.get(cl["source_id"], {})
            rsig = _collect_3d_plate_render_sig(plan, out_dir, cl["source_id"], s0, s1)
            if rsig is not None:
                sig["plate_render_sig"] = rsig
            if shot_obj.get("kind") == "native_capture" and shot_obj.get("source_video_rel") and shot_obj.get("plate_rel_dir"):
                cap_mp = out_dir / shot_obj["plate_rel_dir"] / "capture_manifest.json"
                if cap_mp.is_file():
                    try:
                        cm = json.loads(cap_mp.read_text(encoding="utf-8"))
                        cm_aud = cm.get("source_audit") if isinstance(cm.get("source_audit"), dict) else {}
                        sig["native_capture_manifest_sig"] = {
                            "sequence_sha256": cm.get("sequence_sha256"),
                            "audit_revision": cm_aud.get("audit_revision"),
                            "selected_video_stream_index": cm_aud.get("selected_video_stream_index"),
                        }
                    except Exception:
                        sig["native_capture_manifest_sig"] = {"error": True}
        elif cl.get("source_kind") == "overlay":
            ov = ov_by_id.get(cl["source_id"], {})
            plate_sid = ov.get("plate_shot_id")
            skip_overlay_for_clean_plate = bool(clean_plate and plate_sid)
            if skip_overlay_for_clean_plate:
                sig["source_cache_key"] = None
            sig["plate_shot_id"] = plate_sid
            sig["plate_shot_cache_key"] = shot_by_id.get(plate_sid, {}).get("cache_key") if plate_sid else None
            sig["matte_cache_key"] = None if skip_overlay_for_clean_plate else ov.get("matte_cache_key")
            sig["overlay_kind"] = ov.get("kind")
            sig["background_color"] = ov.get("background_color")
            sig["overlay_rel_dir"] = ov.get("overlay_rel_dir")
            sig["matte_rel_dir"] = ov.get("matte_rel_dir")
            sig["front_overlay_rel_dir"] = ov.get("front_overlay_rel_dir")
            if out_dir is not None and not skip_overlay_for_clean_plate:
                if ov.get("overlay_rel_dir"):
                    sig["overlay_frames_sig"] = _collect_seq_frames_sig(
                        out_dir / ov["overlay_rel_dir"], "frame_%04d.png", s0, s1
                    )
                if ov.get("matte_rel_dir") and ov.get("kind") in ("behind_subject_title", "spatial_weave"):
                    sig["matte_frames_sig"] = _collect_seq_frames_sig(
                        out_dir / ov["matte_rel_dir"], "matte_%04d.png", s0, s1
                    )
                if ov.get("front_overlay_rel_dir") and ov.get("kind") == "spatial_weave":
                    sig["front_overlay_frames_sig"] = _collect_seq_frames_sig(
                        out_dir / ov["front_overlay_rel_dir"], "frame_%04d.png", s0, s1
                    )
            if out_dir is not None and plate_sid:
                rsig = _collect_3d_plate_render_sig(plan, out_dir, plate_sid, s0, s1)
                if rsig is not None:
                    sig["plate_render_sig"] = rsig
        clip_sigs.append(sig)
    payload = {
        "clips": clip_sigs,
        "tail_hold_frames": int(ed.get("tail_hold_frames", 0)),
        "total_frames": int(ed["total_frames"]),
        "fps": int(plan["fps"]),
        "resolution": plan["resolution"],
        "color_chain": "rgb_to_bt709_tv_vui4_v2",
        "clean_plate": clean_plate,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


XFADE_KIND_MAP = {
    "dissolve":   "dissolve",
    "fade":       "fade",
    "fade_black": "fadeblack",
    "fade_white": "fadewhite",
}


def validate_pairwise_transitions(
    clips: list[dict],
    clip_durs: list[int],
) -> list[tuple[str | None, int]]:
    """Enforce strictly pairwise transitions (in_overlap + out_overlap <= clip_duration)."""
    if not clips:
        return []
    if len(clips) != len(clip_durs):
        raise ValueError("clips and clip_durs must have identical length")
    first_cid = str(clips[0].get("clip_id", 0))
    if clips[0].get("transition_in") is not None:
        raise ValueError(f"Edit clip '{first_cid}' is the first clip and cannot declare transition_in")

    specs: list[tuple[str | None, int]] = [(None, 0)]
    prev_cid = first_cid
    prev_clip_dur = int(clip_durs[0])
    prev_in_overlap = 0

    for orig_ci in range(1, len(clips)):
        cl = clips[orig_ci]
        cid = str(cl.get("clip_id", orig_ci))
        curr_dur = int(clip_durs[orig_ci])
        trans = cl.get("transition_in")
        if trans is None:
            specs.append((None, 0))
            prev_cid = cid
            prev_clip_dur = curr_dur
            prev_in_overlap = 0
            continue
        if not isinstance(trans, dict):
            raise ValueError(f"Edit clip '{cid}' transition_in must be an object")
        kind = str(trans.get("kind", "dissolve")).strip()
        if kind not in XFADE_KIND_MAP:
            raise ValueError(f"Edit clip '{cid}' has unsupported transition_in.kind {kind!r}")
        xf = XFADE_KIND_MAP[kind]
        raw_overlap = trans.get("frames", 6)
        if isinstance(raw_overlap, bool) or not isinstance(raw_overlap, int) or raw_overlap < 1:
            raise ValueError(f"Edit clip '{cid}' transition_in.frames must be an integer >= 1 (got {raw_overlap!r})")
        overlap_fr = int(raw_overlap)
        if prev_in_overlap + overlap_fr > prev_clip_dur:
            raise ValueError(
                f"Edit clip '{prev_cid}' cannot absorb overlapping transitions "
                f"(in={prev_in_overlap} + out={overlap_fr} = {prev_in_overlap + overlap_fr} > duration={prev_clip_dur}); "
                f"only pairwise transitions are supported"
            )
        if overlap_fr > curr_dur:
            raise ValueError(f"Edit clip '{cid}' transition_in.frames ({overlap_fr}) exceeds clip duration ({curr_dur})")
        specs.append((xf, overlap_fr))
        prev_cid = cid
        prev_clip_dur = curr_dur
        prev_in_overlap = overlap_fr

    return specs


def build_transition_chain(
    clips: list[dict],
    concat_labels: list[str],
    clip_durs: list[int],
    fps: int,
) -> tuple[list[str], list[str], list[int]]:
    """Build FFmpeg xfade fragments aligned by original clip index without mutating clips."""
    if not clips:
        return [], [], []
    if len(clips) != len(concat_labels) or len(clips) != len(clip_durs):
        raise ValueError("clips, concat_labels, and clip_durs must have identical length")
    specs = validate_pairwise_transitions(clips, clip_durs)

    working_labels: list[str] = [concat_labels[0]]
    working_durs: list[int] = [int(clip_durs[0])]
    xfade_parts: list[str] = []

    for orig_ci in range(1, len(clips)):
        xf, overlap_fr = specs[orig_ci]
        curr_lbl = concat_labels[orig_ci]
        curr_dur = int(clip_durs[orig_ci])
        if xf is None:
            working_labels.append(curr_lbl)
            working_durs.append(curr_dur)
            continue

        prev_dur = working_durs[-1]
        prev_lbl = working_labels[-1].strip("[]")
        curr_name = curr_lbl.strip("[]")
        merged = f"xf{orig_ci}"
        merged_dur = prev_dur + curr_dur - overlap_fr
        offset_fr = prev_dur - overlap_fr
        offset_sec = offset_fr / fps

        xfade_parts.append(
            f"[{prev_lbl}][{curr_name}]xfade=transition={xf}"
            f":duration={overlap_fr / fps:.6f}:offset={offset_sec:.6f},"
            f"settb=1/{fps},trim=start_frame=0:end_frame={merged_dur},setpts=PTS-STARTPTS[{merged}]"
        )
        working_labels[-1] = f"[{merged}]"
        working_durs[-1] = merged_dur

    return xfade_parts, working_labels, working_durs


def assemble_video_master(plan: dict, out_dir: Path, ffmpeg: str, clean_plate: bool = False) -> Path:
    """Single-generation lossless-source -> BT.709 H.264 video-only master MP4 (cached by video clips).

    When `clean_plate=True`, overlays that have an underlying `plate_shot_id` output ONLY their clean
    plate video so Workbench & JianYing users can edit/move/replace title layers freely!
    """
    ed = plan["edit"]
    fps = int(plan["fps"])
    w, h = int(plan["resolution"][0]), int(plan["resolution"][1])
    ov_by_id = {o["id"]: o for o in plan.get("overlays", [])}

    edit_dir = out_dir / "edit"
    edit_dir.mkdir(parents=True, exist_ok=True)
    stem_name = f"{ed['master_id']}_clean_plate" if clean_plate else f"{ed['master_id']}_video_only"
    vid_only = edit_dir / f"{stem_name}.mp4"
    vkey = video_clips_cache_key(plan, clean_plate=clean_plate, out_dir=out_dir)
    vkey_file = edit_dir / f"{stem_name}.cache_key"
    if vid_only.exists() and vkey_file.exists() and vkey_file.read_text(encoding="utf-8").strip() == vkey:
        print(f"[assemble] Video cache HIT ({vkey}): copying existing video stream untouched -> {vid_only}")
        return vid_only

    cmd = [ffmpeg, "-y", "-v", "error"]
    filter_parts = []
    concat_labels = []
    clip_durs: list[int] = []   # frame count per built vclip, used for xfade offset calculation
    in_idx = 0

    for ci, cl in enumerate(ed["clips"]):
        s0, s1 = cl["src_range"]
        dur = s1 - s0
        start_num = s0 + 1
        skind = cl["source_kind"]
        sid = cl["source_id"]
        out_lbl = f"vclip{ci}"

        if skind == "shot":
            seq_dir, pat = resolve_shot_plate(plan, out_dir, sid)
            _assert_seq_exists(seq_dir, pat, start_num, dur)
            cmd.extend([
                "-framerate", str(fps), "-start_number", str(start_num),
                "-i", str(seq_dir / pat),
            ])
            filter_parts.append(
                f"[{in_idx}:v]trim=start_frame=0:end_frame={dur},setpts=PTS-STARTPTS,format=rgb24,scale={w}:{h}:flags=lanczos,settb=1/{fps}[{out_lbl}]"
            )
            in_idx += 1

        elif skind == "overlay":
            ov = ov_by_id[sid]
            ov_dir = out_dir / ov["overlay_rel_dir"]

            if clean_plate and ov.get("plate_shot_id"):
                # Clean-plate mode: output raw plate without baked title/summary overlay
                plate_dir, plate_pat = resolve_shot_plate(plan, out_dir, ov["plate_shot_id"])
                _assert_seq_exists(plate_dir, plate_pat, start_num, dur)
                cmd.extend(["-framerate", str(fps), "-start_number", str(start_num), "-i", str(plate_dir / plate_pat)])
                filter_parts.append(
                    f"[{in_idx}:v]trim=start_frame=0:end_frame={dur},setpts=PTS-STARTPTS,format=rgb24,scale={w}:{h}:flags=lanczos,settb=1/{fps}[{out_lbl}]"
                )
                in_idx += 1
            elif ov["kind"] == "standalone_bento":
                _assert_seq_exists(ov_dir, "frame_%04d.png", start_num, dur)
                bg_hex = ov.get("background_color", "#07090E").lstrip("#")
                bg_r, bg_g, bg_b = int(bg_hex[0:2], 16), int(bg_hex[2:4], 16), int(bg_hex[4:6], 16)
                bg_dur = (dur + 2) / fps
                cmd.extend(["-f", "lavfi", "-i", f"color=c=0x{bg_r:02x}{bg_g:02x}{bg_b:02x}:s={w}x{h}:r={fps}:d={bg_dur:.4f}"])
                idx_bg = in_idx
                in_idx += 1
                cmd.extend([
                    "-framerate", str(fps), "-start_number", str(start_num),
                    "-i", str(ov_dir / "frame_%04d.png"),
                ])
                idx_ov = in_idx
                in_idx += 1
                filter_parts.append(
                    f"[{idx_bg}:v]format=rgba,geq="
                    f"r='clip(r(X,Y)+10*exp(-((X-W*0.30)*(X-W*0.30)+(Y-H*0.25)*(Y-H*0.25))/(2*520*520)),0,255)':"
                    f"g='clip(g(X,Y)+13*exp(-((X-W*0.30)*(X-W*0.30)+(Y-H*0.25)*(Y-H*0.25))/(2*520*520)),0,255)':"
                    f"b='clip(b(X,Y)+20*exp(-((X-W*0.30)*(X-W*0.30)+(Y-H*0.25)*(Y-H*0.25))/(2*520*520)),0,255)':"
                    f"a='255',trim=start_frame=0:end_frame={dur},setpts=PTS-STARTPTS[bg{ci}];"
                    f"[{idx_ov}:v]trim=start_frame=0:end_frame={dur},setpts=PTS-STARTPTS,format=rgba[ov{ci}];"
                    f"[bg{ci}][ov{ci}]overlay=0:0:shortest=1:format=auto,format=rgb24,settb=1/{fps}[{out_lbl}]"
                )
            elif ov["kind"] == "behind_subject_title":
                _assert_seq_exists(ov_dir, "frame_%04d.png", start_num, dur)
                plate_dir, plate_pat = resolve_shot_plate(plan, out_dir, ov["plate_shot_id"])
                matte_dir = out_dir / ov["matte_rel_dir"]
                _assert_seq_exists(plate_dir, plate_pat, start_num, dur)
                _assert_seq_exists(matte_dir, "matte_%04d.png", start_num, dur)

                cmd.extend(["-framerate", str(fps), "-start_number", str(start_num), "-i", str(plate_dir / plate_pat)])
                idx_pl = in_idx
                in_idx += 1
                cmd.extend(["-framerate", str(fps), "-start_number", str(start_num), "-i", str(ov_dir / "frame_%04d.png")])
                idx_ov = in_idx
                in_idx += 1
                cmd.extend(["-framerate", str(fps), "-start_number", str(start_num), "-i", str(matte_dir / "matte_%04d.png")])
                idx_mt = in_idx
                in_idx += 1

                filter_parts.append(
                    f"[{idx_pl}:v]trim=start_frame=0:end_frame={dur},setpts=PTS-STARTPTS,format=rgba,split=2[plA{ci}][plB{ci}];"
                    f"[{idx_ov}:v]trim=start_frame=0:end_frame={dur},setpts=PTS-STARTPTS,format=rgba[ov{ci}];"
                    f"[{idx_mt}:v]trim=start_frame=0:end_frame={dur},setpts=PTS-STARTPTS,format=gray[mt{ci}];"
                    f"[plA{ci}][ov{ci}]overlay=0:0:format=auto[bgT{ci}];"
                    f"[plB{ci}][mt{ci}]alphamerge[fgS{ci}];"
                    f"[bgT{ci}][fgS{ci}]overlay=0:0:format=auto,format=rgb24,settb=1/{fps}[{out_lbl}]"
                )
            elif ov["kind"] == "spatial_weave":
                # 32-bit Cryptomatte back+front weave: back overlay behind foreground matte, front overlay above foreground subject!
                _assert_seq_exists(ov_dir, "frame_%04d.png", start_num, dur)
                plate_dir, plate_pat = resolve_shot_plate(plan, out_dir, ov["plate_shot_id"])
                matte_dir = out_dir / ov["matte_rel_dir"]
                front_dir = out_dir / ov["front_overlay_rel_dir"]
                _assert_seq_exists(plate_dir, plate_pat, start_num, dur)
                _assert_seq_exists(matte_dir, "matte_%04d.png", start_num, dur)
                _assert_seq_exists(front_dir, "frame_%04d.png", start_num, dur)

                cmd.extend(["-framerate", str(fps), "-start_number", str(start_num), "-i", str(plate_dir / plate_pat)])
                idx_pl = in_idx
                in_idx += 1
                cmd.extend(["-framerate", str(fps), "-start_number", str(start_num), "-i", str(ov_dir / "frame_%04d.png")])
                idx_ov = in_idx
                in_idx += 1
                cmd.extend(["-framerate", str(fps), "-start_number", str(start_num), "-i", str(matte_dir / "matte_%04d.png")])
                idx_mt = in_idx
                in_idx += 1
                cmd.extend(["-framerate", str(fps), "-start_number", str(start_num), "-i", str(front_dir / "frame_%04d.png")])
                idx_fr = in_idx
                in_idx += 1

                filter_parts.append(
                    f"[{idx_pl}:v]trim=start_frame=0:end_frame={dur},setpts=PTS-STARTPTS,format=rgba,split=2[plA{ci}][plB{ci}];"
                    f"[{idx_ov}:v]trim=start_frame=0:end_frame={dur},setpts=PTS-STARTPTS,format=rgba[ovB{ci}];"
                    f"[{idx_mt}:v]trim=start_frame=0:end_frame={dur},setpts=PTS-STARTPTS,format=gray[mt{ci}];"
                    f"[{idx_fr}:v]trim=start_frame=0:end_frame={dur},setpts=PTS-STARTPTS,format=rgba[ovF{ci}];"
                    f"[plA{ci}][ovB{ci}]overlay=0:0:format=auto[bgT{ci}];"
                    f"[plB{ci}][mt{ci}]alphamerge[fgS{ci}];"
                    f"[bgT{ci}][fgS{ci}]overlay=0:0:format=auto[midT{ci}];"
                    f"[midT{ci}][ovF{ci}]overlay=0:0:format=auto,format=rgb24,settb=1/{fps}[{out_lbl}]"
                )
            elif ov["kind"] == "foreground_overlay":
                _assert_seq_exists(ov_dir, "frame_%04d.png", start_num, dur)
                plate_dir, plate_pat = resolve_shot_plate(plan, out_dir, ov["plate_shot_id"])
                _assert_seq_exists(plate_dir, plate_pat, start_num, dur)

                cmd.extend(["-framerate", str(fps), "-start_number", str(start_num), "-i", str(plate_dir / plate_pat)])
                idx_pl = in_idx
                in_idx += 1
                cmd.extend(["-framerate", str(fps), "-start_number", str(start_num), "-i", str(ov_dir / "frame_%04d.png")])
                idx_ov = in_idx
                in_idx += 1

                filter_parts.append(
                    f"[{idx_pl}:v]trim=start_frame=0:end_frame={dur},setpts=PTS-STARTPTS,scale={w}:{h}:flags=lanczos,format=rgba[pl{ci}];"
                    f"[{idx_ov}:v]trim=start_frame=0:end_frame={dur},setpts=PTS-STARTPTS,scale={w}:{h}:flags=lanczos,format=rgba[ov{ci}];"
                    f"[pl{ci}][ov{ci}]overlay=0:0:shortest=1:format=auto,format=rgb24,settb=1/{fps}[{out_lbl}]"
                )
            else:
                raise ValueError(f"Unsupported overlay kind '{ov['kind']}'")
        else:
            raise ValueError(f"Unsupported clip source_kind '{skind}'")

        clip_durs.append(dur)
        concat_labels.append(f"[{out_lbl}]")

    xfade_parts, working_labels, _working_durs = build_transition_chain(
        ed["clips"], concat_labels, clip_durs, fps
    )

    all_filter_parts = filter_parts + xfade_parts

    # Optional tail freeze: clone the last frame to restore frames consumed by transitions,
    # then hard-trim to total_frames so floating-point xfade duration rounding never drifts
    # the output by even one frame.  Set edit.tail_hold_frames to the sum of all overlap
    # frame counts; the trim guarantees exactly total_frames regardless of rounding.
    hold = int(ed.get("tail_hold_frames", 0))
    total_frames = int(ed["total_frames"])
    if hold:
        # +headroom on the clone so the hard trim has frames to cut into;
        # trim guarantees exactly total_frames regardless of xfade rounding.
        tail_filter = (
            f"tpad=stop_mode=clone:stop={hold + 4},"
            f"trim=start_frame=0:end_frame={total_frames},setpts=PTS-STARTPTS,"
        )
    else:
        tail_filter = f"trim=start_frame=0:end_frame={total_frames},setpts=PTS-STARTPTS,"

    if len(working_labels) == 1:
        # Single segment after all xfades — no concat needed
        final_label = working_labels[0].strip("[]")
        fc = (
            ";".join(all_filter_parts)
            + f";[{final_label}]{tail_filter}scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
            + "setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709[vout]"
        )
    else:
        fc = (
            ";".join(all_filter_parts)
            + f";{''.join(working_labels)}concat=n={len(working_labels)}:v=1:a=0,"
            + f"{tail_filter}scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
            + "setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709[vout]"
        )

    tmp_vid = vid_only.with_suffix(".tmp.mp4")

    cmd.extend([
        "-filter_complex", fc,
        "-map", "[vout]",
        "-r", str(fps),
        "-c:v", "libx264",
        "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709:range=tv",
        "-preset", "slow" if not clean_plate else "medium",
        "-crf", "16", "-profile:v", "high", "-level:v", "4.2",
        "-pix_fmt", "yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        "-movflags", "+faststart",
        str(tmp_vid),
    ])
    tag = "clean plate" if clean_plate else "video master"
    print(f"[assemble] Encoding single-generation 60fps {tag} ({ed['total_frames']}f) from lossless source layers...")
    subprocess.run(cmd, check=True)
    tmp_vid.replace(vid_only)
    vkey_file.write_text(vkey, encoding="utf-8")
    return vid_only


def mux_mp4(ffmpeg: str, video_only: Path, wav_path: Path, out_mp4: Path, total_sec: float) -> None:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_mp4.with_suffix(".tmp.mp4")
    cmd = [
        ffmpeg, "-y", "-v", "error",
        "-i", str(video_only),
        "-i", str(wav_path),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-ac", "2",
        "-t", f"{total_sec:.6f}",
        "-movflags", "+faststart",
        str(tmp),
    ]
    subprocess.run(cmd, check=True)
    tmp.replace(out_mp4)


def decode_audio_mono(ffmpeg: str, media_path: Path, sr: int = 48000) -> np.ndarray:
    cmd = [ffmpeg, "-v", "error", "-i", str(media_path), "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    raw = subprocess.check_output(cmd)
    return np.frombuffer(raw, dtype=np.float32).astype(np.float64)


def verify_assembled_edit(plan: dict, out_dir: Path, master_mp4: Path, foley_mp4: Path) -> dict:
    tc = detect_toolchain.collect_report(include_blender=False, track=plan.get("track", "hybrid"))
    ffmpeg = tc["ffmpeg"]["executable"]
    ffprobe = tc["ffprobe"]
    ed = plan["edit"]
    sr = int(plan["audio_sample_rate"])
    fps = int(plan["fps"])
    expected_frames = int(ed["total_frames"])
    expected_sec = expected_frames / fps

    master_probe = ffprobe_streams(ffprobe, master_mp4, check_fps=fps)
    foley_probe = ffprobe_streams(ffprobe, foley_mp4, check_fps=fps)

    audio_dir = out_dir / "audio"
    stem_checks = {}
    for sname in ("stem_bgm.wav", "stem_foley.wav", "master_mix.wav"):
        sp = audio_dir / sname
        with wave.open(str(sp), "rb") as wf:
            nframes = wf.getnframes()
            wsr = wf.getframerate()
            nch = wf.getnchannels()
        stem_checks[sname] = {
            "sample_rate": wsr,
            "channels": nch,
            "samples": nframes,
            "duration_sec": round(nframes / wsr, 6),
            "matches_timeline": (nframes == int(ed["total_audio_samples"]) and wsr == sr),
        }

    foley_dec = decode_audio_mono(ffmpeg, foley_mp4, sr=sr)
    master_dec = decode_audio_mono(ffmpeg, master_mp4, sr=sr)

    def inspect_window(sig: np.ndarray, anchor_sec: float, pre_ms: float = 25.0, post_ms: float = 65.0) -> dict:
        i0 = max(0, int((anchor_sec - pre_ms / 1000.0) * sr))
        i1 = min(len(sig), int((anchor_sec + post_ms / 1000.0) * sr))
        seg = sig[i0:i1]
        if len(seg) == 0:
            return {"peak_sec": None, "onset_sec": None, "onset_delta_ms": 0.0}
        pk_val = float(np.max(np.abs(seg)))
        pk_i = i0 + int(np.argmax(np.abs(seg)))
        onset_i = i0 + int(np.argmax(np.abs(seg) >= 0.15 * pk_val)) if pk_val > 0 else i0
        return {
            "expected_anchor_sec": round(anchor_sec, 6),
            "decoded_onset_sec": round(onset_i / sr, 6),
            "decoded_peak_sec": round(pk_i / sr, 6),
            "onset_delta_ms": round((onset_i / sr - anchor_sec) * 1000.0, 2),
            "peak_delta_ms": round((pk_i / sr - anchor_sec) * 1000.0, 2),
            "peak_delta_frames": round((pk_i / sr - anchor_sec) * fps, 3),
            "peak_dbfs": round(20.0 * math.log10(max(pk_val, 1e-9)), 2),
        }

    def rms_db(sig: np.ndarray, t0: float, t1: float) -> float:
        s0, s1 = max(0, int(t0 * sr)), min(len(sig), int(t1 * sr))
        seg = sig[s0:s1]
        if len(seg) == 0:
            return -120.0
        return round(20.0 * math.log10(max(float(np.sqrt(np.mean(seg ** 2))), 1e-9)), 2)

    # Dynamic product-agnostic hero cue & duck verification (NO hardcoded fan cue IDs!)
    hero_cues = [
        c for c in ed["audio"].get("foley_cues", [])
        if c.get("end_source_local_frame") is None and float(c.get("gain_db", -20.0)) >= -6.0
    ]
    foley_sync_map = {}
    foley_sync_ok = True
    for cue in hero_cues:
        chk = inspect_window(foley_dec, float(cue["time_sec"]))
        foley_sync_map[cue["cue_id"]] = chk
        if abs(chk["onset_delta_ms"]) > 8.5:
            foley_sync_ok = False

    audible_idx = np.where(np.abs(foley_dec) >= 0.004)[0]
    last_audible_sec = round(float(audible_idx[-1]) / sr, 4) if len(audible_idx) else 0.0

    duck_checks = {}
    duck_ok = True
    for dw in ed["audio"].get("bgm", {}).get("duck_windows", []):
        anc = float(dw["anchor_time_sec"])
        pre_r = rms_db(master_dec, max(0.0, anc - 0.55), max(0.05, anc - 0.20))
        dip_r = rms_db(master_dec, max(0.0, anc - 0.10), max(0.02, anc - 0.01))
        rec_r = rms_db(master_dec, min(expected_sec, anc + 0.30), min(expected_sec, anc + 0.85))
        duck_checks[dw["id"]] = {
            "anchor_time_sec": anc,
            "pre_duck_rms_db": pre_r,
            "ducked_pocket_rms_db": dip_r,
            "recovered_rms_db": rec_r,
        }
        if float(dw.get("depth_db", 0.0)) <= -6.0 and not (dip_r < pre_r - 1.5):
            duck_ok = False

    master_loud = mix_audio.measure_loudness_ebur128(ffmpeg, master_mp4)
    foley_loud = mix_audio.measure_loudness_ebur128(ffmpeg, foley_mp4)

    def _vid_ok(pr: dict) -> bool:
        v = pr["video"]
        return (
            v["nb_read_frames"] == expected_frames
            and v["r_frame_rate"] == f"{fps}/1"
            and v["frame_clock"]["error"] is None
            and v["color_space"] == "bt709"
            and v["color_primaries"] == "bt709"
            and v["color_transfer"] == "bt709"
            and v["color_range"] == "tv"
        )

    report = {
        "schema_version": plan.get("schema_version", "3.1"),
        "expected_frames": expected_frames,
        "expected_duration_sec": round(expected_sec, 4),
        "master_mp4": {**master_probe, "loudness": master_loud, "decoded_audio_sec": round(len(master_dec) / sr, 4)},
        "foley_only_mp4": {**foley_probe, "loudness": foley_loud, "decoded_audio_sec": round(len(foley_dec) / sr, 4)},
        "wav_stems": stem_checks,
        "decoded_foley_sync": {
            "hero_cues": foley_sync_map,
            "last_audible_foley_sec": last_audible_sec,
        },
        "decoded_master_ducking": duck_checks,
        "checks": {
            "master_video_exact_cfr_bt709": _vid_ok(master_probe),
            "foley_video_exact_cfr_bt709": _vid_ok(foley_probe),
            "all_wav_stems_exact_zero_aligned_length": all(v["matches_timeline"] for v in stem_checks.values()),
            "all_hero_foley_within_half_frame": foley_sync_ok,
            "bgm_ducking_verified": duck_ok,
        },
    }

    ver_path = out_dir / "edit" / "edit_verification.json"
    ver_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[verify-edit] Wrote verification report -> {ver_path}")
    print(f"  checks = {report['checks']}")
    return report


def assemble_edit(plan: dict, out_dir: Path) -> dict:
    tc = detect_toolchain.collect_report(include_blender=False, track=plan.get("track", "hybrid"))
    ffmpeg = tc["ffmpeg"]["executable"]
    if not ffmpeg:
        raise RuntimeError("FFmpeg executable not found")
    ed = plan.get("edit")
    if not ed:
        raise ValueError("edit-plan.json has no 'edit' block")

    map_path = write_frame_map(plan, out_dir)
    print(f"[assemble] Wrote 1:1 source-to-edit frame map ({ed['total_frames']}f) -> {map_path}")

    vid_only = assemble_video_master(plan, out_dir, ffmpeg, clean_plate=False)
    # Also publish a clean-plate video whenever any clip uses an overlay with an underlying plate_shot_id
    ov_by_id = {o["id"]: o for o in plan.get("overlays", [])}
    has_plate_overlay = any(
        cl["source_kind"] == "overlay" and ov_by_id.get(cl["source_id"], {}).get("plate_shot_id")
        for cl in ed["clips"]
    )
    if has_plate_overlay:
        assemble_video_master(plan, out_dir, ffmpeg, clean_plate=True)

    audio_dir = out_dir / "audio"
    master_wav = audio_dir / "master_mix.wav"
    foley_wav = audio_dir / "stem_foley.wav"
    if not master_wav.exists() or not foley_wav.exists():
        raise FileNotFoundError("Missing mixed WAV stems in audio/; run `mix` before `assemble`.")

    total_sec = float(ed["total_duration_sec"])
    master_mp4 = out_dir / "mp4" / f"{ed['master_id']}_master.mp4"
    foley_mp4 = out_dir / "mp4" / f"{ed['master_id']}_foley_only.mp4"

    mux_mp4(ffmpeg, vid_only, master_wav, master_mp4, total_sec)
    mux_mp4(ffmpeg, vid_only, foley_wav, foley_mp4, total_sec)
    print(f"[assemble] Published Full Mix MP4  -> {master_mp4}")
    print(f"[assemble] Published Foley-Only MP4 -> {foley_mp4}")

    return verify_assembled_edit(plan, out_dir, master_mp4, foley_mp4)


def main() -> None:
    ap = argparse.ArgumentParser(description="Assemble Module 3 Master & Foley-only MP4s from edit-plan.json")
    ap.add_argument("--plan", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    assemble_edit(plan, args.out.resolve())


if __name__ == "__main__":
    main()
