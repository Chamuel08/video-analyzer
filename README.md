# Video Analyzer

码流可视化分析工具。输入 MP4/TS/MKV 或裸流，抽取 ES，
展示所用的编码算法工具、逐帧解码图与逐块叠加分析。

对标 [Elecard StreamEye](https://elecard.com/products/video-analysis/streameye-studio) 与
[ViCueSoft VQ Analyzer](https://medium.com/vicuesoft-techblog/vq-analyzer-guided-tour-in-loop-filtering-da04c311e60d)。

**形态**: PySide6 桌面应用 + Python 分析库 + CLI
**状态**: 规格设计完成，尚未开始实现

---

## 当前进展

本仓库目前只有 spec-kit 规格文档，无实现代码。

| 文档 | 内容 |
|---|---|
| [`.specify/memory/constitution.md`](.specify/memory/constitution.md) | 项目章程：8 条不可协商原则 |
| [`specs/ROADMAP.md`](specs/ROADMAP.md) | 四个版本的划分与跨版本不变量 |
| [`specs/001-avc-core-mvp/`](specs/001-avc-core-mvp/) | v0.1 完整规格（spec/plan/research/data-model/contracts/tasks，118 个任务） |
| [`specs/002-hevc-analysis/`](specs/002-hevc-analysis/) | v0.2 HEVC（spec + plan；research/tasks 待 v0.1 交付后细化） |
| [`specs/003-av1-analysis/`](specs/003-av1-analysis/) | v0.3 AV1（spec + plan） |
| [`specs/004-vvc-analysis/`](specs/004-vvc-analysis/) | v0.4 VVC（spec + plan） |

v0.2–v0.4 的 plan 已包含架构增量、Constitution Check、Phase 0 待验证项与风险表；
其 `research.md` 与 `tasks.md` 按 spec-kit 流程在各自阶段启动时产出。

从 [`specs/001-avc-core-mvp/tasks.md`](specs/001-avc-core-mvp/tasks.md) 的 T001 开始实施。

---

## 设计概要

三层解析架构，彼此独立可降级：

```
容器层   MP4·TS·MKV·裸流  →  ElementaryStream (Annex-B/OBU + 时间戳)
           │
   ┌───────┼────────────────┬──────────────────┐
   ▼       ▼                ▼                  ▼
语法层   自研比特流解析     像素层  FFmpeg     逐块层  参考软件/side data
NAL/参数集/slice header     单帧解码          CU 划分/MV/QP/工具标志
→ 语法树（含比特偏移）      → DecodedFrame    → BlockOverlay（标准无关）
   │                        │                  │
   └────────────────────────┴──────────────────┘
                            ▼
              索引 + 缓存 + 会话状态（按需加载）
                            ▼
              ┌─────────────┴──────────────┐
              ▼                            ▼
        PySide6 GUI                   CLI + 导出
        （薄展示层）              JSON / YUView CSV / PNG
```

分层的理由写在章程里，简要说：语法层不依赖解码，所以坏流也能分析；
容器与 ES 解耦，所以新增容器不动分析器；外部工具包在 adapter 后面，
所以缺 FFmpeg 也能启动。

## 版本路线

**H.264 由 FFmpeg 完全支持，其余标准从开源软件获取。**

| 版本 | 标准 | 逐块数据来源 | 集成方式 | 状态 |
|---|---|---|---|---|
| v0.1 | H.264/AVC | FFmpeg side data（`export_mvs` + `venc_params`） | 子进程 | ✅ 本机实测可用 |
| v0.2 | HEVC/H.265 | libde265 `internal` 的 `de265_internals` API | C API 绑定 | ✅ API 已核实 |
| v0.3 | AV1 | libaom `examples/inspect.c` → JSON | 子进程 | ✅ 源码已确认 |
| v0.4 | VVC/H.266 | VTM `D_BLOCK_STATISTICS_*` → VTMBMS 文本 | 子进程 | ✅ 源码已确认 |

四标准的语法层都可用 `ffmpeg -bsf trace_headers` 做正确性比对基准
（CBS 含 h264/h265/h266/av1 语法模板）。差异全在逐块层：H.264 有现成 side data，
其余三个引入开源软件——**四条路都已核实到接口级，无需自己打补丁**。

依据见 [research.md §3–4](specs/001-avc-core-mvp/research.md)，均为源码级核对或本机实测。

## 明确不做

编码/转码、客观质量指标（PSNR/SSIM/VMAF）、传输流合规校验（TR 101 290）、
网络流实时抓取、MPEG-2/VP9/AVS3/APV。理由见 [ROADMAP](specs/ROADMAP.md)。

---

## 安装

前置：Python 3.11+、FFmpeg 8.x 在 PATH 中。

```bash
pip install -e .                      # 核心：CLI + 语法层 + 统计
pip install -e ".[gui]"               # 加图形界面
pip install -e ".[gui,blocks]"        # 加逐块叠加分析（推荐）
```

依赖是分层的，缺哪个只影响对应功能 —— `va doctor` 会如实列出可用性：

| 依赖 | 缺失时受影响的功能 |
|---|---|
| FFmpeg | 容器解封装、像素解码、逐块分析（**语法层与工具识别不受影响**） |
| PySide6 + pyqtgraph | 仅图形界面；CLI 全部可用 |
| PyAV | 仅逐块叠加、宏块详情、YUView CSV 导出 |

PyAV 是逐块分析的额外依赖：MV 与块级 QP 存在 libavcodec 的 side data 结构里，
而 ffprobe 只报 side data 类型不导出内容（实测 8.0.1）。

搭建与验收步骤见
[`specs/001-avc-core-mvp/quickstart.md`](specs/001-avc-core-mvp/quickstart.md)。
