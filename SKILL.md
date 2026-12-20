---
name: apple-product-film
description: >-
  Use for Apple Keynote-style 16:9 product films, software demos and hardware or hybrid launches.
  Plan the creative direction from real product evidence, render Blender Cycles shots, capture web UI
  or native recordings, mix sound, verify the 1080p60 BT.709 master and export editable Workbench
  or Windows JianYing drafts with scripts/film.py. Software-only projects can run without Blender.
---

# `apple-product-film` v3.6.1 — Unified Hardware, Software & Hybrid 16:9 Landscape 60fps Product Film Skill

Produce **16:9 landscape (`1920×1080` 60fps BT.709) keynote-caliber product films** through **one unified public CLI (`scripts/film.py`)**, one shared frame clock (`60/1 fps`, `48000 Hz`, exact `800 samples/frame`), one contract (`edit-plan.json` + `edit_frame_map.json`), and one tri-state QA engine (`PASS / REVIEW / FAIL`). *(Landscape-only focus: vertical/mobile `9:16` cropping was removed in v3.5.0.)*

---

## 1. Before You Render — Evidence, Creative Selection & Storyboard Gate

1. **Product Evidence Check** *(start with the supplied materials and ask only about gaps that affect the film)*
   - **"Who is this film for? What problem did they previously run into? Which exact moment lets them see or hear the difference for themselves?"** *(这条片给谁看？他原来遇到了什么麻烦？哪一刻能让他亲自看见或听见产品带来的差别？)*
   - Inspect the product's real geometry, running UI, copy, design tokens, and sound firsthand; explicitly tag available inputs as `real_capture`, `web_capture`, `native_capture`, `simulated_input`, `synthesized_audio`, or `demo_asset`. Never fabricate specs, sample rates, or "hardware" behaviors that run in software.
2. **One Selling Point, Three Approaches (`同一卖点，三种拍法`) & Director Choice** *(skip the comparison when the user has chosen a direction)*
   - Propose **3 distinct creative options** anchored to the same core selling point, product facts, and asset pool—all 3 MUST be **directly executable under current `available_assets`** (`同一素材条件下，三案均可执行`, recording unshot-asset ideas only as separate optional future variants)—and differing meaningfully in **opening perspective (`开场视角`)**, **reveal order (`揭示顺序`)**, or **proof mechanism (`证明方式`)** (changing only backdrop, wording, lens, or easing counts as one approach). Write each option in **3 sentences** (*first sight/sound*, *value action*, *lasting impression*) plus *key asset dependency*.
   - Borrow or adapt from 4 reusable approaches (or propose a better 5th): **`result_first`** *(先见结果，再揭原因)*, **`action_relay`** *(动作接力 — capture control end and response end cleanly at their own best scales along a matched eyeline/vector, preserving real latency instead of forcing cramped dual-screen side-by-sides)*, **`sound_first`** *(声音先行)*, and **`same_scene_return`** *(首尾回到同一场景)*. See [`references/creative_approaches.md`](./references/creative_approaches.md).
   - **Mode selection**. Follow the user's explicit concept directly. Otherwise, explain which approach you recommend and the trade-offs of the other two. In co-creation mode, wait for the user to choose before locking K1–K4. In autonomous mode, choose the strongest option and test it with a low-cost `1.0×` preview. Save the comparison in `creative_brief.json` and link it with the optional `creative_brief_path` in `film.json`.
3. **Signature Visual Object & 4-Keyframe Phone-Width Storyboard Gate** *(required BEFORE full production)*:
   - **Pick One Signature Visual Object**: Before choosing cameras or layouts, identify one visual object unique to this product (e.g., an audio editor's waveform-and-silence space, a hardware device's chamfered silhouette, a design tool's live canvas layer).
   - **Design 4 Distinct Keyframes**: Sketch or render low-cost frames for *(1) First Sight (`第一次看见它`)* → *(2) Understand It (`理解它`)* → *(3) See It Change (`看见它发生变化`)* → *(4) Remember the Brand (`记住产品名`)*. Reserve the fixed full-workspace view for the single beat where proving real software authenticity matters most; finish with a clean brand lockup where the product name clearly outranks secondary metrics.
   - **390px Silhouette Gate**: Place all 4 keyframes side-by-side at `390px` phone width. **If they still look like four zoom levels of the same software screenshot, stop and redesign shot scale, contrast, and transitions before rendering a full master.**
   - **Duration Derived from Comprehension & Firsthand Proof**: Derive total duration from *what actions the viewer must see clearly and what results they must experience firsthand* (e.g., hearing an entire before/after sentence at `1:1` real speed). Never hardcode a fixed runtime template—example durations (8s, 24s, 60s) belong strictly to their respective products.
   - **One Motion Hero per Beat & Explicit Attention Handoff**: Assign **one clear motion hero** to every beat—hardware form shots let the **camera** reveal contour; software action shots hand control to the **cursor or UI object** while the frame holds steady; hybrid linkage shots hand attention from the **control end** to the **response end**. Reviewers must be able to point to the exact moment attention hands off and verify it reads clearly.
   - **Speed-Graph Camera Contract & 4-Layer Motion Choreography**: Every moving camera segment (or outgoing moving waypoint span `[waypoints[i].t, waypoints[i+1].t]`) in `camera_plan.json` (`scripts/software_camera.mjs`) MUST declare four fields (`follow_target`, `why_start_now`, `peak_speed_at_sec`, `settle_before_read_sec`) with finite timestamps matching an explicit `time_base` (`timeline_sec` or `segment_local_sec`) within the active interval, alongside the 3-question brief (omitted or out-of-range fields raise `REVIEW` in CLI/QA reports while `locked_closeup`/static `rack_focus_shift`/`z_layer_explode` holds stay exempt). Camera zoom defaults to **optical exponential scaling** (`scale_mode: "exponential"`), with bidirectional per-segment and departing-waypoint local overrides (`linear` ↔ `exponential`; unknown values fail with exact config path), `pan_window`, `zoom_window`, and `focus_window` evaluate independently (or use duration-proportional `stagger_ratio`), spatial paths span **9 trajectories** (`linear`, `arc`, `catmull_rom`, `s_curve`, `orbit_2d`, `l_dogleg`, `spiral_pull`, `whip_pan`, `magnetic_follow`), and speed curves include Apple WWDC damped springs + expressive eases (`apple_keynote_settle`, `apple_smooth`, `apple_snappy`, `apple_spring`, `whip_snap`, `cinematic_breath`, `fluid_drift_chase_brake`, `fast_open_long_settle`, `asym_cruise`, `precision_dock`)—while real audio, playhead, data, and UI feedback always remain on the product's own `1:1` clock. Separate **camera**, **cursor/gesture**, **UI objects**, and **status/copy overlays** across **9 modes** (`push_in_target`, `follow_subject`, `control_to_result`, `locked_closeup`, `light_perspective` returning to `0°`, `rack_focus_shift`, `match_cut_hop`, `reveal_pullback`, `z_layer_explode`), with `focusPlane` depth pull, `recoil_impulses` 4–6f tactile snaps (`snap-audio`—note velocity peak warping applies to eased/spring curves whereas constant-velocity `linear`/`continuous_through`/`hold` skip peak warp cleanly), `split_wipe` optical wipes, 2.5D glass parallax (`evaluateCameraParallax`, syncable to 3D `sweepSyncTrack`), and independent motion blur (`0 px` on readable/landing beats). See [`references/software_canvas_film.md`](./references/software_canvas_film.md) and [`references/camera_trajectories.md`](./references/camera_trajectories.md).

---

## 2. Three First-Class Shot Sources (One Entrypoint, Zero Unneeded Blender)

| Shot `kind` | Use Case | Blender Needed? | Pipeline Behavior |
|---|---|---|---|
| **`cycles_scene`** *(also accepts legacy `hardware_macro`, `dual_device_studio`)* | Physical 3D hardware, multi-device dark studio, glass reflections, behind/front `spatial_weave` Cryptomatte titles | **Yes** (OptiX + AgX) | Captures bound UI via `capture_ui.mjs`, renders 16-bit linear `beauty_*.exr` + 32-bit `crypto_*.exr` + AgX `display_*.png` in resumable batches. Supports **14 3D trajectories** (`spline`, `shallow_arc`, `linear_dolly`, `turntable_orbit`, `crane_pedestal`, `macro_slider_parallax`, `spiral_reveal`, `rack_focus_static`, `dolly_zoom_push`, `horizon_roll_settle`, `overhead_knolling_drop`, `edge_skim_macro`, `pendulum_swing`, `portal_dive`) + `export_sweep_sync_track`. |
| **`web_capture`** | Real interactive web apps, Electron/browser desktop apps (e.g., `examples/wavetrim`) | **NO** | Captures real UI at strictly monotonic `60.000fps` (`capture_ui_60fps_template.mjs` virtual clock + `static_root`), preserving real sensor/timer update cadences without 20Hz wall-clock stutter. |
| **`native_capture`** | Native desktop screen recordings (`.mp4`/`.mov`/`.mkv`) or external image sequences | **NO** | Probes source timestamps strictly over the selected half-open window (aligned to stream `start_time` / `time_base`, checking monotonicity, coverage, CFR/PTS jitter, fps, and A/V sync; atomic stage-and-swap preserving old outputs on failure; strict boolean `allow_vfr` / `allow_fps_resample` / `allow_av_drift`), then extracts lossless 1:1 PNGs onto the shared frame clock. |

> **Zero-Blender Guarantee**: `scripts/detect_toolchain.py` and `scripts/film.py` ONLY probe, require, or launch Blender when `edit-plan.json` contains at least one 3D `cycles_scene` shot (`requires_blender == true`). Pure-software builds succeed even with `APF_DISABLE_BLENDER=1`.

---

## 3. Connecting `video-shotcraft` at Two High-Value Touchpoints

We do **not** vendor `video-shotcraft`'s Remotion shot-card codebase (Apache-2.0, Copyright 2026 Wei Yihao). Standard production and QA in `apple-product-film` run 100% standalone when `video-shotcraft` or JianYing is not installed. When present, connect at two exact points:

1. **Storyboarding — Borrow Shot Grammar On Demand**:
   - After answering the 3 continuous-shot questions, consult relevant upstream recipe cards (e.g., `references/shots/data/timeline-travel.md`) as motion-grammar references. Record the card path, license, **which motion relationship was borrowed** (e.g., horizontal timeline spatial push-travel-settle), and how it was adapted to the target product's own design tokens and camera modes in `ASSETS.md`.
2. **Post-Delivery — Editable Layer Handoff**:
   - `assemble_edit.py` automatically publishes a title-free **clean plate** (`edit/<master_id>_clean_plate.mp4`) whenever foreground or behind-subject overlays are used.
   - Run `film.py export-workbench` (`bridge_to_workbench.mjs`) or `film.py export-jianying` (`export_jianying_win.py`) directly from `edit-plan.json` to deliver separate **clean plate + editable title/card layers + sample-aligned audio tracks + `handoff_manifest.json`** (documenting what is baked into the plate vs. what remains editable).

---

## 4. Unified Public CLI (`scripts/film.py`)

```powershell
# 0) Install cleanly into an isolated skills directory (strips caches/build + leak self-check)
python scripts/film.py install --dest <target_skills_dir> --force

# 1) Track-aware toolchain check (`--track software` skips Blender completely)
python scripts/film.py check --track <software|hardware|hybrid>

# 2) Compile unified frame clock (works for cycles_scene, web_capture, native_capture, and legacy v3.0 film.json)
python scripts/film.py plan --project <path/to/film.json> --out <build_dir>

# 3) Capture UI / web_capture / import native_capture
python scripts/film.py capture --project <path/to/film.json> --out <build_dir>

# 4) Preview a single shot. For a partial preview, add --start F0 --end F1.
python scripts/film.py build --project <path/to/film.json> --out <build_dir> --shot <shot_id> --preview

# 5) Build full-resolution shots, then render transparent RGBA overlays
python scripts/film.py build --project <path/to/film.json> --out <build_dir> --batch-size 40
python scripts/film.py build-overlay --project <path/to/film.json> --out <build_dir>

# 6) Mix 48 kHz audio (`bgm_foley` or `passthrough` 0.0 dB) + single-generation BT.709 assembly
python scripts/film.py build-edit --project <path/to/film.json> --out <build_dir>

# 7) Run tri-state QA (`PASS` / `REVIEW` / `FAIL`)
python scripts/film.py qa --project <path/to/film.json> --out <build_dir> --label delivery

# 8) Optional flagship utilities & post-delivery handoff
python scripts/film.py snap-audio       --wav <audio.wav> --camera-plan <cam.json> --out <cam_snapped.json>
python scripts/film.py portal-bridge    --dir-a <renders_dir> --dir-b <ui_dir> --out <bridge_dir> --direction 3d_to_software [--pat-a <tpl> --pat-b <tpl>]
python scripts/film.py export-workbench --project <path/to/film.json> --out <build_dir>
python scripts/film.py export-jianying  --project <path/to/film.json> --out <build_dir> --draft-name <Name>
```

- **Native image sequences**. The first file is numbered 1. For numbered patterns, `source_start_sec` selects the nearest frame at `expected_source_fps`. The cache key covers the requested source window. Supply every frame in that window.
- **Partial previews**. Frame ranges are zero-based and end-exclusive. For example, `--shot macro_press --preview --start 77 --end 80` builds three frames and tags the video and verification report with `__f77-80`. Run a full build before assembly.
- **Editing and handoff**. Only clips after the first may declare `transition_in` (`dissolve` / `fade` / `fade_black` / `fade_white`). The sum of incoming and outgoing overlaps must fit inside each clip. On a flattened plate the incoming clip owns the overlap and the final clip owns `tail_hold_frames`. Supply the clean plate for editable titles and the finished mix for both exporters.
- **Portal bridge sequences**. `portal-bridge` validates contiguous numbering starting at frame 1 per resolved template (ignoring unnumbered stray images, rejecting gaps/missing frame 1/corrupt images/ambiguous multi-template directories before modifying outputs, and verifying tail count when a manifest or `--expected-frames-a/--expected-frames-b` is supplied). Both `3d_to_software` and `software_to_3d` directions are auto-resolved; custom patterns forward cleanly via `--pat-a`/`--pat-b`.
- **Toolchain capability probe**. `detect_toolchain.py` / `film.py check` matches FFmpeg codec names exactly (never substring-matching `libx264rgb` as `libx264`), separates EXR decode/encode and audio `aac` checks (`assemble`), keeps `stage_readiness` strictly boolean (`skipped` stages are `False`), and reports `stage_status` + `track_ready`. Explicit `--require-stage render_final_optix` fails when Blender is disabled/skipped while normal `--track software` checks continue passing.

---

## 5. Automated Tri-State QA & Anti-False-Pass Guarantees

The set of checks depends on the project's declared evidence. Inspect each result and the frame map, then watch and listen to the exported MP4 at `1.0×` to judge pacing, transitions and sound. Report any playback review that remains outstanding.

See [`references/render_contract.md`](./references/render_contract.md), [`references/camera_trajectories.md`](./references/camera_trajectories.md), [`references/marcom_art_direction.md`](./references/marcom_art_direction.md), and [`references/software_canvas_film.md`](./references/software_canvas_film.md).

- **Hard Technical Gates (`FAIL` / `MISSING_EVIDENCE`)**: Exact frame count, strict `60/1` CFR, explicit 4-tag BT.709 (`tv/bt709/bt709/bt709`), `+faststart` (`moov < mdat`), `ffmpeg -xerror` clean decode, `1:1` speed ratio, 48 kHz stereo AAC + 3 zero-aligned WAV stems, cache freshness, and required artifact completeness.
- **Intent-Aware Duration & Unintended Freeze (Gates 10–11)**: Long continuous reveal shots (e.g., `5.96s` C1 opening) pass when declared (`intent` + `max_duration_sec`); undeclared long shots return `REVIEW` with locating PNG frames instead of blind `FAIL`. Unintentional stagnation plateaus still flag `REVIEW` (excluding explicit `intentional_hold_ranges_sec`).
- **Project-Declared Visual Contracts (Gates 12–13)**: Theme-aware (`dark` vs `light`) safe margins and project-declared `telemetry_assertions` / `stamps_sec` generating `390px` mobile-width legibility strips—zero product-specific coordinates in core QA code.
- **Anti-False-Pass Gate 14 (`screen_motion_cadence_audit`)**: Checks source capture cadence AND aligns declared screen ROIs in the decoded MP4 (2D FFT phase correlation cancels moving-phone/camera drift), reporting container fps, measurement window, active-change frame ratio, and estimated step-change rate separately from speed-curve conformance. Optional `trajectory_checks` (`object_trajectory_audit`) verify when declared trackable targets start moving, start zooming, and settle in decoded frames while keeping aesthetic smoothness for `1.0x` human review.
- **Director Camera Contract Gate (`director_motion_contract_audit`)**: Audits moving segments and waypoint transitions for the 4-field `motion_contract` + finite bounds -> surfaces `REVIEW` (naming shot/unit & fields) in CLI & QA reports when omitted/invalid, while leaving legal holds exempt and legacy projects loadable.
- **Anti-False-Pass Gate 15 (`same_gain_before_after_audit`)**: Aligns preserved voiced segments Before vs. After on BOTH lossless `master_mix.wav` (`±0.10 dB`) AND decoded MP4 AAC (`±0.45 dB`), plus deleted duration and splice-seam continuity—immediately catching hidden `+3 dB` post-cut loudness boosts.
- **Honesty, 4-Pass Native Review & Creative Restraint**: Never print `ALL GATES PASSED` if any required artifact is missing or any gate is `REVIEW`/`FAIL`. Review rendered MP4s natively (video + audio when available) across 4 passes (*viewer first impression*, *director framing/light/transitions*, *acoustic causality/pacing*, *frame-level fix verification*), render low-cost `A/B` proofs before locking a major transition or lighting change (never confusing higher pixel variance or highlight blowout with higher visual quality), and exercise **creative restraint** (`KEEP_AS_IS` when an existing cut already proves the selling point cleanly). When the host platform supports subagents, dispatch a clean-context blind review subagent on final deliverables before presenting to the user.
- **Anti-False-Pass Gates 18–20 (`state_continuity_audit`, `audio_cue_match_audit`, `frame_edge_clearance_audit`)**: Optional project-declared v3.6.0 gates verify: (a) cross-shot semantic state handoff & `causal_response` ordering from runtime/visual evidence (`visual_content_check` NCC against expected vs wrong/glare decoys — never self-certifying from static `film.json` presets and allowing legitimate high-pixel-MAD cross-device match cuts), (b) independent per-MP4 matched-filter NCC audio cue alignment (rejecting silence, steady wind/noise, and flagging multi-peak ambiguity as `REVIEW`), and (c) every-frame (`step=1`) subject edge clearance over explicitly declared ranges without blocking uninvolved macro close-ups.

---

## 6. Bundled Reference Examples & Regression Suites

- `examples/fan/`: 8s Hardware+Software linkage benchmark (Cycles OptiX + 32-bit Cryptomatte behind-subject title + data-driven Gear 2 40%→80% Bento + 48 kHz Foley/BGM ducking) + 12-case regression suite (`scripts/run_qa_suite.py`).
- `examples/wavetrim/`: 24s Pure-Software desktop WAV editor (`web_capture`, zero Blender, editable `camera_plan_24s_B_fluid.json` + 4-layer decoupled UI choreography + real-PCM waveform-to-brand morph, `foreground_overlay` decoupled brand lockup, `0.0 dB` passthrough audio, Workbench & JianYing handoff).
- `examples/tuner/`: 6s Pure-Software chromatic guitar tuner (`PitchLock`, `web_capture` + synthesized acoustic D3 string, zero Blender) demonstrating pre-production `creative_brief.json` ("one selling point, three approaches" -> `sound_first` selection) -> `4.60×` strobe drift macro -> `2.45×` authentic stop (`3.38s`) -> optical exponential + 2.5D glass-depth pullback -> `4.70s` repluck waveform proof with motionless needle -> `1.0×` QA.
- `scripts/run_v31_falsepass_suite.py`: Regression suite verifying 20Hz & 30Hz-in-60fps moving-phone detection, 60Hz+1.0Hz pass, WaveTrim `+3 dB` catch, `5.96s` C1 intent pass vs undeclared `REVIEW`, `native_capture` MP4 import + 30fps/A-V drift rejection, `4K` mislabeled as `1080p` + missing BT.709 tags, web CSS dependency cache invalidation, `catmull_rom` `zoom_window` frame accuracy + trajectory check, and 5-case `motion_contract` audit (`REVIEW` vs `PASS`).
