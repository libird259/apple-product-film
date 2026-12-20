# `apple-product-film` v3.6.1 — Unified 16:9 Landscape 60fps Product Film Skill for Hardware, Software & Hybrid Products

[简体中文](./README.md) | English

A standalone, installable Agent Skill compatible with **Antigravity**, **OpenAI Codex**, and **Claude Code**. Produce keynote-caliber **1080p 60fps BT.709** product films across **3D Hardware**, **Pure Software (zero Blender)**, and **Hardware+Software Linkage** through **one unified CLI ([`scripts/film.py`](./scripts/film.py))**, one shared `60/1 fps` & `48 kHz` frame clock, and a **tri-state QA engine (`PASS / REVIEW / FAIL`)**.

---

## v3.1 Architecture — Three Shot Sources, On-Demand 3D, Anti-False-Pass QA

```
                      ┌──────────────────────────┐
                      │   film.json + copy.json   │
                      │  (schema 3.0 & 3.1)      │
                      └────────────┬─────────────┘
                                   ▼
                      ┌──────────────────────────┐
                      │ scripts/film.py (1 CLI)  │
                      │ edit-plan.json (60fps)   │
                      └────┬───────┬────────┬────┘
                           │       │        │
        ┌──────────────────┘       │        └──────────────────┐
        ▼                          ▼                           ▼
┌──────────────────┐    ┌─────────────────────┐    ┌──────────────────────┐
│  cycles_scene    │    │     web_capture     │    │    native_capture    │
│ Blender OptiX+AgX│    │ Monotonic 60Hz Clock│    │ Recording / Seq Import│
│ EXR + Cryptomatte│    │ (ZERO Blender)      │    │ PTS/CFR/A-V Sync Audit│
└────────┬─────────┘    └──────────┬──────────┘    └───────────┬──────────┘
         └─────────────────────────┼───────────────────────────┘
                                   ▼
         ┌───────────────────────────────────────────────────────┐
         │ Transparent RGBA Overlays (behind / bento / foreground)│
         │ 48 kHz Audio (`bgm_foley` ducking OR `passthrough` 0dB)│
         │ Single-Gen Assembly -> Master + Foley + Clean Plate MP4│
         └─────────────────────────┬─────────────────────────────┘
                                   ▼
         ┌───────────────────────────────────────────────────────┐
         │       Project-specific QA  (PASS / REVIEW / FAIL)      │
         │  · Exact frames, 60/1 CFR, 4-tag BT.709, +faststart   │
         │  · Intent-aware shot duration, freeze guard, 390px QA │
         │  · ROI-aligned 20Hz screen trap + +3dB gain boost trap│
         └──────────────┬────────────────────────┬───────────────┘
                        ▼                        ▼
             video-shotcraft Workbench     Windows JianYing Draft
           (Clean Plate + Editable Layers) (Multi-Track Video/Text/Audio)
```

### Capability Snapshot (v3.6.1)

- **Three unified shot sources**: `cycles_scene` (Blender OptiX + AgX + 32-bit Cryptomatte, 14 3D trajectories), `web_capture` (strictly monotonic 60.000fps virtual clock, zero Blender), and `native_capture` (window-accurate PTS/CFR/A-V-sync audit aligned to stream origin and time base, atomic output preservation, strict boolean overrides) share one `edit-plan.json` frame clock;
- **Per-clip soft transitions**: `transition_in` (`dissolve` / `fade` / `fade_black` / `fade_white`) plus `tail_hold_frames` tail padding keeps the master frame-exact;
- **Portal sequence integrity**: `portal-bridge` validates contiguous 1-based numbering per resolved template (rejects gaps, missing frame 1, corrupt images, and ambiguous multi-template dirs before writing; ignores stray images; supports `--pat-a/--pat-b` passthrough, bidirectional auto-templates, and manifest/explicit tail checks);
- **Bidirectional camera `scale_mode` override**: `software_camera.mjs` lets segments and departing waypoints override global `scale_mode` (`linear` ↔ `exponential`) and rejects unknown values with exact config paths;
- **Accurate toolchain probing**: `detect_toolchain.py` matches FFmpeg codec names exactly (never treating `libx264rgb` as `libx264`), separates EXR decode/encode and audio `aac` (`assemble`), keeps `stage_readiness` strictly boolean, and reports `stage_status`/`track_ready`;
- **Parallel rendering**: `film.py render --workers <N>` schedules multiple OptiX GPU workers and auto-invalidates legacy caches missing `observed_state`;
- **Anti-false-pass QA**: tri-state `PASS / REVIEW / FAIL` gates covering frame clocks, state continuity (never self-certified from plan values), audio-cue NCC matching (50 ms double-peak aware), per-frame edge clearance, and same-gain passthrough;
- **Cinematic direction framework**: 3-question brief → one-selling-point three-approach selection → 4-keyframe 390px gate → camera / speed-curve / 4-layer choreography contracts, with restraint rules (`KEEP_AS_IS`) and 4-pass native-speed review;
- **Post-delivery editability**: automatic title-free clean plate plus video-shotcraft Workbench and Windows JianYing draft exports.

> Full version history (v3.6.1 → v3.1 baseline, newest first): [`CHANGELOG.en.md`](./CHANGELOG.en.md).
---

---

## Quick Start (Windows PowerShell)

### 0. Clean Isolated Install (with Portability Leak Self-Check)
```powershell
python scripts/film.py install --dest <target_skills_dir> --force
```

### Track A: Pure Software Film (`examples/wavetrim`, 24s, Zero Blender)
```powershell
# 1. Software toolchain check (skips Blender completely)
$env:APF_DISABLE_BLENDER='1'
python scripts/film.py check --track software

# 2. Generate redistributable 48 kHz same-gain 24s audio (full 4.75s Before + full 3.04s After, 0.0 dB delta)
python examples/wavetrim/sources/generate_studio_take.py

# 3. Build 60Hz clean plate (with real-PCM waveform-to-emblem morph) -> RGBA brand lockup -> 1080p60 BT.709 assembly -> QA
python scripts/film.py build         --project examples/wavetrim/film.json --out build/wavetrim
python scripts/film.py build-overlay --project examples/wavetrim/film.json --out build/wavetrim
python scripts/film.py build-edit    --project examples/wavetrim/film.json --out build/wavetrim
python scripts/film.py qa            --project examples/wavetrim/film.json --out build/wavetrim --label delivery

# 4. (Optional) Export editable clean-plate + brand layer + camera plan to video-shotcraft Workbench or Windows JianYing
python scripts/film.py export-workbench --project examples/wavetrim/film.json --out build/wavetrim --export-out build/wavetrim/workbench_project
python scripts/film.py export-jianying  --project examples/wavetrim/film.json --out build/wavetrim --export-out build/wavetrim/jianying_draft --draft-name WaveTrim_24s_60fps
```

### Track B: 3D Hardware & Hybrid Linkage (`examples/fan`, 8s, Cycles OptiX + Cryptomatte)
```powershell
# Use --track hardware for pure 3D hardware, or --track hybrid for hardware+software linkage
$env:APF_DISABLE_BLENDER=$null
python scripts/film.py check --track hybrid
python scripts/film.py plan          --project examples/fan/film.json --out build/fan_run
python scripts/film.py capture       --project examples/fan/film.json --out build/fan_run
python scripts/film.py build         --project examples/fan/film.json --out build/fan_run --shot macro_press --batch-size 40
python scripts/film.py build         --project examples/fan/film.json --out build/fan_run --shot dual_studio --batch-size 40
python scripts/film.py build-overlay --project examples/fan/film.json --out build/fan_run
python scripts/film.py build-edit    --project examples/fan/film.json --out build/fan_run --bgm <path/to/music.mp3>
python scripts/film.py qa            --project examples/fan/film.json --out build/fan_run --label delivery
```

### Run Full Regression Suites
```powershell
# Original 12-case 8s fan regression suite (checks compatibility with the sample project)
python scripts/run_qa_suite.py --build build/fan_run --project examples/fan/film.json --out build/qa_suite_fan

# 13-case false-pass & native_capture regression suite (fails if Case 03 missing unless --allow-partial)
python scripts/run_v31_falsepass_suite.py --wavetrim-build build/wavetrim --out build/qa_suite_v31
```

---

## Three Production Tracks & Verified Examples

| Track | Unified CLI Entrypoint | Blender Required? | Verified Example in This Repo |
| --- | --- | --- | --- |
| **Pure Software / Desktop Apps** | `film.py check --track software` → `web_capture` / `native_capture` | **NO** (verified under `APF_DISABLE_BLENDER=1`) | [`examples/wavetrim/`](./examples/wavetrim/ASSETS.md) (24s WaveTrim editor, 16/16 QA PASS); [`examples/tuner/`](./examples/tuner/ASSETS.md) (**6s `PitchLock` Guitar Tuner** proving 3-approach brief + optical 2.5D motion, 17/17 QA PASS) |
| **Pure 3D Hardware** | `film.py check --track hardware` → `cycles_scene` (14 3D tracks incl. `horizon_roll_settle` / `edge_skim_macro` / `dolly_zoom_push`) | **Yes** (Blender 4.5 OptiX + AgX) | `macro_press` hardware shot in [`examples/fan/`](./examples/fan/ASSETS.md), plus 60s cold-start C1 `5.96s` shallow-arc reveal benchmark |
| **Hardware + Software Hybrid** | `film.py check --track hybrid` → `cycles_scene` + `web_capture` + 32-bit Cryptomatte | **Yes** (Blender 4.5 OptiX + AgX) | [`examples/fan/`](./examples/fan/ASSETS.md): **8s smart-fan linkage benchmark** (100% backwards-compatible `v3.0` contract, 12/12 regression PASS) |

---

## Repository Guide

- [`SKILL.md`](./SKILL.md): Complete agent operating manual, three-source routing, CLI reference, and blind-review protocol
- [`schemas/film.schema.json`](./schemas/film.schema.json): Unified schema for `cycles_scene`, `web_capture`, `native_capture`, and `qa_declarations`
- [`scripts/film.py`](./scripts/film.py): Single public CLI entrypoint
- [`CHANGELOG.en.md`](./CHANGELOG.en.md): Full version history, newest first (v3.6.1 → v3.1 baseline)
- [`references/`](./references/): Camera trajectory shot book (`camera_trajectories.md`), render contract (`render_contract.md`), creative ideation (`creative_approaches.md`), art direction (`marcom_art_direction.md`), pure-software canvas craft (`software_canvas_film.md`), and continuous-dolly shaders (`hybrid_webgl_shaders.md`)
- [`examples/fan/`](./examples/fan/ASSETS.md): 8s hardware+software linkage benchmark (runs untouched under v3.1)
- [`examples/wavetrim/`](./examples/wavetrim/ASSETS.md): 24s pure-software desktop audio editor showcase (zero Blender, interactive app, same-gain passthrough, real-PCM brand morph)
- [`examples/tuner/`](./examples/tuner/ASSETS.md): 6s pure-software `PitchLock` chromatic guitar tuner (zero Blender, 3-approach `creative_brief.json` + sound-first proof sample)

## Requirements & Upstream Attribution

- **Core (all tracks)**: Python 3.10+ (`numpy`, `Pillow`), Node.js 20+, Google Chrome / Edge, FFmpeg & ffprobe (`libx264`, `aac`, `ebur128`).
- **3D tracks only**: Blender 4.5 LTS with `OptiX` GPU and `AgX`. Pure-software and native-capture tracks require **zero Blender**.
- **Upstream provenance**: Built on [`libird259/-skill@v3.0.1`](https://github.com/libird259/-skill/tree/v3.0.1) (MIT License); storyboarding grammar reference and Motion Workbench manifest compatibility follow [`Vincentwei1021/video-shotcraft`](https://github.com/Vincentwei1021/video-shotcraft) (v1.0.0, Apache-2.0 License, Copyright 2026 Wei Yihao). No upstream TSX code is vendored.

## AI Collaborators

The following AI models co-authored code and documentation in this repository:

| Model | Vendor |
|---|---|
| Claude Opus 5.5 | Anthropic |
| GPT-6.3Astra | OpenAI |
| Gemini 4 Neon | Google |
| Gemini 4 Hydrogen | Google |

## License

MIT License
