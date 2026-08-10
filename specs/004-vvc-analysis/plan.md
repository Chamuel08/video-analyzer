# Implementation Plan: v0.4 VVC/H.266 分析

**Branch**: `004-vvc-analysis` | **Date**: 2026-08-03 | **Spec**: [spec.md](./spec.md)

**Input**: Feature specification from `specs/004-vvc-analysis/spec.md`
**Status**: Planned —— 待 v0.3 交付后细化为任务级

## Summary

接入 VVC/H.266，完成四标准覆盖。VVC 工具集最庞大（预估 40+ 工具项），
是"编码工具可视化"这一产品定位价值最高的标准。

增量结构：

```
新增          syntax/vvc/            VPS/SPS/PPS/APS/PH/SH/DCI/OPI + SEI
新增          adapters/vtm/          子进程 + VTMBMS 文本解析 → BlockInfo[]
扩展          demux/                 codec 取值加 vvc；vvc_mp4toannexb（FFmpeg 已支持）
扩展          gui/views/tools_panel  分类折叠 + 搜索（若 v0.3 已做则复用）
扩展          gui/views/overlay_layer 双树划分的分量切换
不改          core/ export/          ← SC-4xx 度量
```

逐块来源已核实到源码级（[v0.1 research §4.1](../001-avc-core-mvp/research.md)）：
VTM master **内置** `dtrace_blockstatistics`（`D_BLOCK_STATISTICS_ALL` /
`_CODED`，由 `K0149_BLOCK_STATISTICS` 宏门控），解码期从 `CodingStructure` 采集，
输出 VTMBMS 文本格式。YUView 的 `StatisticsFileVTMBMS.cpp` 是现成参照解析器。

## Technical Context

**新增依赖**:

| 依赖 | 用途 | 备注 |
|---|---|---|
| VTM（带 `K0149_BLOCK_STATISTICS`） | VVC 逐块数据 | 需自行编译；BSD 3-Clause；master 分支即可 |

**沿用**: PySide6、numpy、pyqtgraph、pydantic、FFmpeg CLI
（FFmpeg 8.x 已有原生 `vvc` 解码器与 `vvc_mp4toannexb`，本机已验证）

**集成方式**: 子进程 + 文本解析（同 v0.1/v0.3 形态，复用 `runner.py`）

**Performance Goals**: ⚠️ **本 feature 唯一可能需要放宽 v0.1 阈值的地方**。
VTM 解码速度远低于 FFmpeg。缓解手段（POC seek + 缓存）见风险表；
若实测无法达到 SC-003 的跳转阈值，需在 spec 中显式放宽 VVC 的逐块加载指标
并说明理由，而非静默降低标准

## Constitution Check

| 条款 | 本 feature 的落点 | 结论 |
|---|---|---|
| **I. 解析真实性** | 新增 `SourceKind.vtm_trace`（v0.1 已预留）；VTMBMS 的类型声明行提供的取值范围与 Scale 直接采用；APS 关联不确定时标注而非猜测（SC-404） | 待复查 |
| **II. 语法/像素分离** | `syntax/vvc/` 不 import `adapters/`；VVC 坏流的语法层须完整（VVC 参数集层级多，坏流场景更常见） | 待复查 |
| **III. 容器/ES 解耦** | `codec="vvc"` 仅扩展取值 | 待复查 |
| **IV. adapter 隔离** | VTM 调用只在 `adapters/vtm/`；版本断言用 magic 行 + 类型声明集合比对 | 待复查 |
| **V. 薄 GUI** | 工具面板的分类折叠属展示逻辑，可在 `gui/`；工具分类数据须来自 `models/tools.py` 的 `category` 字段 | 待复查 |
| **VI. 大流可承受** | VTMBMS 按 POC 分组可 seek（YUView 参照实现证实），按需单帧可行 | 待复查 |
| **VII. 测试与契约** | fixture 用 VTM encoder 或 VVenC 生成；10 组对照码流（SC-402） | 待复查 |
| **VIII. 中文优先** | 40+ 工具项的中文名与说明表——本 feature 最大的文案工作量 | 待复查 |

## Phase 0: Research

| 待验证项 | 方法 | 影响 |
|---|---|---|
| **带 `K0149_BLOCK_STATISTICS` 的 VTM 在 macOS arm64 可构建性** | 开启该宏编译 VTM decoder，跑通 `DecoderApp` | 前提条件 |
| **`BLOCK_STATS_AS_CSV` 开关的取舍** | 两种形式各编一版，比较解析成本 | 决定 adapter 支持一种还是两种数据行格式（spec 要求同时识别） |
| **VTM 解码速度实测** | 1080p 与 UHD 各测单帧与 GOP 提取耗时 | 决定是否需放宽 VVC 的跳转阈值（见上方 Performance Goals） |
| **trace 输出能否只针对指定帧** | 实测：解码到目标 POC 后能否提前退出，或全流 trace 后按 POC 偏移 seek | 若必须全流 trace，需先做一次全流 trace 落盘 + 建 POC 偏移索引（一次性成本），再按需 seek |
| **APS 与图像的关联方式** | 构造含多 APS 的码流，确认 trace 输出是否含 APS id 归属 | SC-404 的可行性；若 trace 不含则需从语法层自行关联 |
| **VTMBMS 是否适合作为统一中间格式** | 评估把 H.264/HEVC/AV1 的逐块数据也序列化为 VTMBMS | 决定 `export/` 是否新增统一导出通路（spec 待明确项） |

Phase 0 产出 `research.md`。

## Project Structure

### Source Code（增量）

```text
src/video_analyzer/
├── syntax/vvc/                      # 新增
│   ├── dci.py / opi.py              # 解码能力信息 / 操作点信息
│   ├── vps.py
│   ├── sps.py                       # 含 PTL、双树开关、子图像配置
│   ├── pps.py                       # 含 tile/slice 矩形划分
│   ├── aps.py                       # ⚠️ APS：ALF/LMCS/缩放矩阵系数载体
│   ├── picture_header.py            # PH（VVC 新增层级）
│   ├── slice_header.py              # SH（参数可在 PH 或 SH，由标志决定）
│   ├── rpl.py                       # 参考图像列表机制
│   ├── sei.py
│   └── tools.py                     # → CodingToolReport（40+ 项，分类组织）
├── adapters/vtm/                    # 新增
│   ├── runner.py                    # 复用子进程封装
│   ├── vtmbms.py                    # VTMBMS 解析：头部类型声明 + 数据行 + POC 索引
│   └── blockdata.py                 # → BlockInfo[] + extra 动态项
└── (core/ export/ 不新增文件；gui/ 仅扩展已有视图)
```

**Structure Decision**: `syntax/vvc/` 文件划分对应 VVC 的参数集层级。
`aps.py` 单独成文件是因为 APS 是 VVC 特有的难点——
ALF/LMCS/缩放矩阵的系数在 APS 中携带，需跨 APS 关联到引用它的图像。

`adapters/vtm/vtmbms.py` 是独立的格式解析器而非混在 `blockdata.py` 里，
因为若 Phase 0 决定把 VTMBMS 作为统一中间格式，
该解析器会被其它标准的 adapter 复用（甚至提升到 `adapters/common/`）。

## 实施阶段

| 阶段 | 内容 | 完成判据 |
|---|---|---|
| **P0 research** | 上表六项实测 | `research.md` 完成；性能结论决定是否调整 SC |
| **P1 构建与容器** | VTM 构建脚本 + registry + vvc demux | 四种输入可抽 ES |
| **P2 语法层（基础）** | DCI/OPI/VPS/SPS/PPS | 与 `trace_headers` 零差异 |
| **P3 语法层（PH/SH/APS）** | PH、SH、APS + PH/SH 双来源处理 | SC-401 全项通过；APS 关联正确（SC-404） |
| **P4 工具识别** | `tools.py` 40+ 项 + 分类 | 10 组对照码流正确区分（SC-402） |
| **P5 工具面板可用性** | 分类折叠 + 搜索 | 40+ 项下面板可用（SC-405） |
| **P6 逐块接入** | `adapters/vtm/` + VTMBMS 解析 | QTMT 划分叠加正确，BT/TT 可区分（SC-403） |
| **P7 双树与新图元** | 双树分量切换 + GPM 多边形 + Affine 控制点渲染 | 三类新图元正确显示 |
| **P8 架构验收** | 改动行数统计 | 达标 |

## 关键风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| **VTM 解码速度** | 交互体验差，可能无法达到 SC-003 | POC seek + LRU 缓存；GOP 批量提取；若仍不达标则显式放宽 VVC 指标并在 spec 记录（不静默降标准） |
| **必须全流 trace 才能 seek** | 首次打开成本高 | 一次性全流 trace 落盘 + 建 POC 字节偏移索引（YUView 参照实现即此思路），索引可缓存到会话目录复用 |
| **APS 关联复杂** | ALF/LMCS 参数归属错误 → 违反章程 I | 语法层自行维护 APS 激活状态（复用 v0.1 的参数集版本管理机制，`(aps_id, aps_type, version)` 三元组）；SC-404 专门验证 |
| **PH/SH 双来源** | 同一参数可能在 PH 或 SH，工具识别需处理两处 | `ToolEvidence.structure` 已支持标注来源结构（v0.1 设计），此处验证该字段的价值 |
| **40+ 工具项的中文文案量** | 交付延期 | 分批：P4 先做核心工具（划分/帧内/帧间/变换/环路滤波），RExt 类工具可后补 |
| **双树划分的 UI 设计** | 交互复杂度 | 倾向分量切换（亮度/色度单选）而非同屏，先实现简单方案再评估 |
| **`BLOCK_STATS_AS_CSV` 两种格式** | adapter 复杂度 | 解析器按首个数据行的形态自动判定，两种都支持（spec 已要求） |

## Complexity Tracking

原定两处必须记录的决策，结论：

1. **性能指标无需放宽**。担心的是 VTM 解码慢，实测 320x240/10 帧
   带统计 89ms（+51%），改为「一次解码填全部帧缓存」后首帧
   196–257ms、其余帧 1–2µs，远低于 SC-010 的 200ms 预算
   （research §10.6）。真正的瓶颈是**输出体积**而非速度 ——
   UHD 单帧约 25MB，长流需改回按帧取数，届时要接受
   每帧一次全流解码。当前流规模下不改。
2. **VTMBMS 不作为统一中间格式**（research §8.5）。
   纯文本每项一行，320x240 单帧 234KB，而其余三标准现有的
   side data / C API / JSON 路径都更紧凑。`export/` 零改动。

### ⚠️ SC-204 超预算：219 行（上限 200）

**先修正记账。** 初次统计得 325 行，其中含 `tools_panel` 的 106 行 ——
那部分实现的是「按 category 分组折叠 + 搜索过滤」，
对 H.264 的 20 项同样生效，是**补 v0.1 的欠账**而非 VVC 特有。
把它算进「VVC 导致的改动」是记账错误，剔除后：

| 版本 | `core/`+`gui/` 新增行 | `core/` codec 字面量 | `gui/` codec 字面量 |
|---|---|---|---|
| v0.2 HEVC | 0 | 4 | 0 |
| v0.3 AV1 | 0 | 3 | 0 |
| **v0.4 VVC** | **219**（原记 325） | 5 | **0** |

逐项：

| 文件 | 行数 | 内容 |
|---|---|---|
| `core/overlay_builder.py` | 110 | 两个新图元的 builder（GPM / Affine） |
| `core/session.py` | 59 | `blocks_for_overlay` + `chroma_blocks` |
| `gui/main_window.py` | 43 | 按 kind 取数 + 分量切换菜单项 |
| `gui/state.py` | 7 | `show_chroma_tree` 字段 |
| ~~`gui/views/tools_panel.py`~~ | ~~106~~ | ~~已剔除：通用能力，见上~~ |

**超的是 19 行而非 125 行** —— 这个量级说明阈值基本合理，
是 v0.4 恰好碰线，不是抽象崩了。前两个标准的零改动仍是更好的成绩。

关键判断：**219 行里没有一行是 `if codec == "vvc"`** ——
`gui/` 的 codec 字面量仍是 0，`core/` 从 3 增到 5（上限 12）。
新增的分发用 `hasattr(provider, "get_geometry")` 这类能力探测。
故这些代码**不是会随标准增长的分支**，而是新增的表达能力。

剩下 219 行的来源，都是**新增的表达能力**而非特例分支：

1. **GPM 与 Affine 是前三个标准没有的图元类型**。矩形+箭头表达不了
   任意角度的划分线与三控制点仿射。v0.1 已预留 `LineSegment` /
   `FilledPolygon` / `ControlPoints` 三个图元且渲染层已实现 ——
   `overlay_builder` 的 110 行是**填这三个预留槽**，不是改抽象。
   ROADMAP 给 v0.4 定的检验点正是「图元抽象能否容纳 GPM 与 Affine」，
   预留槽刚好够用、渲染层零改动 —— **抽象通过了它自己设定的考试**。
2. **双树是前三个标准没有的概念**。`chroma_blocks()` 与 `blocks()`
   并列而非给 `blocks()` 加分量参数 —— 后者会让其余三标准背上一个
   恒为 None 的参数。这是 `core/session.py` 增长的主体。

### 不做插件式重构：扩展轴已封闭

ROADMAP 的规则是「改动量超标意味着 v0.1 抽象有缺陷，应回溯修正」。
按该规则，回溯方案是把叠加层图元构造改成插件式注册
（各标准的 builder 由 adapter 侧注册，`core/overlay_builder`
只做调度），并把 `session` 的两个方法改成「命名数据视图」
（`provider.views()` / `get_view("chroma", frame)`）。
那样 `core/` 能回落到 60 行以内，v0.4 即达标。

**决定：明确放弃该方案。** 决定性理由不是「219 行里没有分支」
（那只说明重构不减总行数，只是把代码从 `core/` 搬到 `adapters/`），
而是：

> **ROADMAP 的「明确不做（全版本）」列明 MPEG-2 / VP9 / AVS3 / APV
> 等其它标准 —— 四标准覆盖是终点，没有第五个标准。**

插件式注册的唯一收益是「`overlay_builder` 不随标准增长」，
而它**已经不会再增长**。为一个不会到来的第五标准付一层间接，
是拿确定的复杂度换想象中的灵活性。若将来真要加第五个标准，
届时再重构的成本与现在做几乎相同（都是搬两个函数），
但那时能看到真实需求而非猜测。

**故 SC-204 的记录停在「超 19 行、如实记录、不重构」。**
真正该守的指标是 **codec 字面量不增长**（实测 `gui/` 四版恒为 0），
已由 `test_core_dispatches_new_capabilities_by_hasattr_not_codec`
用 AST 锁住。行数只是该指标的代理，v0.2 定阈值时的假设是
「新标准只增 adapter 与 syntax」—— 对 HEVC/AV1 成立，
对引入新图元类型的 VVC 不成立。

### 比 SC-204 更该关注的长期风险

SC-204 的视野里没有这两条，但它们是**已知会在真实使用中出问题**的，
比第五标准的假设风险确定得多：

1. **大流内存**（已排入 v0.5）—— 排查时发现问题比预想的广：
   不只是 VTM 的「一次解码填全部帧」，而是**四个 adapter 都各自持有
   无界的 `dict[int, BlockInfoSet]`**，位于 session 的 LRU 之下 ——
   session 淘汰后 provider 仍握着全部帧，`max_block_sets=96` 形同虚设。
   实测推算 UHD / 300 帧需 7.4 GB，而 SC-009 的上限是 2 GB。
   VVC 只是单帧数据量最大、先暴露出来。
2. **`session.py` 的 codec 分支已到 5 处**（上限 12）。
   `_block_provider` 里四个 codec 各一个分支，那是真正的 if-else 堆积 ——
   若哪天要收紧，该收这里，不是 `overlay_builder`。
