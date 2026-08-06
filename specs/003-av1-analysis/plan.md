# Implementation Plan: v0.3 AV1 分析

**Branch**: `003-av1-analysis` | **Date**: 2026-08-03 | **Spec**: [spec.md](./spec.md)

**Input**: Feature specification from `specs/003-av1-analysis/spec.md`
**Status**: Planned —— 待 v0.2 交付后细化为任务级

## Summary

接入 AV1。这是对 v0.1/v0.2 架构的**最强扩展性检验**——前三个标准都是
NAL 结构的 H.26x 系列，AV1 换成 OBU，且帧类型体系、显示顺序机制都不同。

增量结构：

```
新增          syntax/av1/            OBU 切分 + Sequence/Frame Header + Tile Group + Metadata
新增          adapters/libaom/       子进程调用 inspect → JSON → BlockInfo[]
扩展          demux/                 IVF 容器 + WebM + AV1 的两种 Annex-B 形式
扩展          models/                ElementaryStream.format 用 obu（v0.1 已预留）
扩展          syntax/nal_scanner.py  ⚠️ 可能需泛化为 CodedUnitScanner（见风险表）
不改          core/ gui/ export/     ← SC-3xx 度量
```

逐块来源已核实（[v0.1 research §4.2](../001-avc-core-mvp/research.md)）：
libaom `examples/inspect.c` 输出 JSON，逐块字段完整，
且枚举型字段自带 `<name>Map` 映射表（无需硬编码 libaom 内部枚举）。

## Technical Context

**Language/Version**: 同前（Python 3.11+）

**新增依赖**:

| 依赖 | 用途 | 备注 |
|---|---|---|
| libaom（带 inspect） | AV1 逐块数据 | 需自行编译；`CONFIG_INSPECTION` 的 CMake 开关待 P0 确认；BSD |

**沿用**: PySide6、numpy、pyqtgraph、pydantic、FFmpeg CLI（容器 + libdav1d 像素解码）

**集成方式**: **子进程 + JSON**（与 v0.2 的 C API 绑定不同，与 v0.1 的 FFmpeg 同类）。
这一点使 `adapters/libaom/` 可复用 v0.1 的 `runner.py` 子进程封装。

**Performance Goals**: 沿用 v0.1 阈值。风险点是 inspect 的 JSON 体积
（见风险表），需实测 UHD 单帧的解析耗时

**Constraints**: libaom 缺失时 AV1 语法层与统计必须可用（章程 IV.2）

## Constitution Check

| 条款 | 本 feature 的落点 | 结论 |
|---|---|---|
| **I. 解析真实性** | 新增 `SourceKind.libaom_inspect`（v0.1 已预留该枚举值）；`<name>Map` 提供的枚举语义直接采用，不自行推测；`show_existing_frame` 被 inspect 跳过的帧须标注 `unavailable_not_loaded` 而非填充邻帧数据 | 待复查 |
| **II. 语法/像素分离** | `syntax/av1/` 不 import `adapters/`；OBU 解析不依赖解码 | 待复查 |
| **III. 容器/ES 解耦** | `format="obu"` 为 v0.1 预留取值，契约不变 | 待复查 |
| **IV. adapter 隔离** | libaom 调用只在 `adapters/libaom/`；版本断言用 inspect 输出的 `configString` | 待复查 |
| **V. 薄 GUI** | AV1 能力先在 CLI 可用再接 GUI | 待复查 |
| **VI. 大流可承受** | inspect 的 `--limit n` 支持按需；但需确认能否**跳到**第 n 帧而非只是停在第 n 帧（见风险表） | 待复查 |
| **VII. 测试与契约** | fixture 用 SVT-AV1（本机已有）+ libaom 双编码器生成 | 待复查 |
| **VIII. 中文优先** | AV1 工具中文名表（工具数量多于 H.264，需分类） | 待复查 |

## Phase 0: Research

| 待验证项 | 方法 | 影响 |
|---|---|---|
| **`CONFIG_INSPECTION` 的 CMake 开关名与 macOS arm64 可构建性** | 查 libaom CMakeLists，本机编译 | 整条路线的前提 |
| **inspect 能否随机访问指定帧** | 实测 `--limit` 与从 keyframe 起解码的组合 | 若只能从头顺序解码到第 n 帧，交互跳转成本高，需靠缓存与 GOP 批量提取缓解（章程 VI.2） |
| **UHD 单帧的 JSON 体积与解析耗时** | 对 3840x2160 素材实测 `-A/--all` 与按需选层的差异 | 决定默认启用哪些层；JSON 过大则改为按叠加层需求选择性启用 |
| **256MB 固定缓冲的实际溢出边界** | 递增分辨率与层数直到失败 | 已知 `inspect()` 无边界检查（源码自承 unsafe）；需定出安全的分辨率×层数上限并在 adapter 中前置校验 |
| **`show_existing_frame` 的显示顺序映射** | 构造含该特性的码流，比对 inspect 输出与 ffprobe 帧序 | 决定 `FrameIndexEntry.display_order` 的填充逻辑（SC-304） |

Phase 0 产出 `research.md`。

## Project Structure

### Documentation

```text
specs/003-av1-analysis/
├── spec.md / plan.md / research.md / data-model.md / quickstart.md
├── contracts/
│   └── block-info.v3.schema.json    # 或复用 v2 + AV1 分支
└── tasks.md
```

### Source Code（增量）

```text
src/video_analyzer/
├── syntax/av1/                      # 新增
│   ├── obu.py                       # OBU header + size + 类型分派
│   ├── sequence_header.py
│   ├── frame_header.py              # 含参考帧管理、show_existing_frame
│   ├── tile_group.py                # tile 信息（不解 tile data）
│   ├── metadata.py                  # Metadata OBU（HDR/Scalability/Timecode）
│   ├── film_grain.py                # film grain 参数
│   └── tools.py                     # → CodingToolReport（AV1 工具集）
├── adapters/libaom/                 # 新增
│   ├── runner.py                    # 复用 adapters/ffmpeg/runner.py 的子进程封装
│   ├── inspect_json.py              # JSON 解析 + <name>Map 枚举映射
│   └── blockdata.py                 # → BlockInfo[]（含 extra 动态项）
├── demux/
│   ├── ivf.py                       # 新增：IVF 容器
│   └── av1_annexb.py                # 新增：AV1 的 length-delimited / 低开销形式
└── (core/ gui/ export/ 不新增文件)
```

**Structure Decision**: `syntax/av1/` 与 `syntax/h264|hevc/` 对称，
但内部文件按 OBU 类型而非参数集层级组织——这是 AV1 码流结构决定的，
不强行套用 H.26x 的 vps/sps/pps 命名。

`adapters/libaom/runner.py` 是薄封装，实际复用 `adapters/ffmpeg/runner.py`
的子进程逻辑（若 v0.1 把它写得足够通用，此处应只是 import；
若需复制则说明 v0.1 的 runner 与 ffmpeg 耦合过紧，记入 Complexity Tracking）。

## 实施阶段

| 阶段 | 内容 | 完成判据 |
|---|---|---|
| **P0 research** | 上表五项实测 | `research.md` 完成 |
| **P1 构建与容器** | libaom 构建脚本 + registry + IVF/WebM/AnnexB demux | 四种 AV1 输入均可抽 OBU 流并导出 |
| **P2 语法层** | `syntax/av1/` 全套 | 与 `trace_headers` 零差异（SC-301）；坏流不崩溃 |
| **P3 工具识别** | `syntax/av1/tools.py` | 6 组对照码流正确区分（SC-302） |
| **P4 逐块接入** | `adapters/libaom/` | superblock 划分树与 inspect 输出一致（SC-303） |
| **P5 显示顺序** | `show_existing_frame` 处理 | 显示顺序正确（SC-304） |
| **P6 架构验收** | 改动行数统计 | `gui/`+`core/` 改动达标 |

## 关键风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| **`NalUnit` 命名与语义偏向 H.26x** | AV1 的 OBU 有显式 size 字段、无起始码竞争，硬套 `NalUnit` 会别扭 | P0 决策：要么泛化为 `CodedUnit`（改 v0.1/v0.2 代码，记 Complexity Tracking），要么并列引入 `ObuUnit` 且二者满足同一协议。倾向后者——不破坏已交付代码 |
| **`FrameType` 枚举不匹配** | AV1 的 KEY/INTER/INTRA_ONLY/SWITCH 与 I/P/B 不对应 | `FrameType` 增加 AV1 专用取值而非强行映射（章程 I：不伪造语义）；UI 显示原始类型名 |
| **T 型划分需非矩形图元** | v0.1 只实现矩形与箭头 | v0.1 已定义 `FilledPolygon`/`LineSegment` 占位（本 feature 首次真正实现渲染） |
| **libaom inspect 256MB 缓冲无边界检查** | UHD + 全层可能溢出崩溃 | P0 定出安全上限；adapter 前置校验分辨率×层数；子进程异常退出时降级为 `unavailable` 而非崩溃 |
| **inspect 可能只能顺序解码** | 跳转到远处帧成本高 | GOP 粒度批量提取 + LRU 缓存（复用 v0.1 的 `frame_locator` 策略） |
| **AV1 工具数量多** | 工具面板可用性 | 分类折叠（v0.4 也有此问题，倾向在本 feature 先做通用的分类折叠+搜索，v0.4 复用） |

## Complexity Tracking

Phase 0 完成后填写。**`NalUnit` 的泛化决策必须记录在此**，
无论选哪条路——它是本 feature 对 v0.1 抽象的最主要检验点。
