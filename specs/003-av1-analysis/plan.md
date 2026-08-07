# Implementation Plan: v0.3 AV1 分析

**Branch**: `003-av1-analysis` | **Date**: 2026-08-03 | **Spec**: [spec.md](./spec.md)

**Input**: Feature specification from `specs/003-av1-analysis/spec.md`
**Status**: **P0–P6 全部完成**（2026-08-07），61 项 AV1 测试。
交付结果与实测数据见 [ROADMAP §v0.3](../ROADMAP.md)，
决策记录见本文 Complexity Tracking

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

| 阶段 | 内容 | 完成判据 | 状态 |
|---|---|---|---|
| **P0 research** | 上表五项实测 | `research.md` 完成 | ✅ |
| **P1 构建与容器** | libaom 构建脚本 + registry + IVF/WebM/AnnexB demux | 四种 AV1 输入均可抽 OBU 流并导出 | ✅ `demux/ivf.py` 实现读方向（16 项测试，含与 `adapters/libaom/ivf.py` 写方向的往返一致）；obu/ivf/mp4/webm/mkv 五种输入帧数一致 |
| **P2 语法层** | `syntax/av1/` 全套 | 与 `trace_headers` 零差异（SC-301）；坏流不崩溃 | ✅ 33 项测试；OBU 切分与 trace_headers 逐项一致；三种坏流不崩溃 |
| **P3 工具识别** | `syntax/av1/tools.py` | 6 组对照码流正确区分（SC-302） | ✅ 24 项工具；六组对照：CDEF / loop_restoration / film_grain / superres / 位深 / 分辨率切换(varies) |
| **P4 逐块接入** | `adapters/libaom/` | superblock 划分树与 inspect 输出一致（SC-303） | ✅ 12 项测试；QP 与 inspect 原始 JSON 对账；网格由 `config.MI_SIZE` 决定 |
| **P5 显示顺序** | `show_existing_frame` 处理 | 显示顺序正确（SC-304） | ✅ 44 个时间单元（30 解码 + 14 重显）；显示顺序恒等映射、无 None；重显帧不误报为关键帧 |
| **P6 架构验收** | 改动行数统计 | `gui/`+`core/` 改动达标 | ✅ `gui/` 0 行、`core/` 31 行、`adapters/base` 0 行 |

实测数据与踩到的坑见 [ROADMAP §v0.3](../ROADMAP.md)。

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

### 1. `NalUnit` 的泛化决策 —— **选择：复用，不泛化也不并列新建**

风险表列了两条路（泛化为 `CodedUnit` / 并列引入 `ObuUnit`），
实施时选了第三条：**OBU 直接复用 `NalUnit` 作展示容器**，
字段语义就地对齐（`nal_type ← obu_type`，`label_override` 用 AV1 名称）。
见 `syntax/av1/parser.py` 的 `_make_nal_unit`。

理由：`gui/` 的语法树视图消费 `NalUnit`，新建并列类型必然波及 `gui/`，
与 SC-204 的零改动目标冲突。实测结果印证了这个选择 ——
`gui/` 因 AV1 的改动为 **0 行**。

代价（如实记录）：
* `nal_ref_idc` 对 AV1 无意义，填 0 而非标为不可得
* 类名与 AV1 术语不符 —— 读 `syntax/av1/` 的人会看到 "nal" 字样。
  已用 `label_override` 保证**用户可见文本**是 AV1 术语，
  错配仅存在于代码内部
* 若 v0.4 的 VVC 或后续标准再出现结构差异更大的编码单元，
  这个决定可能需要重新评估

### 2. `FrameType` 的处理 —— **偏离风险表的预案**

风险表原定「`FrameType` 增加 AV1 专用取值而非强行映射」。
实施采用的是：**映射到既有 I/P，同时在 `ParsedFrame.frame_type_raw`
保留 AV1 原始取值**（`frame_type_to_model`）。

映射规则：`KEY`/`INTRA_ONLY` → I，`INTER`/`SWITCH` → P。
AV1 没有帧级的 B 概念（双向预测由复合模式表达），故不映射到 B。

这不违反章程 I（不伪造语义）—— 原值未丢失，UI 可显示 `frame_type_raw`。
但确实与 plan 的预案不同，记录在此以便复查：
若统计或 UI 需要区分 `SWITCH` 与 `INTER`，届时应改为增加枚举取值。

### 3. `is_irap` 判定收进 `syntax/registry`（新增抽象）

**这是 v0.3 检验出的抽象缺口。** `core/index_builder.py` 原有两处硬编码：

```python
is_idr = 16 <= first.nal_type <= 23 if es.codec == "hevc" else first.nal_type == 5
```

AV1 接入后这套判定直接失效 —— `ParsedFrame.nal_type` 返回
`OBU_FRAME`(6)，关键帧永远判不出来（实测 `is_idr` 全为 False，
跳转逻辑没有可用入口点）。

处理：给 `CodecSyntax` 加 `is_irap`，三个标准各自实现
（H.264 看 `nal_type==5`、HEVC 看 16–23、AV1 看 `frame_type` 且排除
`show_existing_frame`）。`core/` 的 codec 分支因此**净减两处**。

代价：`CodecSyntax` 协议多一个成员，`_build_light` 多传一个参数。
轻量模式的 `LightSlice` 没有 `header` 属性，故传 `getattr(first, "header", None)`
—— H.264/HEVC 的 `is_irap` 只看 `nal_type`，不受影响。

### 4. IVF 的读写方向分置两层

* **写**：`adapters/libaom/ivf.py` —— OBU → IVF，供 inspect 消费
  （research §2：inspect 只吃 IVF）。属 adapter 内部实现细节。
* **读**：`demux/ivf.py` —— IVF → OBU，产出 ES。按章程 III 属 demux。

两者互为逆操作却分属不同层，有重复风险（各自一份 IVF 头结构常量）。
用往返测试（`test_roundtrip_with_libaom_writer`、
`test_roundtrip_preserves_real_fixture`）锁住一致性，
防止两边对格式的理解产生分歧。

顺带修正：`extract_es` 原先硬编码 `format="annexb"`，
AV1 应为 `"obu"`（契约 v0.1 已预留该取值）。

### 5. `adapters/libaom/runner.py` 未创建

plan 的源码结构列了该文件（复用 `adapters/ffmpeg/runner.py` 的子进程封装）。
实施时 `blockdata.py` 直接用 `subprocess` 调 inspect，未经 runner 层。

这意味着 inspect 调用**没有**复用 v0.1 的取消令牌与超时机制
（`blockdata.py` 自带 `INSPECT_TIMEOUT = 120.0` 常量）。
待办：接 GUI 时若需取消长时间的 inspect 调用，须补这一层。
