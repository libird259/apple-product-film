#!/usr/bin/env python3
"""apple-product-film Toolchain & Track-Aware Capability Probe.

Supports track-aware probing (`--track software|hardware|hybrid`) so pure-software projects
NEVER require, probe, or launch Blender. Set `APF_DISABLE_BLENDER=1` to simulate a
Blender-free environment during testing.
"""
from __future__ import annotations
from pathlib import Path
import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys

FFMPEG_CODEC_LINE_RE = re.compile(r"^\s*([VAS][F\.][S\.][X\.][B\.][D\.])\s+([A-Za-z0-9_+-]+)(?:\s+.*)?$")


def find_blender() -> str | None:
    if os.environ.get("APF_DISABLE_BLENDER", "").strip().lower() in ("1", "true", "yes"):
        return None
    hit = shutil.which("blender")
    if hit:
        return hit
    for base in (Path("C:/Program Files/Blender Foundation"), Path("/Applications/Blender.app/Contents/MacOS")):
        if base.exists():
            found = sorted(base.rglob("blender.exe" if sys.platform == "win32" else "Blender"), reverse=True)
            if found:
                return str(found[0])
    return None


def find_chrome() -> str | None:
    if os.environ.get("CHROME_BIN") and Path(os.environ["CHROME_BIN"]).exists():
        return os.environ["CHROME_BIN"]
    for name in ("chrome", "google-chrome", "chromium"):
        hit = shutil.which(name)
        if hit:
            return hit
    for p in (
        Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
        Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
        Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"),
    ):
        if p.exists():
            return str(p)
    return None


def _find_winget_bin(exe_name: str) -> str | None:
    if sys.platform != "win32":
        return None
    local_app = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "Microsoft" / "WinGet"
    link = local_app / "Links" / exe_name
    if link.exists():
        return str(link)
    pkgs = local_app / "Packages"
    if pkgs.exists():
        hits = sorted(pkgs.rglob(exe_name), reverse=True)
        if hits:
            return str(hits[0])
    return None


def find_ffmpeg() -> str | None:
    if os.environ.get("FFMPEG_BIN") and Path(os.environ["FFMPEG_BIN"]).exists():
        return os.environ["FFMPEG_BIN"]
    hit = shutil.which("ffmpeg") or _find_winget_bin("ffmpeg.exe")
    if hit:
        return hit
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def find_ffprobe(ffmpeg_exe: str | None) -> str | None:
    if os.environ.get("FFPROBE_BIN") and Path(os.environ["FFPROBE_BIN"]).exists():
        return os.environ["FFPROBE_BIN"]
    hit = shutil.which("ffprobe") or _find_winget_bin("ffprobe.exe")
    if hit:
        return hit
    if ffmpeg_exe:
        sibling = Path(ffmpeg_exe).with_name("ffprobe.exe" if sys.platform == "win32" else "ffprobe")
        if sibling.exists():
            return str(sibling)
    return None


def probe_gpu_vram() -> dict:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return {"available": False, "gpus": []}
    try:
        out = subprocess.check_output(
            [smi, "--query-gpu=name,memory.total,memory.free,memory.used,driver_version", "--format=csv,noheader,nounits"],
            text=True, timeout=8,
        ).strip()
        gpus = []
        for line in out.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 5:
                gpus.append({
                    "name": parts[0],
                    "memory_total_mib": int(parts[1]),
                    "memory_free_mib": int(parts[2]),
                    "memory_used_mib": int(parts[3]),
                    "driver_version": parts[4],
                })
        return {"available": bool(gpus), "gpus": gpus}
    except Exception as exc:
        return {"available": False, "error": str(exc), "gpus": []}


def probe_blender_capabilities(blender_exe: str) -> dict:
    expr = (
        "import bpy, json; "
        "prefs=bpy.context.preferences.addons['cycles'].preferences; "
        "prefs.compute_device_type='OPTIX'; prefs.refresh_devices(); "
        "optix=[d.name for d in prefs.devices if d.type=='OPTIX']; "
        "cuda=[d.name for d in prefs.devices if d.type=='CUDA']; "
        "has_agx=False\n"
        "try:\n"
        "    bpy.context.scene.view_settings.view_transform='AgX'\n"
        "    has_agx=(bpy.context.scene.view_settings.view_transform=='AgX')\n"
        "except Exception:\n"
        "    has_agx=False\n"
        "print('__BLENDER_PROBE__' + json.dumps({"
        "'version': bpy.app.version_string, "
        "'version_tuple': list(bpy.app.version), "
        "'optix_devices': optix, "
        "'cuda_devices': cuda, "
        "'has_agx': has_agx, "
        "'has_compositor_node_tree': hasattr(bpy.context.scene, 'node_tree')"
        "}))"
    )
    try:
        out = subprocess.check_output(
            [blender_exe, "-b", "--factory-startup", "--python-expr", expr],
            text=True, stderr=subprocess.STDOUT, timeout=25,
        )
        for line in out.splitlines():
            if line.startswith("__BLENDER_PROBE__"):
                return json.loads(line[len("__BLENDER_PROBE__"):])
        return {"error": "Probe marker missing", "raw_tail": out[-400:]}
    except Exception as exc:
        return {"error": str(exc)}


def parse_ffmpeg_codec_list(output: str) -> dict[str, str]:
    """Parse exact codec/encoder/decoder names from FFmpeg `-encoders` / `-decoders` output."""
    codecs: dict[str, str] = {}
    for line in (output or "").splitlines():
        m = FFMPEG_CODEC_LINE_RE.match(line)
        if m:
            flags, name = m.group(1), m.group(2)
            codecs[name] = flags
    return codecs


def probe_ffmpeg_encoders(ffmpeg_exe: str) -> dict:
    errors: list[str] = []
    encoders: dict[str, str] = {}
    decoders: dict[str, str] = {}
    encoders_probed = False
    decoders_probed = False

    try:
        enc_out = subprocess.check_output(
            [ffmpeg_exe, "-hide_banner", "-encoders"], text=True, stderr=subprocess.STDOUT, timeout=10
        )
        encoders = parse_ffmpeg_codec_list(enc_out)
        encoders_probed = True
    except Exception as exc:
        errors.append(f"encoders probe failed: {exc}")

    try:
        dec_out = subprocess.check_output(
            [ffmpeg_exe, "-hide_banner", "-decoders"], text=True, stderr=subprocess.STDOUT, timeout=10
        )
        decoders = parse_ffmpeg_codec_list(dec_out)
        decoders_probed = True
    except Exception as exc:
        errors.append(f"decoders probe failed: {exc}")

    has_libx264 = "libx264" in encoders
    has_aac = "aac" in encoders
    has_exr_encode = "exr" in encoders
    has_exr_decode = "exr" in decoders
    has_exr = bool(has_exr_decode or has_exr_encode)

    def _cap_state(probed: bool, available: bool) -> str:
        if not probed:
            return "probe_failed"
        return "available" if available else "unavailable"

    if encoders_probed and decoders_probed:
        status = "available"
    elif not encoders_probed and not decoders_probed:
        status = "probe_failed"
    else:
        status = "partial"

    out: dict = {
        "status": status,
        "encoders_probed": encoders_probed,
        "decoders_probed": decoders_probed,
        "has_libx264": has_libx264,
        "has_aac": has_aac,
        "has_exr_encode": has_exr_encode,
        "has_exr_decode": has_exr_decode,
        "has_exr": has_exr,
        "capabilities": {
            "libx264_encode": _cap_state(encoders_probed, has_libx264),
            "aac_encode": _cap_state(encoders_probed, has_aac),
            "exr_decode": _cap_state(decoders_probed, has_exr_decode),
            "exr_encode": _cap_state(encoders_probed, has_exr_encode),
        },
    }
    if errors:
        out["error"] = "; ".join(errors)
    return out


def collect_report(include_blender: bool = True, track: str = "hybrid") -> dict:
    if track == "software":
        include_blender = False

    blender_disabled = os.environ.get("APF_DISABLE_BLENDER", "").strip().lower() in ("1", "true", "yes")
    chrome = find_chrome()
    ffmpeg = find_ffmpeg()
    ffprobe = find_ffprobe(ffmpeg)
    node = shutil.which("node")
    if ffmpeg:
        ffcap = probe_ffmpeg_encoders(ffmpeg)
    else:
        ffcap = {
            "status": "unavailable",
            "encoders_probed": False,
            "decoders_probed": False,
            "has_libx264": False,
            "has_aac": False,
            "has_exr_encode": False,
            "has_exr_decode": False,
            "has_exr": False,
            "capabilities": {
                "libx264_encode": "unprobed",
                "aac_encode": "unprobed",
                "exr_decode": "unprobed",
                "exr_encode": "unprobed",
            },
            "error": "FFmpeg not found",
        }

    if include_blender:
        blender = find_blender()
        bcap = probe_blender_capabilities(blender) if blender else (
            {"error": "Blender disabled via APF_DISABLE_BLENDER"} if blender_disabled else {"error": "Blender not found"}
        )
        gpu = probe_gpu_vram()
        optix_ready = bool(blender) and bool(bcap.get("optix_devices")) and bool(bcap.get("has_agx"))
        blender_block = {"executable": blender, **bcap}
        blender_skip_reason = None
    else:
        blender = None
        gpu = {"available": False, "skipped": True, "gpus": []}
        optix_ready = False
        blender_skip_reason = "software track (Blender probe skipped)"
        blender_block = {"executable": None, "skipped": True, "reason": blender_skip_reason}

    def _stage_entry(required: bool, probed: bool, available: bool, status: str, reason: str | None = None) -> dict:
        entry = {
            "required_for_track": required,
            "probed": probed,
            "available": bool(available),
            "status": status,
        }
        if reason:
            entry["reason"] = reason
        return entry

    need_blender = track != "software"
    ff_enc_probed = bool(ffcap.get("encoders_probed"))
    encode_avail = bool(ffmpeg and ffcap.get("has_libx264"))
    assemble_avail = bool(ffmpeg and ffcap.get("has_libx264") and ffcap.get("has_aac"))
    if not ffmpeg:
        enc_status, enc_reason = "unavailable", "FFmpeg executable not found"
        asm_status, asm_reason = "unavailable", "FFmpeg executable not found"
    elif not ff_enc_probed:
        enc_status, enc_reason = "probe_failed", ffcap.get("error") or "FFmpeg encoder probe failed"
        asm_status, asm_reason = "probe_failed", ffcap.get("error") or "FFmpeg encoder probe failed"
    else:
        enc_status = "available" if encode_avail else "unavailable"
        enc_reason = None if encode_avail else "FFmpeg lacks exact 'libx264' encoder"
        if assemble_avail:
            asm_status, asm_reason = "available", None
        else:
            missing_asm = []
            if not ffcap.get("has_libx264"):
                missing_asm.append("libx264")
            if not ffcap.get("has_aac"):
                missing_asm.append("aac")
            asm_status, asm_reason = "unavailable", f"FFmpeg lacks exact encoder(s): {', '.join(missing_asm)}"

    if not include_blender:
        rp_entry = _stage_entry(need_blender, False, False, "skipped", blender_skip_reason)
        ro_entry = _stage_entry(need_blender, False, False, "skipped", blender_skip_reason)
    elif not blender:
        b_reason = "Blender disabled via APF_DISABLE_BLENDER" if blender_disabled else "Blender executable not found"
        rp_entry = _stage_entry(need_blender, True, False, "unavailable", b_reason)
        ro_entry = _stage_entry(need_blender, True, False, "unavailable", b_reason)
    elif bcap.get("error"):
        rp_entry = _stage_entry(need_blender, True, True, "available", None)
        ro_entry = _stage_entry(need_blender, True, False, "probe_failed", str(bcap["error"]))
    else:
        rp_entry = _stage_entry(need_blender, True, True, "available", None)
        ro_reason = None if optix_ready else "Blender lacks OptiX device or AgX view transform"
        ro_entry = _stage_entry(need_blender, True, optix_ready, "available" if optix_ready else "unavailable", ro_reason)

    cap_avail = bool(node and chrome)
    cap_reason = None if cap_avail else f"Missing: {', '.join(n for n, v in (('node', node), ('chrome', chrome)) if not v)}"
    ni_avail = bool(ffmpeg and ffprobe)
    ni_reason = None if ni_avail else f"Missing: {', '.join(n for n, v in (('ffmpeg', ffmpeg), ('ffprobe', ffprobe)) if not v)}"

    stage_status = {
        "plan": _stage_entry(True, True, True, "available"),
        "capture": _stage_entry(track in ("software", "hybrid"), True, cap_avail, "available" if cap_avail else "unavailable", cap_reason),
        "native_import": _stage_entry(False, True, ni_avail, "available" if ni_avail else "unavailable", ni_reason),
        "render_preview": rp_entry,
        "render_final_optix": ro_entry,
        "encode": _stage_entry(True, bool(ffmpeg), encode_avail, enc_status, enc_reason),
        "assemble": _stage_entry(True, bool(ffmpeg), assemble_avail, asm_status, asm_reason),
        "verify_ffprobe": _stage_entry(True, True, bool(ffprobe), "available" if ffprobe else "unavailable", None if ffprobe else "ffprobe executable not found"),
    }

    # Strict boolean compatibility map: skipped/unprobed stages are ALWAYS False (never silently treated as ready!).
    stage_ready = {k: bool(v["available"]) for k, v in stage_status.items()}
    track_ready = all(v["available"] for v in stage_status.values() if v["required_for_track"])

    return {
        "track": track,
        "track_ready": track_ready,
        "platform": platform.platform(),
        "python": {"executable": sys.executable, "version": platform.python_version()},
        "node": node,
        "chrome": chrome,
        "blender": blender_block,
        "gpu": gpu,
        "ffmpeg": {"executable": ffmpeg, **ffcap},
        "ffprobe": ffprobe,
        "stage_readiness": stage_ready,
        "stage_status": stage_status,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="apple-product-film Toolchain & Track-Aware Capability Probe")
    ap.add_argument("--track", choices=["software", "hardware", "hybrid"], default="hybrid")
    ap.add_argument("--root", type=Path, default=None, help="Optional project root (accepted for CLI symmetry)")
    ap.add_argument(
        "--require-stage",
        choices=["plan", "capture", "native_import", "render_preview", "render_final_optix", "encode", "assemble", "verify_ffprobe"],
        default=None,
    )
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    rep = collect_report(include_blender=(args.track != "software"), track=args.track)
    txt = json.dumps(rep, indent=2, ensure_ascii=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(txt, encoding="utf-8")
    print(txt)

    if args.require_stage and not rep["stage_readiness"].get(args.require_stage):
        st = rep["stage_status"].get(args.require_stage, {})
        reason = st.get("reason") or "prerequisite not met"
        sys.exit(
            f"Stage '{args.require_stage}' prerequisite failed "
            f"(status={st.get('status', 'unavailable')}, reason={reason})! Check stage_status above."
        )


if __name__ == "__main__":
    main()
