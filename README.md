# `apple-product-film` v3.6.1 — 硬件 / 纯软件 / 软硬联动统一 16:9 横屏 60fps 产品宣传片技能包

简体中文 | [English](./README.en.md)

一套兼容 **Antigravity**、**OpenAI Codex** 与 **Claude Code** 的独立可安装 Agent Skill。通过**唯一公开入口 [`scripts/film.py`](./scripts/film.py)**、**统一 60/1 fps & 48 kHz 帧时钟**与**三态自动化质检（`PASS / REVIEW / FAIL`）**，制作苹果发布会级 **1080p 60fps BT.709** 产品宣传片。

无论目标产品是**物理 3D 硬件**、**纯软件/桌面应用（零 Blender）**还是**软硬联动设备**，所有镜头共用同一张 `edit-plan.json` 与 `edit_frame_map.json`，并支持交付后在浏览器动效工作台（[`video-shotcraft`](https://github.com/Vincentwei1021/video-shotcraft)）与 Windows 剪映中继续修改标题与图层。

---

## v3.1 核心架构：三源合一、按需 3D、防假通过质检

```
                      ┌──────────────────────────┐
                      │   film.json + copy.json   │
                      │  (schema 3.0 / 3.1 兼容)  │
                      └────────────┬─────────────┘
                                   ▼
                      ┌──────────────────────────┐
                      │  scripts/film.py (单一入口) │
                      │  edit-plan.json (60fps)  │
                      └────┬───────┬────────┬────┘
                           │       │        │
        ┌──────────────────┘       │        └──────────────────┐
        ▼                          ▼                           ▼
┌──────────────────┐    ┌─────────────────────┐    ┌──────────────────────┐
│  cycles_scene    │    │     web_capture     │    │    native_capture    │
│ Blender OptiX+AgX│    │ 60Hz 单调虚拟帧钟采集 │    │ 原生录屏/序列导入审计 │
│ EXR + Cryptomatte│    │ (零 Blender 依赖)    │    │ PTS/CFR/音画同步核验 │
└────────┬─────────┘    └──────────┬──────────┘    └───────────┬──────────┘
         └─────────────────────────┼───────────────────────────┘
                                   ▼
         ┌───────────────────────────────────────────────────────┐
         │  透明 RGBA 图层 (behind_subject / bento / foreground)   │
         │  48 kHz 音频 (bgm_foley 拟音避让 / passthrough 0dB直通) │
         │  单代无损装配 -> Master MP4 + Foley MP4 + 无字 Clean Plate │
         └─────────────────────────┬─────────────────────────────┘
                                   ▼
         ┌───────────────────────────────────────────────────────┐
         │      按项目执行三态 QA (PASS / REVIEW / FAIL)             │
         │  · 严格帧数/CFR/4项BT.709/+faststart/-xerror           │
         │  · 意图驱动镜头时长 + 无意冻结定位 + 390px 移动端抽检    │
         │  · ROI对齐 20Hz假流畅拦截 + 无损WAV/AAC剪后+3dB偷响拦截 │
         └──────────────┬────────────────────────┬───────────────┘
                        ▼                        ▼
              video-shotcraft 工作台        Windows 剪映草稿
            (无字底片 + 可编辑标题/图层)      (底片/字幕/音频多轨)
```

### 当前能力速览（v3.6.1）

- **三源合一**：`cycles_scene`（Blender OptiX + AgX + 32 位 Cryptomatte，14 种 3D 运镜）、`web_capture`（60.000fps 单调虚拟帧钟，零 Blender）、`native_capture`（按实际选中半开区间、流起点与时间基精确核验 PTS/CFR/音画同步，原子替换保护旧帧，严格布尔例外开关）共用一张 `edit-plan.json` 帧时钟；
- **逐 clip 软转场**：`transition_in`（`dissolve` / `fade` / `fade_black` / `fade_white`）+ `tail_hold_frames` 冻帧补齐，成片保持帧精确；
- **穿屏序列完整性**：`portal-bridge` 严格按模板校验从 1 起的连续编号（拒绝断帧、缺首帧、损坏图片、多模板歧义，忽略杂图；支持 `--pat-a/--pat-b` 透传、双向自动模板及清单/显式尾帧校验）；
- **软件相机局部倍率覆写**：`software_camera.mjs` 支持 segment 与出发 waypoint 双向局部 `scale_mode`（`linear` ↔ `exponential`）覆盖，未知值报错并定位配置路径；
- **精确工具链探测**：`detect_toolchain.py` 按 FFmpeg 编解码器名精确匹配（不把 `libx264rgb` 误判为 `libx264`），区分 EXR 读写与音频 `aac`（`assemble`），`stage_readiness` 保持严格布尔值并附 `stage_status`/`track_ready`；
- **并行渲染**：`film.py render --workers <N>` 多 GPU worker 并行调度，缺少 `observed_state` 的旧缓存自动识别重渲；
- **防假通过质检**：三态 `PASS / REVIEW / FAIL` 门禁覆盖帧时钟、状态连续性（拒绝计划值自证）、音频卡点互相关（可辨 50 ms 双峰）、逐帧边距与同增益直通；
- **创意导演规范**：三问 brief → 同一卖点三种拍法 → 四关键帧 390px 门禁 → 运镜 / 速度曲线 / 四层编排契约，附克制法则（`KEEP_AS_IS`）与四遍原速审片；
- **交付后可编辑**：自动发布无字底片，并可导出 video-shotcraft 工作台与 Windows 剪映草稿。

> 完整版本史（v3.6.1 → v3.1 基线，按版本倒序）见 [`CHANGELOG.md`](./CHANGELOG.md)。
---

---

## 快速安装与上手（Windows PowerShell）

### 0. 干净安装到隔离目录（含防泄漏自检）
```powershell
python scripts/film.py install --dest <目标skills目录> --force
```

### 轨道 A：纯软件宣传片（`examples/wavetrim`，24 秒，零 Blender）
```powershell
# 1. 检查纯软件工具链（自动跳过 Blender）
$env:APF_DISABLE_BLENDER='1'
python scripts/film.py check --track software

# 2. 生成可再分发 48 kHz 同增益 24 秒原声（剪前 4.75s + 剪后 3.04s，0.0 dB 差值）
python examples/wavetrim/sources/generate_studio_take.py

# 3. 规划 -> 60Hz 无字底片采集（含真实 PCM 波峰收束）-> 透明品牌层 -> 1080p60 BT.709 装配 -> 技术 QA
python scripts/film.py build         --project examples/wavetrim/film.json --out build/wavetrim
python scripts/film.py build-overlay --project examples/wavetrim/film.json --out build/wavetrim
python scripts/film.py build-edit    --project examples/wavetrim/film.json --out build/wavetrim
python scripts/film.py qa            --project examples/wavetrim/film.json --out build/wavetrim --label delivery

# 4. （可选）导出至 video-shotcraft 工作台或 Windows 剪映二次改标题/移图层/改相机轨
python scripts/film.py export-workbench --project examples/wavetrim/film.json --out build/wavetrim --export-out build/wavetrim/workbench_project
python scripts/film.py export-jianying  --project examples/wavetrim/film.json --out build/wavetrim --export-out build/wavetrim/jianying_draft --draft-name WaveTrim_24s_60fps
```

### 轨道 B：纯硬件外观与软硬联动（`examples/fan`，8 秒，Cycles OptiX + Cryptomatte）
```powershell
# 1. 检查硬件/联动工具链（纯硬件可用 --track hardware；软硬联动用 --track hybrid）
$env:APF_DISABLE_BLENDER=$null
python scripts/film.py check --track hybrid

# 2. 规划 -> UI 采集 -> 分批 Cycles 渲染 -> 32 位遮罩与透明排版 -> 混音装配 -> QA
python scripts/film.py plan          --project examples/fan/film.json --out build/fan_run
python scripts/film.py capture       --project examples/fan/film.json --out build/fan_run
python scripts/film.py build         --project examples/fan/film.json --out build/fan_run --shot macro_press --batch-size 40
python scripts/film.py build         --project examples/fan/film.json --out build/fan_run --shot dual_studio --batch-size 40
python scripts/film.py build-overlay --project examples/fan/film.json --out build/fan_run
python scripts/film.py build-edit    --project examples/fan/film.json --out build/fan_run --bgm <你的音乐.mp3>
python scripts/film.py qa            --project examples/fan/film.json --out build/fan_run --label delivery
```

### 运行完整回归测试套件
```powershell
# 8 秒旧版风扇 12 组正反例回归（检查示例工程兼容性）
python scripts/run_qa_suite.py --build build/fan_run --project examples/fan/film.json --out build/qa_suite_fan

# 13 组防误放行与原生录屏回归（缺 WaveTrim 母版时默认报错退出，快跑可加 --allow-partial）
python scripts/run_v31_falsepass_suite.py --wavetrim-build build/wavetrim --out build/qa_suite_v31
```

---

## 三类产品轨道与已验证示例

| 产品类型 | 唯一入口命令轨道 | 需要 Blender？ | 本仓库已实际验证的示例 |
| --- | --- | --- | --- |
| **纯软件 / 桌面应用** | `film.py check --track software` → `web_capture` / `native_capture` | **不需要**（支持 `APF_DISABLE_BLENDER=1`） | [`examples/wavetrim/`](./examples/wavetrim/ASSETS.md)（24 秒波形剪辑器，16/16 QA PASS）；[`examples/tuner/`](./examples/tuner/ASSETS.md)（**6 秒 `PitchLock` 吉他调音器**，验证三案推演 + 光学指数运镜 + 2.5D 玻璃景深，17/17 QA PASS） |
| **纯硬件外观展示** | `film.py check --track hardware` → `cycles_scene`（14 种 3D 运镜，含 `horizon_roll_settle` / `edge_skim_macro` / `dolly_zoom_push` 等） | **需要**（Blender 4.5 OptiX + AgX） | [`examples/fan/`](./examples/fan/ASSETS.md) 中的 `macro_press` 微距镜头，及本地 60 秒旗舰冷启动 C1 5.96s 浅弧外观开场基准 |
| **软硬联动设备** | `film.py check --track hybrid` → `cycles_scene` + `web_capture` + 32 位 Cryptomatte | **需要**（Blender 4.5 OptiX + AgX） | [`examples/fan/`](./examples/fan/ASSETS.md)：**8 秒智能风扇软硬联动**（旧版 `v3.0` 契约零改动兼容，12/12 回归 PASS） |

---

## 目录导航

- [`SKILL.md`](./SKILL.md)：面向智能体的完整 v3.6.1 制片规范、三源路由、跨镜头状态与音画防误判门禁、四遍原生审片与独立盲审准则
- [`schemas/film.schema.json`](./schemas/film.schema.json)：支持 `cycles_scene` / `web_capture` / `native_capture` 与 `qa_declarations` 的统一契约 Schema（`schema_version` 3.0 / 3.1）
- [`scripts/film.py`](./scripts/film.py)：唯一公开 CLI 入口
- [`CHANGELOG.md`](./CHANGELOG.md)：按版本倒序的完整版本史（v3.6.1 → v3.1 基线）
- [`references/camera_trajectories.md`](./references/camera_trajectories.md) · [`references/render_contract.md`](./references/render_contract.md) · [`references/marcom_art_direction.md`](./references/marcom_art_direction.md) · [`references/creative_approaches.md`](./references/creative_approaches.md) · [`references/software_canvas_film.md`](./references/software_canvas_film.md) · [`references/hybrid_webgl_shaders.md`](./references/hybrid_webgl_shaders.md)：运镜轨迹图谱、渲染契约、创意推演、镜头美术规范与纯软件画布指南
- [`examples/fan/`](./examples/fan/ASSETS.md)：8 秒智能风扇软硬联动示例（保留旧 `v3.0` 契约零改动兼容）
- [`examples/wavetrim/`](./examples/wavetrim/ASSETS.md)：24 秒 `WaveTrim` 纯软件桌面波形音频剪辑器示例（零 Blender、可交互网页应用、同增益直通、真实 PCM 波峰收束品牌落版）
- [`examples/tuner/`](./examples/tuner/ASSETS.md)：6 秒 `PitchLock` 吉他调音器纯软件示例（零 Blender、完整三案推演 `creative_brief.json` 与声音先行原速小样）

## 环境要求与上游致谢

- **基础依赖（所有轨道）**：Python 3.10+（`numpy`, `Pillow`）、Node.js 20+、Google Chrome / Edge、FFmpeg & ffprobe（含 `libx264`、`aac`、`ebur128`）。
- **仅 3D 轨道额外需要**：Blender 4.5 LTS（支持 `OptiX` GPU 与 `AgX`）。纯软件与原生录屏项目**无需安装 Blender**。
- **上游参考与许可**：工程基线源自 [`libird259/-skill@v3.0.1`](https://github.com/libird259/-skill/tree/v3.0.1)（MIT License）；分镜镜头卡语法参考与动效工作台接口兼容 [`Vincentwei1021/video-shotcraft`](https://github.com/Vincentwei1021/video-shotcraft)（v1.0.0，Apache-2.0 License，Copyright 2026 Wei Yihao）。本仓库未复制上游 Remotion TSX 源码。

## AI 协作者

本仓库由以下 AI 模型协同参与开发与文档撰写：

| 模型 | 厂商 |
|---|---|
| Claude Opus 5.5 | Anthropic |
| GPT-6.3Astra | OpenAI |
| Gemini 4 Neon | Google |
| Gemini 4 Hydrogen | Google |

## 开源协议

MIT License
