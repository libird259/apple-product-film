# `apple-product-film` 版本史

按版本倒序（v3.6.1 → v3.1 基线）。中文主文档见 [`README.md`](./README.md)，英文对照见 [`README.en.md`](./README.en.md) / [`CHANGELOG.en.md`](./CHANGELOG.en.md)。v3.1.1 发布存档见 [`RELEASE_NOTES_v3.1.1.md`](./RELEASE_NOTES_v3.1.1.md)。

---

### v3.6.1 正确性加固：原生录屏区间审计、穿屏序列完整性、相机局部覆写与工具链纠偏（[`scripts/film.py`](./scripts/film.py), [`scripts/plan.py`](./scripts/plan.py), [`scripts/portal_bridge.py`](./scripts/portal_bridge.py), [`scripts/software_camera.mjs`](./scripts/software_camera.mjs), [`scripts/detect_toolchain.py`](./scripts/detect_toolchain.py)）
   - **原生录屏实际区间 PTS 审计（P1）**：`import_native_capture` 按流 `start_time` / `time_base` 对齐实际选中的半开区间 `[win_start, win_end)` 探测帧时间戳（覆盖不足时回退全流扫描），验证单调性、覆盖度与 8 ms 抖动阈值，拒绝错区间假通过与缺时间戳证据；旧版缓存自动重审，提取先暂存后原子替换并在失败时保留旧输出。`plan.py` 与 `film.py` 严格校验布尔类型例外选项 `allow_vfr` / `allow_fps_resample` / `allow_av_drift` 并拒绝未知 `allow_*` 字段；`edit-plan.json` 单独记录 `generator_version` 而不改动独立 `schema_version`。
   - **Portal 输入序列完整性（P1）**：`portal_bridge.py` 按选定模板从第 1 帧起做数值连续性校验（忽略杂图、拒绝缺首帧/断帧/重复编号/损坏图片/多模板歧义），支持双向自动模板（`3d_to_software` / `software_to_3d`）及 `capture_manifest.json` / `--expected-frames-a/--expected-frames-b` 尾帧校验；统一 CLI `film.py portal-bridge` 透传 `--pat-a`、`--pat-b`、`--width`、`--height`、`--expected-frames-a`、`--expected-frames-b`。
   - **软件相机局部 `scale_mode` 双向覆写（P1）**：`software_camera.mjs` 为 `segments` 与出发 `waypoints` 共用 `resolveScaleMode`（局部显式 > 全局 > 默认 `exponential`），修复全局 `linear` 时局部 `exponential` 被忽略的问题；未知显式值报错并给出精确配置路径，`auditCameraPlan` 返回 `FAIL` 且保留原有 `motion_contract` 审计。
   - **工具链能力探测与文档同步（P2）**：`detect_toolchain.py` 精确匹配 FFmpeg `-encoders` / `-decoders` 列表（不把 `libx264rgb` 误报为 `libx264`，不硬编码 `has_exr=True`），新增 `assemble`（要求 `libx264` + `aac`）、`stage_status` 与 `track_ready`，保持 `stage_readiness` 严格布尔语义（跳过阶段为 `False`，禁用 Blender 时显式 `--require-stage render_final_optix` 必须失败而普通 `--track software` 仍通过）。同步 `package.json`、`film.py` 帮助、`SKILL.md`、双语 `README`（补齐 `fade` 转场）与 `CHANGELOG`。

1. **v3.6.0 电影感创意导演升级、多进程渲染与三项防误判质检门禁（[`scripts/plan.py`](./scripts/plan.py), [`scripts/verify_master_mp4.py`](./scripts/verify_master_mp4.py), [`schemas/film.schema.json`](./schemas/film.schema.json)）**
   - **并行渲染与物理质感升级**：`film.py render --workers <N>` 按批并行调度 Blender OptiX worker 渲染，并自动将旧版缺少 `observed_state` 字典的缓存帧识别为需重渲；[`scripts/blender/studio.py`](./scripts/blender/studio.py) 支持无缝曲面背景 `backdrop_cyc` 与负补光抑制 `negative_fill`；[`scripts/mix_audio.py`](./scripts/mix_audio.py) 将风扇拟音升级为多频段低中频气动湍流（内置 `fade_in_sec` 平滑起音，消除正弦合成感）。
   - **创意导演规范与克制法则**：将**同位 Wait-Echo**、**跨设备数字匹配剪辑**（保持点阵与玻璃介质纹理差异并辅以拉开揭示）、**高光过曝反模式**（不得以更高像素变化率或按键近纯白过曝 `RGB > 245` 代替真实材质层次，纯硬件按键经盲审锁定 `static B`）、**已有佳作克制保留（`KEEP_AS_IS`）**及**四遍原生 MP4 审片**沉淀进 [`references/`](./references/)。
   - **三项通用可选 QA 门禁与证据口径**：
     - **`state_continuity_checks` → `state_continuity_audit`**：必须指向真实渲染器或采集器输出的含 `"observed_state"` 字典的 JSON 记录（拒绝 `film.json`/`edit-plan.json`/配置字段与同记录自比；多记录日志可通过 `record_index`/`record_id` 定位两条记录）；支持 `continuous`、`reset`、`causal_response`（仅采用成片时间轴上的实测 `event_sec`/`response_sec` 或经 `edit_frame_map.json` 映射的 `shot_id + local_frame/blender_frame`，禁止用计划 `input_sec` 覆盖实测延迟，且明确区分渲染动画采样与物理设备延迟）、跨界面高像素差语义 `match` 以及可选 `visual_content_check` 灰度 NCC 与缺漏模板拦截。
     - **`audio_cue_match_checks` → `audio_cue_match_audit`**：对每支成片独立解码 AAC 后用模板自相关旁瓣抑制计算滑动归一化互相关（可分辨 `min_peak_separation_sec=0.035` 下相隔 50 ms 的双峰并标 `REVIEW`，同时拦截静音、持续风声与偏移）。注：报告中的 `snr_db` 定义为 `20*log10(peak_ncc / median_ncc)` 匹配滤波相关峰对比度，而非声能信噪比。
     - **`frame_edge_clearance_checks` → `frame_edge_clearance_audit`**：在显式声明的 `[start_frame, end_frame)` 帧区间内按成片 **0 基帧号** 逐帧（`step=1`）核验前景存在性与边距；`matte_dir` 默认 `matte_scale_mode="exact"`（拒绝尺寸不符的遮罩），显式声明 `"stretch"` 时缩放到输出尺寸并共用 `search_roi`/`exclude_boxes`。

```jsonc
// 最小可运行 qa_declarations 三项声明示例（帧号按成片 0 基计数）
{
  "qa_declarations": {
    "state_continuity_checks": [
      {
        "label": "device_to_ui_handoff",
        "transition_type": "match",
        "state_key": "gear",
        "from_evidence_path": "renders/shot_a/frames/frame_0080.meta.json",
        "to_evidence_path": "captures/phone_log.json",
        "to_record_index": 2,
        "from_frame": 79,
        "to_frame": 132
      }
    ],
    "audio_cue_match_checks": [
      {
        "label": "hero_tap",
        "cue_kind": "capacitive_glass_tap",
        "search_start_sec": 3.10,
        "search_end_sec": 3.50,
        "expected_sec": 3.267,
        "tol_sec": 0.045,
        "min_peak_separation_sec": 0.035
      }
    ],
    "frame_edge_clearance_checks": [
      {
        "label": "full_reveal_margins",
        "start_frame": 212,
        "end_frame": 276,
        "mode": "target_rgb",
        "target_rgb": [70, 145, 225],
        "rgb_tol": 95,
        "min_top_px": 24,
        "min_left_px": 24,
        "min_right_px": 24
      }
    ]
  }
}
```

2. **v3.5.9 局部预览、逐帧核验与剪辑交接（[`scripts/film.py`](./scripts/film.py), [`scripts/verify_master_mp4.py`](./scripts/verify_master_mp4.py), [`scripts/bridge_to_workbench.mjs`](./scripts/bridge_to_workbench.mjs), [`scripts/export_jianying_win.py`](./scripts/export_jianying_win.py)）**
   - `build --shot macro_press --preview --start 77 --end 80` 只生成第 77、78、79 帧。视频和核验报告带 `__f77-80` 后缀。正式装配前请完整构建。原生编号帧序列从 1 开始，按源帧率将 `source_start_sec` 换算为最近帧，缓存校验涵盖实际使用的序列区间。
   - QA 逐行核对 `edit_frame_map.json` 中的来源、转场和尾帧停留。检查项数量随项目变化，技术验收后仍需原速连看带声音的 MP4。
   - Workbench 和剪映导出的时间线按已合成画面分段，转场归入后一镜，片尾停留归入最后一镜。缺少所需的无字底片或混音时会提示重新装配。

3. **v3.5.8 严格两两镜头转场不变量校验（[`scripts/plan.py`](./scripts/plan.py), [`scripts/assemble_edit.py`](./scripts/assemble_edit.py), [`tests/test_transitions.py`](./tests/test_transitions.py)）**
   - **禁止跨三镜同时重叠混叠**：在 `compile_plan`、`validate_pairwise_transitions`、`build_transition_chain` 与 `write_frame_map` 中统一强制 `in_overlap + out_overlap <= clip_duration`，直接拒绝如“12 帧中间片段入场 8 帧 + 出场 8 帧”这类无法在 `edit_frame_map.json` 无损归因的三镜叠化，同时保留严丝合缝的背靠背两两转场（如 `6 + 6 == 12`）。

4. **v3.5.7 软转场全链路编译与独立片段索引修复（[`scripts/plan.py`](./scripts/plan.py), [`scripts/assemble_edit.py`](./scripts/assemble_edit.py), [`tests/test_transitions.py`](./tests/test_transitions.py)）**
   - **编译保留与校验**：`compile_plan` 正式保留并校验每个 clip 的 `transition_in`（支持 `dissolve`、`fade`、`fade_black`、`fade_white`）与 `edit.tail_hold_frames`，按重叠扣减并计入 `tail_hold_frames` 计算精确的 `edit_range`、`total_frames`、`total_audio_samples` 与 `edit_cache_key`，[`examples/fan/film.json`](./examples/fan/film.json) 已补全 `"tail_hold_frames": 6` 以维持精确 480 帧；
   - **滤镜链与帧映射修正**：抽取非原地变下标的 `build_transition_chain` 遍历原始 clip 索引构建 `xfade`（修正合并后重用下标导致下一段硬切被误套转场的问题），将 `fade_black` 正确映射到 FFmpeg `fadeblack`，统一 `settb=1/60` 时基，`write_frame_map` 严格产出与 `total_frames` 一致的逐帧映射并标注重叠与尾帧冻结，`video_clips_cache_key` 纳入 `tail_hold_frames`；新增 [`tests/test_transitions.py`](./tests/test_transitions.py) 验证红/绿/蓝 36 帧公开 CLI 端到端解码与像素断言。

5. **v3.5.6 渲染参数前置校验防误清缓存（[`scripts/film.py`](./scripts/film.py), [`tests/test_cycles_preview.py`](./tests/test_cycles_preview.py)）**
   - **`--samples` 前置校验**：`run_render` 在探测 Blender、写入 `cache_key.txt` 或清理 `beauty/`、`crypto/`、`display/`、`frames/` 旧缓存之前，先通过 `resolve_cycles_render_settings(..., preserve_samples=True)` 校验显式传入的 `--samples`（合法正整数原值保留，非正整数如 `--samples 0` 立即报错退出，已有缓存与旧帧零损保留）；新增 CLI 入口回归测试 [`tests/test_cycles_preview.py`](./tests/test_cycles_preview.py)。

6. **v3.5.5 逐 clip 软转场支持（[`scripts/assemble_edit.py`](./scripts/assemble_edit.py)）**
   - **`transition_in` 字段**：`edit.clips` 中除首段外的各片段 可声明 `"transition_in": {"kind": "dissolve"|"fade_black"|"fade_white", "frames": <int>}` 以在前一个 clip 末尾插入 FFmpeg `xfade` 软转场，取代原来的硬切；
   - **`tail_hold_frames` 补齐**：所有 `transition_in.frames` 之和即 xfade 重叠消耗的帧数，在 `edit` 块声明 `"tail_hold_frames": <n>` 后 assembler 在末尾追加 `tpad=stop_mode=clone` 冻帧补回，保持总时长精确到帧；
   - **帧精确保障**：`trim=start_frame=0:end_frame=total_frames` 强制裁齐最终流，消除 xfade 浮点 duration 在尾部产生的 1-2 帧漂移，所有验证指标（帧数、CFR、BT.709、音视频同步）全绿。

7. **v3.5.4 Cycles 极速低反弹预览模式（[`scripts/blender/studio.py`](./scripts/blender/studio.py), [`scripts/cycles_studio_template.py`](./scripts/cycles_studio_template.py), [`scripts/film.py`](./scripts/film.py)）**
   - **`--preview` 全链路贯通**：修复 `cycles_studio_template.py` 解析 `--preview` 却未透传至 Cycles 配置的问题，并将 `film.py render --preview` 默认采样从硬编码 `24` 改为 `max(8, samples // 4)`；预览自动收紧光路反弹（`max_bounces=3`、`diffuse_bounces=1`、`glossy_bounces=2`、`transmission/transparent=3`）与自适应采样阈值（`adaptive_threshold=0.05`），缓存键隔离防污染正式稿，并新增 [`tests/test_cycles_preview.py`](./tests/test_cycles_preview.py)。

8. **v3.5.3 交付帧时钟实测 & QA 批处理释放优化（[`scripts/assemble_edit.py`](./scripts/assemble_edit.py), [`scripts/verify_master_mp4.py`](./scripts/verify_master_mp4.py)）**
   - **真实逐帧 PTS 恒定帧率校验**：新增 `check_frame_clock` 并通过 `ffprobe_streams(..., check_fps=fps)` 在组装自检与 QA Gate 2 中核验 `master` 与 `foley_only` 每一帧的展示时间戳是否落在严格目标帧率网格内（即使 `r_frame_rate == avg_frame_rate == 60/1` 的异常提前帧也会准确指向具体帧号报错）；
   - **切点分批内存释放 & 首错定位**：抽取 `_evaluate_cut_batch` 确保前一批像素缓冲在下一批解码前释放，保留原始检查顺序并将门禁 `frame` 指向第一项失败检查；单次 QA 复用无损母带音频解码与剪辑帧映射，并新增 [`tests/test_delivery_qa.py`](./tests/test_delivery_qa.py)。

9. **v3.5.0 60 秒旗舰实战沉淀 & 专注 16:9 横屏成片（[`references/software_canvas_film.md`](./references/software_canvas_film.md)）**
   - **专注 16:9 横屏旗舰成片**：移除 `export-vertical`（`scripts/reframe_vertical.py`）竖屏裁剪流程，全链路专攻 **1920×1080 60fps BT.709** 横屏成片与无字底片交付；
   - **零跳变光点绕圈与剥离原语（[`scripts/software_camera.mjs`](./scripts/software_camera.mjs)）**：导出精确圆角矩形弧长采样 `sampleRoundedRectPerimeter`、连续跨卡跃迁 `evaluateOrbBridgePoint`、单向错峰剥离 `evaluateStaggeredPeelOut`（与 `cam.layerExplode` 解耦，防止回正段把卡片吸回手机），以及 `evaluateCameraParallax` 的 `lightSweepNorm` 别名与跨切点扫光锚点 `continuityAnchor`；
   - **流程防呆与切点量化 QA（`v3.5.2` 精确帧号与极值守卫）**：[`scripts/portal_bridge.py`](./scripts/portal_bridge.py) 强制双端至少 2 帧并在 `source_frame_map` 无前导帧时返回 `dir_a_lead_range: null`；[`scripts/film.py`](./scripts/film.py) 增加共享 `--out` 目录错项目 `edit-plan.json` 守卫（`[plan-guard]`）；[`scripts/plan.py`](./scripts/plan.py) 在编译期提前告警 `copy.json` 键名不匹配，严格校验 `cut_continuity_checks` 的非负有限 `max_mad`、拒绝同帧对比与越界/零宽 `roi`；[`scripts/verify_master_mp4.py`](./scripts/verify_master_mp4.py) 的可选门禁 `cut_continuity_audit` 在运行期共用同一 `max_mad` 校验（将 `"Infinity"`/`null`、同帧或无效 `roi` 均标为 `REVIEW` 且完整写出报告），统一按精确帧号批量分批解码（消除偏移 PTS 视频按时间戳误取帧风险），并在转换精度前先裁切 ROI 显著降低内存峰值。

10. **v3.4.0 旗舰级运镜全景与软硬联动炫技工具链（[`references/camera_trajectories.md`](./references/camera_trajectories.md)）**
   - **3D 硬件侧扩展至 14 种运镜（[`scripts/blender/animation.py`](./scripts/blender/animation.py)）**：新增 `horizon_roll_settle`（斜角推入水平归正，`Studio_CamRig` 独立滚转无偏航）、`overhead_knolling_drop`（90° 正俯拍压降防万向锁翻转）、`edge_skim_macro`（115mm `f/2.0` 浅景深倒角擦拭）、`pendulum_swing`（物理单摆弧线）与 `portal_dive`（指数迫近直至精确填满屏幕宽高比 `d_fill`），并支持导出 3D `sweep_light` 逐帧同步轨（`export_sweep_sync_track`）；
   - **软件 / 2.5D 扩展至 9 路径 + 9 模式（[`scripts/software_camera.mjs`](./scripts/software_camera.mjs)）**：新增 `magnetic_follow` 磁吸死区跟拍、`z_layer_explode` 2.5D UI 分层展开（`evaluateLayerStackTransforms`）、`evaluateTactileRecoil` 4–6 帧触觉微震回弹、`evaluateSplitWipe` 光学扫线对比，以及 `evaluateCameraParallax` 接收 3D `sweepSyncTrack` 同源扫光；
   - **软硬炫技与交付工具（[`scripts/film.py`](./scripts/film.py)）**：新增 `portal-bridge`（3D↔软件穿屏一镜到底过渡合成）、`snap-audio`（48 kHz 连续窗口声学瞬态检测：微震回弹任意段可卡点，速度峰值 ±1 帧卡点适用于非匀速缓动/弹簧曲线如 `apple_keynote_settle` / `whip_snap` / `asym_cruise` / `smooth` 等，对 `linear` / `continuous_through` / `hold` 等匀速曲线无内部速度峰会跳过并提示）与 `spatial_weave`（32-bit Cryptomatte 后+前空间穿插合成）。

11. **v3.3.x 软硬双栖运镜轨迹与工程硬化（[`references/camera_trajectories.md`](./references/camera_trajectories.md)）**
   - **纯软件 / 2.5D 相机引擎扩展（[`scripts/software_camera.mjs`](./scripts/software_camera.mjs)）**：空间轨迹由 3 种增至 **8 种**（新增 `s_curve` 优雅斜切、`orbit_2d` 围绕圆心环绕、`l_dogleg` 圆角折线平移、`spiral_pull` 对数螺旋拉远、`whip_pan` 甩镜横移带微幅呼吸缩放），导演模式由 5 种增至 **8 种**（新增 `rack_focus_shift` 景深焦点转移、`match_cut_hop` 动作接力匹配跳切、`reveal_pullback` 全景揭晓回拉），新增 `whip_snap` 与 `cinematic_breath` 速度曲线及独立 `focusPlane` 景深通道；
   - **3D 硬件 / 混合 Cycles 引擎扩展（[`scripts/blender/animation.py`](./scripts/blender/animation.py)）**：在 `spline`/`shallow_arc`/`linear_dolly` 基础上新增 **6 种** 物理 3D 运镜轨迹（`turntable_orbit` 360° 展示台环绕、`crane_pedestal` 摇臂升降俯仰、`macro_slider_parallax` 微距电控滑轨、`spiral_reveal` 对数螺旋揭幕、`rack_focus_static` 固定机位前/后景拉焦、`dolly_zoom_push` 希区柯克变焦推拉兼顾自动 `lens` 关键帧与视角透视补偿），全部支持无 Blender 纯 Python 求值测试；
   - **v3.3.1–v3.3.4 工程与兼容性加固**：`install` 采用同盘临时目录复制 + 泄漏自检通过后再原子切换（禁止覆盖活跃源码树，连续两次重命名失败保留备份，首步失败无残余空目录）；`plan.py` 对 `native_capture` 原生 PNG 序列逐帧计算内容摘要并严格校验 `motion_windows[].cadence` 枚举（`continuous_60hz` / `periodic_1hz`）；`assemble_edit.py` 将 3D 实际渲染摘要纳入母版视频缓存键；`animation.py` 共享初始焦距解析并解耦 `rack_focus_static`；`software_camera.mjs` 修复 `catmull_rom` `stagger_ratio` 时序；`verify_master_mp4.py` 向量化相位相关、按文件版本失效尺寸缓存并在 Gate 14 拒绝未知 `cadence`；`run_v31_falsepass_suite.py` 对齐 13 组完整回归；`requirements.lock` 补齐 `numpy`。

12. **v3.2.x Apple 光学运镜引擎、2.5D 景深质感与守卫加固（[`scripts/software_camera.mjs`](./scripts/software_camera.mjs)）**
   - 软件缩放默认采用**光学指数缩放（`scale_mode: "exponential"`）**，消除大倍率推拉前后快慢失衡；
   - 新增 WWDC18/23（Session 803 / 10158）阻尼谐振解析弹簧曲线（`apple_keynote_settle`、`apple_smooth`、`apple_snappy`、`apple_spring`）、固定窗或按段长比例（`stagger_ratio`）缩/移错轴制动、以及 `evaluateCameraParallax` 2.5D 玻璃视差/高光扫掠通道（停稳区严格归 `0° / 0 px/s`）；
   - `creative_brief_contract` 会在 QA 时实查 `available_assets` 文件在磁盘上的实时存在性并标明仅核验结构与素材存在性（视频语义一致性仍靠原速/盲审）；`plan.py` 补充排除 `.next`/`.nuxt`/`.vite`/`_site`/`_build`/`.turbo` 与自定义 `exclude_dirs`。

13. **分镜前创意选择：「同一卖点，三种拍法」（[`references/creative_approaches.md`](./references/creative_approaches.md)）**
   - 在查实产品证据与四张关键画面分镜之间增加多方案推演步骤：围绕同一功能与**同一可用素材池（三案均可执行）**提出 3 个在开场视角、揭示顺序或证明方式上真正不同的 3 句话方案，给出导演推荐与取舍理由并写入 `creative_brief.json`（含先见结果再揭原因、**动作接力**、声音先行、首尾回到同一场景 4 种参考拍法，共创交用户选、全自动自选执行）。

14. **v3.1.1 质检校准与轨迹核验**
   - `screen_motion_cadence_audit` 明确区分**容器帧率**、**测量窗口**、**ROI 有效变化帧比例**与**估算变化率（`active_ratio × container_fps`）**，避免把变化率误当成速度曲线合格结论；支持项目声明可跟踪对象与预期轨迹（`trajectory_checks`）定量校验起动/开始缩放/收稳时刻，审美节奏仍保留原速审片环节。

15. **纯软件独立相机轨道与四层分离编排（`scripts/software_camera.mjs`）**
   - 前期策划先回答核心三问：**“这条片给谁看？他原来遇到了什么麻烦？哪一刻能让他亲自看见或听见产品带来的差别？”** 不写死固定镜头数、片长或真人场景。
   - 将**相机（`camera_plan.json`）**、**光标/手势**、**UI 对象（`ui_choreography.json`）**与**状态/文案层**拆开独立导演，内置 5 种软件运镜模式（推近目标 `push_in_target`、沿对象跟拍 `follow_subject`、操作端移向结果端 `control_to_result`、固定近景看变化 `locked_closeup`、轻透视展示空间 `light_perspective`）。
   - 空间路径（`linear`/`arc`/`catmull_rom`）与速度曲线（`fluid_drift_chase_brake`/`fast_open_long_settle`/`asym_cruise`/`precision_dock`/`linear`/`hold`）及独立缩放窗（`zoom_window` / `zoom_speed_profile`）彻底解耦；运动段（含分段与路点计划）须声明 4 字段 `motion_contract`，缺失或时间越界在 CLI 与 QA 报告触发 `REVIEW` 并指明镜头与字段；`plan.py` 依赖图自动把外部 CSS/JS/字体/图片、采集脚本本地输入及显式 `dependencies` 纳入镜头/装配缓存键，并排除 `build/` 与临时文件。

16. **与 [`video-shotcraft`](https://github.com/Vincentwei1021/video-shotcraft)（Apache-2.0）的两处高价值衔接**
   - **分镜时按需借镜头语法**：不搬运上游 TSX 代码，按“起点看哪里 → 途中揭示什么 → 落点看清什么”参考卡片（如 `timeline-travel.md`）并用产品自身设计 token 适配。
   - **交付后可视化改图层**：`film.py export-workbench` 与 `film.py export-jianying` 直接从 `edit-plan.json` 输出**无字底片 + 可编辑标题层 + 独立音轨 + 烘焙/可编辑边界清单**；未安装工作台或剪映时标准流程完全独立可用。

17. **两类“假通过”精准拦截**
   - **60fps 成片、屏幕实际 20Hz**：既检查源 UI 序列，也在解码 MP4 中通过 2D 相位相关对齐移动中的手机/屏幕 ROI，精准抓出每 3 帧重复 1 次的伪流畅；同时放行“60Hz 顺滑播放头 + 1Hz 真实数字更新”的正常组合。
   - **剪后偷偷加响**：纯软件对比采用 `passthrough` 0.0 dB 直通，在剪前/剪后对齐同一段保留下来的有声内容，同时核验无损 WAV（±0.10 dB）与解码 AAC（±0.45 dB）、删除时长和剪点连续性，精准拦截“仅给剪后 +3 dB”。

18. **彻底清除通用层风扇硬编码，改为项目自声明质检契约**
   - 移除装配、混音、QA 中的风扇专属音效 ID、480 帧假设、固定避让窗口和屏幕坐标；
   - 镜头时长由分镜 `intent` / `max_duration_sec` 决定（已批准的约 `5.96s` C1 浅弧开场直接通过，未声明的超长镜头标 `REVIEW` 并导出定位帧，无意冻结照常检出）；
   - 新增 `qa_declarations`（明暗主题 `light/dark`、关键动作窗口 `motion_windows`、等增益校验 `same_gain_audit`、390px 抽帧 `legibility_checks`）。

19. **一个入口统一三类镜头（旧 `film.json` 原样兼容）**
   - `cycles_scene`（兼容旧 `hardware_macro` / `dual_device_studio`）：新增 **浅弧透视揭示（`shallow_arc`）** 与 **匀速直线滑轨（`linear_dolly`）** 运镜。
   - `web_capture`：内置 **60.000fps 单调虚拟帧钟**（接管 `performance.now` / `rAF` / `setTimeout` / CSS-WAAPI `birthVTime` + `static_root` 多文件托管），根治高 DPR 网页采集的 20Hz 三帧一跳卡顿；保留温度/倒计时等真实更新周期。
   - `native_capture`：直接导入原生桌面录屏（MP4/MOV/MKV）或外置帧序列，自动检查单调 PTS 时间戳、实际 CFR 帧率与音画同步偏差。
   - **真正按需依赖 Blender**：仅当计划包含 3D 镜头时才探测或启动 Blender，纯软件项目在无 Blender 环境（`APF_DISABLE_BLENDER=1`）下全链路跑通。
