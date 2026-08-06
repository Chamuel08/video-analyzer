# Implementation Plan: v0.1 核心框架 + H.264/AVC 分析

**Branch**: `001-avc-core-mvp` | **Date**: 2026-07-31 | **Spec**: [spec.md](./spec.md)

**Input**: Feature specification from `specs/001-avc-core-mvp/spec.md`

## Summary

交付一个 **PySide6 桌面分析器**，输入 MP4/TS/MKV/裸流，抽取 H.264 ES，
并以四类视图呈现分析结果：**语法结构树**、**逐帧解码图 + 逐块叠加**、
**编码工具清单**、**码率/QP 统计图**。同时提供等价能力的 CLI 与 JSON/CSV 导出。

架构为三层解析，彼此独立可降级（章程 II）：

```
容器层  demux/          MP4·TS·MKV·裸流  →  ElementaryStream (Annex-B + 时间戳)
                                              │
        ┌─────────────────────────────────────┼─────────────────────────────┐
        ▼                                     ▼                             ▼
语法层  syntax/                         像素层  adapters/ffmpeg        逐块层  adapters/ffmpeg
自研比特流解析器                        FFmpeg 解码单帧               side data: MV + venc_params
NAL/SPS/PPS/SliceHeader/SEI            → DecodedFrame                → BlockInfo[]
→ SyntaxNode 树 (含比特偏移)                                          → BlockOverlay
→ CodingToolReport                                                    (通用图元, 与标准解耦)
        │                                     │                             │
        └─────────────────────────────────────┴─────────────────────────────┘
                                              ▼
                          core/session  —  索引 + 缓存 + 状态
                                              ▼
                      ┌───────────────────────┴──────────────────┐
                      ▼                                          ▼
                  gui/ (PySide6)                            cli/ + export/
              薄展示层，无业务逻辑                      JSON + YUView CSV + PNG
```

v0.1 只做 H.264 的技术依据见 [research.md §3.4](./research.md)：
H.264 是唯一能纯靠 FFmpeg 打通语法/像素/逐块三层的标准（HEVC/AV1/VVC 的
`export_mvs` 与 `venc_params` 均实测不可用），故用它把框架跑通，
后续标准通过新增 adapter 接入。

## Technical Context

**Language/Version**: Python 3.11+（本机 3.14.0 可用；下限设 3.11 以便兼容常见环境）

**Primary Dependencies**:

| 依赖 | 用途 | 备注 |
|---|---|---|
| `PySide6` | GUI（QGraphicsView 叠加渲染、QDockWidget 布局、QAbstractItemModel 懒加载语法树） | LGPL，选型理由见 research §5 |
| `numpy` | 像素平面与逐块数组运算、叠加层预渲染 | |
| `pyqtgraph` | 帧大小柱状图 / QP 曲线（原生 Qt 后端，比 matplotlib 交互流畅） | 依赖 numpy + PySide6 |
| `pydantic` v2 | 数据模型定义与 JSON 序列化 | 与 contracts 的 JSON Schema 对齐 |
| `jsonschema` | 契约校验（测试用） | |
| FFmpeg CLI 8.x | 容器解封装、单帧解码、逐块 side data 提取 | **外部进程**，非 Python 绑定 |

**为什么用 FFmpeg CLI 而非 PyAV**：章程 IV.2 要求外部工具缺失时优雅降级。
CLI 形式下"工具不存在"是可检测的启动期条件，而 PyAV 是 import 期硬依赖，
缺失会导致整个应用无法启动。代价是进程启动开销与需解析结构化输出
（用 `-of json` 而非 stderr 文本，满足章程 IV.4）。

**Storage**: 纯文件。输入为用户媒体文件；中间产物（抽取的 ES、单帧解码 YUV、
side data JSON）写入会话临时目录，退出时清理；导出物由用户指定路径。
配置为 `~/.config/video_analyzer/config.toml`（含缓存上限、外部工具路径）。

**Testing**: `pytest`。测试码流由 `scripts/gen_fixtures.py` 用 ffmpeg + x264 生成
（章程 VII.2，不依赖外网）。GUI 用 `pytest-qt` 做关键交互的冒烟测试。

**Target Platform**: macOS darwin/arm64 为主力开发与验证平台；
代码不使用平台特定 API，Linux/Windows 可运行但 v0.1 不做验证承诺。

**Project Type**: 单体桌面应用 + 库 + CLI（单 Python 包，GUI 为可选入口）

**Performance Goals**（对应 spec SC-002/003/009/010）:
- 1080p/3000 帧首帧可见 ≤ 5s；UHD/3000 帧 ≤ 15s
- 同 GOP 内帧跳转 ≤ 0.5s；跨 GOP ≤ 2s
- 常驻内存 ≤ 2GB（浏览 500 帧后）
- UI 响应延迟 ≤ 200ms，长任务可取消

**Constraints**:
- 索引必须增量、可中断（章程 VI.1）
- 逐块与像素数据按需加载，不做全流预解析（章程 VI.2）
- 帧缓存与逐块缓存有显式 LRU 上限（章程 VI.3）
- 解析/解码在 worker 线程，UI 线程不做重活（章程 V.2）

**Scale/Scope**: 单流分析；目标素材上限 UHD / 10 万帧。
v0.1 代码量预估 ~8000 行（含测试），45 个 FR，7 个用户故事。

## Constitution Check

*GATE: Phase 0 研究前必须通过；Phase 1 设计后需复查。*

| 条款 | 设计中的落点 | 结论 |
|---|---|---|
| **I. 解析真实性优先** | 所有模型含 `source: SourceKind` 字段；`SyntaxNode` 强制带 `bit_offset`/`bit_length`；`BlockInfo` 不可得字段为 `None` 而非默认值；UI 在数据缺失时显示"不可用"占位而非空白或零值；SC-004 用 `trace_headers` 逐元素比对自证解析正确性 | ✅ PASS |
| **II. 语法层与像素层分离** | `syntax/` 包不 import `adapters/`；语法层解析只消费 `ElementaryStream` 字节；解码失败在 `DecodedFrame.error` 标记，session 仍持有完整语法树；US2/US3 的验收场景显式覆盖坏流 | ✅ PASS |
| **III. 容器与 ES 解耦** | `demux/` 唯一产物为 `ElementaryStream`；`syntax/` 与 `adapters/` 只依赖该类型，不知容器类型；FR-004 提供 ES 导出以供第三方交叉验证 | ✅ PASS |
| **IV. 外部工具适配器隔离** | FFmpeg 调用仅出现在 `adapters/ffmpeg/`；adapter 返回本仓库 pydantic 模型；`adapters/registry.py` 启动期探测可用性与版本，缺失时注册为 unavailable 并由 UI 提示（FR-044/SC-011）；所有 FFmpeg 输出走 `-of json` 结构化通路，`trace_headers` 文本仅用于测试比对 | ✅ PASS |
| **V. GUI 不承载业务逻辑** | 分层顺序为 `core` → `cli`/`export` → `gui`；`gui/` 可 import `core/`，反向禁止（由 import 边界测试断言）；所有分析能力在 CLI 有等价入口（FR-040）；耗时操作走 `QThreadPool` worker，视图状态可序列化 | ✅ PASS |
| **VI. 大流可承受** | 两阶段：`IndexBuilder` 只扫 NAL 边界 + 解析 slice header（不解码），产出 `FrameIndexEntry[]`，分块 yield 进度且响应取消；帧与逐块数据由 `LruCache` 按需加载，容量来自配置 | ✅ PASS |
| **VII. 测试与契约** | `contracts/` 下 4 个 JSON Schema + schema 校验测试；`scripts/gen_fixtures.py` 生成全部测试码流；SC-004 已知答案比对；SC-006 覆盖 4 类坏流 | ✅ PASS |
| **VIII. 中文优先** | `gui/i18n/labels.py` 集中管理中文文案与语法元素中文注释表；JSON 字段名与日志键为英文 | ✅ PASS |

**Phase 1 复查结论**（data-model.md 与 contracts 完成后）：无新增违规，无需 Complexity Tracking 条目。

## Project Structure

### Documentation

```text
specs/001-avc-core-mvp/
├── spec.md              # 功能规格（已完成）
├── plan.md              # 本文件
├── research.md          # 技术调研与本机实测结论（已完成）
├── data-model.md        # 实体定义与关系
├── quickstart.md        # 验证场景与上手步骤
├── contracts/
│   ├── stream-analysis.v1.schema.json   # 导出 JSON 契约（FR-037）
│   ├── block-info.v1.schema.json        # 逐块数据内部契约
│   ├── coding-tools.v1.schema.json      # 工具清单契约（FR-015/016）
│   ├── yuview-stats-csv.md              # YUView CSV 导出格式约定（FR-038）
│   └── cli-contract.md                  # CLI 命令与退出码（FR-040）
├── checklists/
│   └── requirements.md  # spec 质量检查表
└── tasks.md             # Phase 2 产物（由 /speckit.tasks 生成）
```

### Source Code

```text
video_analyzer/
├── pyproject.toml
├── analyze.py                     # 根入口（GUI）
├── src/video_analyzer/
│   ├── models/                    # 纯数据模型，不含逻辑（pydantic）
│   │   ├── enums.py               # SourceKind, NalType, FrameType, MbType, OverlayKind
│   │   ├── stream.py              # MediaSource, ElementaryStream, TrackInfo
│   │   ├── syntax.py              # NalUnit, SyntaxNode, ParameterSet
│   │   ├── tools.py               # CodingToolReport, ToolEvidence
│   │   ├── frame.py               # FrameIndexEntry, DecodedFrame
│   │   ├── blocks.py              # BlockInfo, MotionVector, BlockOverlay, OverlayPrimitive
│   │   ├── stats.py               # StreamStatistics, GopSummary
│   │   └── issues.py              # AnalysisIssue, Severity
│   ├── demux/                     # 容器层（章程 III）
│   │   ├── base.py                # Demuxer 协议 → ElementaryStream
│   │   ├── probe.py               # 容器/编码格式探测
│   │   ├── ffmpeg_demux.py        # MP4/TS/MKV 经 adapter 抽取 ES
│   │   ├── annexb.py              # 裸流直读 + AVCC→Annex-B 转换
│   │   └── ts_continuity.py       # continuity_counter 检查（FR-006）
│   ├── syntax/                    # 语法层（自研，不依赖外部工具）
│   │   ├── bitreader.py           # RBSP 提取（去 emulation prevention）+ ue/se/u(n)
│   │   ├── nal_scanner.py         # NAL 边界扫描（起始码竞争处理）
│   │   ├── h264/
│   │   │   ├── sps.py             # SPS + VUI + HRD
│   │   │   ├── pps.py
│   │   │   ├── slice_header.py
│   │   │   ├── sei.py             # 已知类型解析，未知类型存原始字节
│   │   │   ├── scaling_list.py
│   │   │   └── tools.py           # 参数集 → CodingToolReport（FR-014）
│   │   ├── tree.py                # SyntaxNode 树构建
│   │   └── errors.py              # 结构化解析错误（FR-011）
│   ├── adapters/                  # 外部工具隔离（章程 IV）
│   │   ├── registry.py            # 可用性探测 + 版本断言 + 降级
│   │   └── ffmpeg/
│   │       ├── runner.py          # 子进程封装（超时/取消/错误）
│   │       ├── probe.py           # ffprobe -of json
│   │       ├── decode.py          # 单帧解码 → DecodedFrame
│   │       └── blockdata.py       # export_mvs + venc_params → BlockInfo[]
│   ├── core/
│   │   ├── session.py             # AnalysisSession：状态中枢
│   │   ├── index_builder.py       # 增量索引，可中断（章程 VI.1）
│   │   ├── frame_locator.py       # 随机访问：回溯最近 IDR（FR-019）
│   │   ├── cache.py               # LruCache，容量上限（章程 VI.3）
│   │   ├── overlay_builder.py     # BlockInfo[] → BlockOverlay（标准无关）
│   │   └── statistics.py          # StreamStatistics 计算
│   ├── export/
│   │   ├── json_export.py         # FR-037
│   │   ├── yuview_csv.py          # FR-038（须保证 POC+type 行连续）
│   │   └── png_export.py          # FR-039
│   ├── cli/
│   │   └── main.py                # va analyze / va export（FR-040）
│   └── gui/                       # 薄展示层（章程 V）
│       ├── app.py                 # QApplication 启动 + 依赖检查提示
│       ├── main_window.py         # QMainWindow + QDockWidget 布局
│       ├── workers.py             # QThreadPool 任务封装
│       ├── i18n/labels.py         # 中文文案 + 语法元素中文注释表
│       ├── views/
│       │   ├── picture_view.py    # QGraphicsView 解码图 + 缩放平移
│       │   ├── overlay_layer.py   # 叠加层渲染（整层 QImage 预渲染）
│       │   ├── thumbnail_bar.py   # 缩略图导航（异步生成）
│       │   ├── syntax_tree.py     # QAbstractItemModel 懒加载
│       │   ├── tools_panel.py     # 编码工具清单
│       │   ├── stats_view.py      # pyqtgraph 柱状图 + QP 曲线
│       │   ├── block_detail.py    # 点击宏块的属性明细
│       │   └── issues_panel.py    # AnalysisIssue 列表
│       └── state.py               # 可序列化视图状态（章程 V.3）
├── scripts/
│   └── gen_fixtures.py            # 生成测试码流（含坏流）
└── tests/
    ├── conftest.py
    ├── contract/                  # schema 校验
    ├── unit/                      # bitreader/nal_scanner/sps/pps/tools/cache
    ├── integration/
    │   ├── test_trace_headers_parity.py   # SC-004 逐元素比对
    │   ├── test_tool_discrimination.py    # SC-005 对照码流
    │   ├── test_corrupt_streams.py        # SC-006 坏流
    │   └── test_import_boundaries.py      # 章程 V.1 分层断言
    └── gui/                       # pytest-qt 冒烟
```

**Structure Decision**: 单 Python 包 `src/video_analyzer/`，按**架构层**而非按功能分目录。
选此布局的原因是章程有三条硬性隔离要求（II 语法/像素分离、III 容器解耦、IV adapter 隔离），
目录边界与这些隔离一一对应后，违规可用 import 边界测试自动检出
（`tests/integration/test_import_boundaries.py`）。

`h264/` 作为 `syntax/` 的子目录而非顶层，是为后续版本预留 `syntax/hevc/`、`syntax/av1/`、
`syntax/vvc/` 的对称位置；`bitreader.py`、`nal_scanner.py`、`tree.py` 是跨标准共用部分。

## 实施阶段

按依赖顺序分阶段，每阶段结束都有可验证产物。用户故事顺序为
**US1 → US2 → US3 → US4 → US5 → US6 → US7**，与 spec 优先级一致。

| 阶段 | 内容 | 产物与验证 |
|---|---|---|
| **P1 基建** | 包骨架、pyproject、adapter registry、fixture 生成脚本 | `pytest` 可跑；`gen_fixtures.py` 产出全部测试码流；FFmpeg 缺失时 registry 正确降级 |
| **P2 基础层** | models 全套、bitreader、nal_scanner、contracts schema | 单测覆盖 bitreader 的 ue/se 与 emulation prevention；schema 校验测试通过 |
| **P3 US1** | demux 四种输入 + ES 导出 + TS 连续性 | 四类输入均可抽 ES，导出物经 ffprobe 校验（SC-001） |
| **P4 US2** | SPS/PPS/slice header/SEI 解析 + 语法树 + 错误处理 | 与 `trace_headers` 逐元素比对零差异（SC-004）；坏流不崩溃（SC-006） |
| **P5 US3** | 工具识别 + 工具面板 | 6 组对照码流正确区分（SC-005） |
| **P6 索引与会话** | index_builder、frame_locator、cache、session | 首帧时间与跳转时间达标（SC-002/003）；内存有界（SC-009） |
| **P7 GUI 骨架 + US4** | main_window、picture_view、thumbnail_bar、syntax_tree、workers | 逐帧浏览可用；UI 响应达标且可取消（SC-010） |
| **P8 US5** | blockdata adapter、overlay_builder、overlay_layer、block_detail | MV/QP 叠加数值与来源一致（SC-007） |
| **P9 US6** | statistics + stats_view + 视图联动 | 统计图可点击跳转，万帧流交互流畅 |
| **P10 US7** | JSON/CSV/PNG 导出 + CLI | JSON 过 schema；CSV 可被 YUView 加载（SC-008） |

**最小可演示切片**：P1→P4 即可交付一个有价值的语法层分析器（无 GUI，CLI 导出 JSON），
这也是章程 II 分层设计的直接收益。

## 关键风险与缓解

| 风险 | 影响 | 缓解措施 |
|---|---|---|
| **UHD 叠加渲染过慢** — Python 侧为 8160 个宏块逐个构造 QGraphicsItem 不可行 | US5 在 UHD 上不可用 | 叠加层整层预渲染为单个 `QImage`（numpy 直接写像素），作为一个 item 贴到场景；点击命中用坐标反算宏块索引而非 item 命中测试 |
| **单帧随机访问需回溯 IDR** — 长 GOP 流跳转慢 | SC-003 不达标 | 索引期记录每个 IDR 的字节偏移；跳转时用 `-ss` 定位 + 从 IDR 前向解码；解码结果入 LRU 缓存，相邻帧访问命中 |
| **FFmpeg 进程启动开销** — 每帧一次进程调用开销累积 | 逐帧浏览卡顿 | 单次调用解码一段连续帧（GOP 粒度）而非单帧；结果批量入缓存 |
| **`venc_params` 逐块 QP 格式未验证细节** — 已确认 side data 存在，但字段布局需实现时确认 | US5 的 QP 热力图 | P8 开始前先做 spike 验证字节布局；若不可用则降级为 slice QP（章程 I：标注为 slice 级而非块级，不伪装精度） |
| **自研解析器与标准的偏差** | 数据不可信，违反章程 I | SC-004 的 `trace_headers` 逐元素自动比对作为 CI 门禁；差异必须为 0 |
| **PySide6 打包体积与分发** | 分发困难 | v0.1 不承诺打包分发，以源码 + `pip install -e .` 运行；打包留待后续版本 |
| **多 SPS/PPS id 复用** | 帧关联到错误参数集，逐帧数据全错 | 参数集按 (id, 版本序号) 存储，`FrameIndexEntry` 记录引用的版本序号而非仅 id；单测覆盖 id 重定义场景 |
| **逐块 adapter 接口过度贴合 FFmpeg** — v0.1 只有 FFmpeg 一个来源，接口容易被其 side data 形态带偏，导致 v0.2+ 接入外部工具时需重构 | 后续三个标准的接入成本，v0.2 的 SC-204 直接度量 | 见下节的接口设计约束 |

### 逐块 adapter 接口的前瞻性约束

v0.1 只有一个逐块来源（FFmpeg side data），但后续三个标准的取数机制已调研清楚
（[research.md §4](./research.md)），形态差异很大：

| 标准 | 工具 | 集成方式 | 输出形态 |
|---|---|---|---|
| H.264 | FFmpeg | 子进程 | 二进制 side data |
| HEVC | libde265 `internal` | **`ctypes` 绑定 C API** | 数组 (SoA)，可直接喂 numpy |
| AV1 | libaom `inspect` | 子进程 | JSON（含枚举名→整数映射表） |
| VVC | VTM | 子进程 | VTMBMS 文本（按 POC 分组，可 seek） |

**注意 HEVC 那一行**：它是 C API 绑定而非子进程，与其余三个形态完全不同。
这是最容易把 v0.1 接口带偏的地方——若基类协议里出现命令行参数、
临时文件路径、子进程超时这类概念，v0.2 就得重构 `adapters/base`。

为避免这种返工，`adapters/base.py` 与 `adapters/ffmpeg/blockdata.py` 必须满足：

1. **接口签名以帧为单位且与集成方式无关**：
   `get_blocks(es, frame_number) -> BlockInfoSet`。
   不暴露"一次调用取多帧"或"全流解析"的形态——AV1 的 `--limit`、
   VTM 的 POC seek、libde265 的逐图像 API 都是单帧粒度可用的。
   **协议层不得出现子进程相关参数**（命令行、超时、临时目录），
   这些属于 `adapters/ffmpeg/runner.py` 的实现细节
2. **返回本仓库模型而非工具原始结构**（章程 IV.1），
   枚举值必须映射到 `MbType` 等本仓库枚举而非透传工具内部编号
3. **图元种类不设上限**：`OverlayPrimitive` 需能表达标量块、矢量、**线段、多边形、
   仿射控制点**——VTMBMS 的八种类型已证明这五类都会用到
   （多边形用于 GPM 几何划分，仿射控制点用于 Affine）。
   v0.1 虽只用到前三类，但六个变体的类型定义现在就写全（T019）
4. **版本断言走 registry 的"工具 + 版本 + 能力"三元组**，
   而非硬编码 ffmpeg 版本检查。后续三个工具都提供运行期自描述元信息
   （libHM 的 `libHMDEC_get_internal_type_*`、libaom 的 `configString` 与
   `<name>Map`、VTM 的 `# Block Statistic Type:` 声明），
   registry 的接口应能容纳"从工具本身查询能力清单"这种模式
5. **`BlockInfo` 支持动态发现的统计项**：除 H.264 外三个工具都能运行期列出
   自己支持的统计项名称与类型，故 `BlockInfo` 除固定字段外应有
   `extra: dict[str, ...]` 容纳工具特有项，并在 `source` 中标注来源

**这五条是 T019/T088/T089 的实现约束，也是 v0.2 的 SC-204（`gui/`+`core/`
改动 ≤ 200 行）与 SC-206（`adapters/base` 无需修改）能否达成的前提。**

## Complexity Tracking

Constitution Check 全部条款 PASS，无需记录违规豁免。
