# Data Model: 001-avc-core-mvp

**Date**: 2026-07-31
**Canonical source**: [`contracts/`](contracts/) 下的 JSON Schema 为导出格式的权威定义；
本文定义内部实体（pydantic 模型）及其关系。
**Scope**: v0.1 所需实体（H.264，三层解析架构）

---

## 实体关系

```text
MediaSource (用户打开的文件)
  └── tracks: TrackInfo[]
        └── 选定一路 ──► ElementaryStream  ◄── 跨标准统一契约（章程 III）
                              │
        ┌─────────────────────┼──────────────────────────┐
        ▼                     ▼                          ▼
   [语法层]              [索引层]                    [按需层]
  NalUnit[]          FrameIndexEntry[]         DecodedFrame (单帧)
     │                    │                          +
     ▼                    │                     BlockInfo[]
  SyntaxNode 树           │                          │
     │                    │                          ▼
     ├──► ParameterSet[] ─┘ (引用)              BlockOverlay
     │      (id, version)                     (通用图元, 标准无关)
     ▼
  CodingToolReport
     └── evidence: ToolEvidence[]

  横切:  AnalysisIssue[]        StreamStatistics
        (任意层产生的问题)      (由 FrameIndexEntry[] 聚合)
```

**三层独立性**（章程 II）：语法层只依赖 `ElementaryStream` 字节；
`DecodedFrame` 与 `BlockInfo` 缺失不影响语法层与索引层的完整性。

---

## 枚举 (`models/enums.py`)

### SourceKind — 数据来源标识（章程 I.2 强制）

| 值 | 含义 |
|---|---|
| `internal` | 本仓库自研解析器产出 |
| `ffmpeg_probe` | ffprobe 结构化输出 |
| `ffmpeg_decode` | FFmpeg 解码器产出（像素/side data） |
| `vtm_trace` | 预留：VTM trace（v0.4） |
| `hm_stats` | 预留：HM 统计（v0.2） |
| `libaom_inspect` | 预留：libaom inspect（v0.3） |
| `derived` | 由上述来源计算得出（必须可追溯到输入来源） |

### AvailabilityState — 数据可用性（章程 I.1：不可得须显式标记）

`available` / `unavailable_unsupported`（标准/profile 不支持）/
`unavailable_tool_missing`（外部工具缺失）/ `unavailable_decode_failed` /
`unavailable_not_loaded`（按需加载未触发）

### NalType — H.264 `nal_unit_type`

值取标准定义（1=非IDR切片, 5=IDR切片, 6=SEI, 7=SPS, 8=PPS, 9=AUD, 10=序列结束,
11=流结束, 12=填充数据, 13=SPS扩展, 19=辅助编码图像切片, 其余保留/未指定）。
每项附中文名称（章程 VIII）。

### FrameType — `I` / `P` / `B` / `SI` / `SP` / `unknown`

### MbType — 宏块类型分类（用于叠加着色）

`intra_4x4` / `intra_8x8` / `intra_16x16` / `intra_pcm` /
`inter_16x16` / `inter_16x8` / `inter_8x16` / `inter_8x8` / `inter_sub8x8` /
`skip` / `direct` / `unknown`

### OverlayKind — 叠加层类型（FR-027）

`mb_type` / `mb_partition` / `motion_vector` / `qp_heatmap` / `slice_boundary`

### Severity — `info` / `warning` / `error` / `critical`

### ToolState — 工具启用状态（FR-016）

`enabled` / `disabled` / `varies`（随参数集或帧变化）/ `not_applicable` / `unknown`

---

## 容器与流层

### MediaSource

| 字段 | 类型 | 说明 |
|---|---|---|
| `path` | `Path` | 输入文件路径 |
| `container` | `str` | `mp4` / `mpegts` / `matroska` / `raw_annexb` / `ivf` |
| `size_bytes` | `int` | |
| `duration_sec` | `float \| None` | 裸流为 `None`（章程 I.1：不伪造） |
| `tracks` | `TrackInfo[]` | |
| `source` | `SourceKind` | |

### TrackInfo

`index` / `track_id`（TS 场景为 PID）/ `codec`（`h264` 等）/ `width` / `height` /
`frame_rate`（`Fraction \| None`）/ `profile` / `level` / `pixel_format` /
`bit_depth` / `nb_frames`（`int \| None`，容器未记录时为 None）/ `is_supported`

### ElementaryStream — 核心契约（章程 III）

| 字段 | 类型 | 说明 |
|---|---|---|
| `codec` | `str` | v0.1 仅 `h264` |
| `format` | `str` | `annexb`（v0.1）；预留 `obu` 给 AV1 |
| `data_path` | `Path` | 抽取出的 ES 落盘路径（会话临时目录或用户导出路径） |
| `size_bytes` | `int` | |
| `extradata` | `bytes \| None` | 原容器 extradata（AVCC 时保留原始形态供查验） |
| `timestamps` | `StreamTimestamps` | 见下 |
| `origin_track` | `int \| None` | 来源轨道 index；裸流为 None |
| `container_issues` | `AnalysisIssue[]` | 解封装期问题（如 TS 连续性中断，FR-006） |

**设计约束**：后续标准只需扩展 `codec`/`format` 取值，
`syntax/` 与 `adapters/` 消费此类型的签名不变（跨版本不变量 1）。

### StreamTimestamps

`availability: AvailabilityState` — 裸流为 `unavailable_unsupported`（FR-005）；
`pts_list` / `dts_list`: `list[int] | None`；`time_base`: `Fraction | None`。

**禁止**在不可用时填 0（章程 I.1）。

---

## 语法层

### NalUnit

| 字段 | 类型 | 说明 |
|---|---|---|
| `index` | `int` | 流内序号 |
| `au_index` | `int` | 所属访问单元序号（FR-010） |
| `nal_type` | `NalType` | |
| `nal_ref_idc` | `int` | |
| `byte_offset` | `int` | 在 ES 中的偏移（含起始码起点） |
| `payload_offset` | `int` | RBSP 起点 |
| `length_bytes` | `int` | |
| `parse_state` | `ParseState` | `parsed` / `partial` / `failed` / `skipped_unknown` |
| `syntax_root` | `SyntaxNode \| None` | 解析成功时的语法树根 |
| `issues` | `AnalysisIssue[]` | 该 NAL 的解析问题（FR-011） |

### SyntaxNode — 语法树节点（FR-009）

| 字段 | 类型 | 说明 |
|---|---|---|
| `name` | `str` | 标准原文元素名，如 `frame_mbs_only_flag`（章程 VIII） |
| `name_zh` | `str \| None` | 中文说明，来自 `gui/i18n/labels.py` 的注释表 |
| `value` | `int \| list[int] \| bytes \| None` | 结构节点为 `None` |
| `bit_offset` | `int` | **相对 ES 起点**的绝对比特偏移（章程 I.3） |
| `bit_length` | `int` | 结构节点为其全部子节点跨度 |
| `descriptor` | `str \| None` | `u(n)` / `ue(v)` / `se(v)` / `f(n)` / `b(8)` |
| `children` | `SyntaxNode[]` | |
| `source` | `SourceKind` | v0.1 恒为 `internal` |

`bit_offset` 为绝对偏移而非 NAL 内相对偏移，使 UI 可直接定位到文件字节
（`byte = bit_offset // 8`）并取十六进制上下文（FR-013）。

### ParameterSet

| 字段 | 类型 | 说明 |
|---|---|---|
| `kind` | `str` | `sps` / `pps` |
| `ps_id` | `int` | `seq_parameter_set_id` / `pic_parameter_set_id` |
| `version` | `int` | **同 id 被重定义时递增**（Edge Case: id 复用） |
| `first_nal_index` | `int` | 首次出现的 NAL 序号 |
| `syntax_root` | `SyntaxNode` | |
| `referenced_sps_version` | `int \| None` | PPS 指向的 SPS 版本 |

**关键设计**：帧通过 `(ps_id, version)` 二元组引用参数集，而非仅 `ps_id`。
这是"多 SPS/PPS 且 id 复用"边界场景不出错的前提（见 plan.md 风险表）。

---

## 编码工具层

### CodingToolReport (FR-014/015/016/017)

| 字段 | 类型 | 说明 |
|---|---|---|
| `tool_id` | `str` | 稳定标识，如 `entropy_coding` |
| `name_zh` | `str` | 如「熵编码模式」 |
| `name_std` | `str` | 如 `entropy_coding_mode_flag` |
| `category` | `str` | `profile` / `entropy` / `transform` / `prediction` / `filter` / `reference` / `chroma` |
| `state` | `ToolState` | |
| `value_display` | `str` | 面向用户的取值，如 `CABAC` |
| `evidence` | `ToolEvidence[]` | 判定依据，至少一项（FR-015） |
| `variations` | `ToolVariation[]` | `state == varies` 时各取值明细（FR-016） |
| `source` | `SourceKind` | |

### ToolEvidence

`element_name`（语法元素名）/ `element_value` / `structure`（`sps` / `pps` / `slice_header`）/
`ps_id` / `ps_version` / `bit_offset`。

**约束**：`evidence` 为空的 `CodingToolReport` 视为非法（章程 I.1），
构造时校验，schema 中 `minItems: 1`。

### ToolVariation

`scope`（`per_pps` / `per_sps` / `per_slice`）/ `scope_key`（如 PPS id+version）/
`state` / `value_display` / `frame_ranges`（受影响帧区间）。

### v0.1 必须覆盖的工具项（FR-014）

`profile_level`、`entropy_coding`(CABAC/CAVLC)、`transform_8x8`、`field_coding`
(frame/MBAFF/PAFF)、`weighted_pred_p`、`weighted_pred_b`(显式/隐式)、
`deblocking_filter`(含 disable_idc + alpha/beta 偏移)、`scaling_matrix`(默认/自定义)、
`constrained_intra_pred`、`direct_pred_mode`(空域/时域)、`num_ref_frames`、
`long_term_ref`、`cabac_init_idc`、`chroma_qp_offset`(cb/cr)、`chroma_format`
(含单色)、`bit_depth`、`gaps_in_frame_num`、`pic_order_cnt_type`、
`redundant_pictures`、`num_slice_groups`(ASO/FMO)。

---

## 索引与帧层

### FrameIndexEntry — 索引产物（章程 VI.1）

| 字段 | 类型 | 说明 |
|---|---|---|
| `decode_order` | `int` | 解码序号 |
| `display_order` | `int \| None` | 显示序号（由 POC 排序得出） |
| `poc` | `int \| None` | |
| `frame_type` | `FrameType` | |
| `is_idr` | `bool` | |
| `is_reference` | `bool` | |
| `byte_offset` | `int` | 该帧首个 NAL 在 ES 中偏移 |
| `size_bytes` | `int` | 该帧全部 NAL 字节和（FR-020） |
| `slice_count` | `int` | 多 slice 帧（Edge Case） |
| `slice_qps` | `list[int]` | 各 slice 的 `SliceQPy`；多 slice 时可能不同 |
| `nal_indices` | `list[int]` | 构成该帧的 NAL 序号 |
| `sps_ref` / `pps_ref` | `tuple[int, int]` | (id, version)，见 ParameterSet 设计 |
| `pts` / `dts` | `int \| None` | |
| `nearest_idr_decode_order` | `int` | 随机访问起点（FR-019） |

**索引阶段只产出此结构**，不解码像素、不解析宏块层（章程 VI.1）。
故索引成本为「NAL 扫描 + 每帧一次 slice header 解析」。

### DecodedFrame — 按需产物

`decode_order` / `width` / `height` / `pixel_format` / `bit_depth` /
`planes: dict[str, np.ndarray]`（Y/U/V）/ `availability: AvailabilityState` /
`error: str | None` / `source: SourceKind`。

解码失败时 `planes` 为空且 `availability = unavailable_decode_failed`，
UI 显示占位并标注（FR-025，章程 II.2）。

---

## 逐块层

### BlockInfo (FR-026)

| 字段 | 类型 | 说明 |
|---|---|---|
| `x` / `y` | `int` | 像素坐标（宏块左上角） |
| `width` / `height` | `int` | v0.1 恒为 16x16 |
| `mb_addr` | `int` | 宏块地址 |
| `mb_type` | `MbType` | |
| `mb_type_raw` | `int \| None` | 标准原始 mb_type 值 |
| `qp` | `int \| None` | 逐块 QP；来自 `venc_params`，不可得则 `None` |
| `qp_availability` | `AvailabilityState` | 若降级为 slice QP 须标注（见 plan 风险表） |
| `cbp` | `int \| None` | |
| `partitions` | `BlockPartition[]` | |
| `slice_index` | `int` | 用于 slice 边界叠加 |
| `extra` | `dict[str, ExtraStat]` | 工具特有的动态统计项，见下 |
| `source` | `SourceKind` | |

**章程 I.1 落点**：`qp`/`cbp`/`mb_type_raw` 全部可为 `None`，
UI 遇 `None` 显示「不可用」，禁止显示 0。

**`extra` 字段的存在理由**（前瞻性设计，v0.1 恒为空 dict）：
除 FFmpeg 外，后续三个标准的工具都提供**运行期自描述的统计项清单**——
libHM 的 `libHMDEC_get_internal_type_name/_type/_type_max/_type_vector_scaling`、
libaom 的 `<name>Map`、VTM 的 `# Block Statistic Type: <名>; <类型>; <范围>`
（见 [research §4](./research.md)）。这意味着 adapter 能发现固定字段集之外的统计项
（如 HEVC 的 `TU_COEFF_ENERGY_Y`、AV1 的 `cdef_strength`、VVC 的 `LFNSTIdx`）。

若 `BlockInfo` 只有固定字段，每接入一个标准都要改这个模型
（继而波及 `core/` 与 `export/`）。有了 `extra`，新统计项可直接透传到
叠加层与导出，不改数据模型。

### ExtraStat — 动态统计项

| 字段 | 类型 | 说明 |
|---|---|---|
| `name` | `str` | 工具给出的原始统计项名 |
| `value` | `int \| tuple[int,int] \| None` | 标量或矢量 |
| `kind` | `str` | `flag`/`range`/`range_zerocenter`/`vector`/`intra_dir` |
| `value_range` | `tuple[int,int] \| None` | 工具报告的取值范围（用于色标） |
| `vector_scale` | `int \| None` | 矢量缩放因子（如 4 表示 1/4 像素） |
| `source` | `SourceKind` | |

`kind` 的取值刻意对齐 libHM 的 `libHMDec_InternalsType` 与 VTMBMS 的类型体系，
使三个工具的动态统计项能用同一套渲染逻辑处理。

### BlockPartition

`x` / `y` / `width` / `height` / `pred_mode`（`intra` / `inter_l0` / `inter_l1` / `bi` / `direct`）/
`intra_dir`（`int | None`，帧内预测方向）/ `mvs: MotionVector[]`。

### MotionVector

`list_id`（0=L0, 1=L1）/ `ref_idx` / `dx_quarter` / `dy_quarter`（**1/4 像素单位整数**）/
`ref_poc`（`int | None`）。

存 1/4 像素整数而非浮点，避免精度损失；渲染与 CSV 导出时才换算
（YUView CSV 的 `scaleFactor = 4` 正对应此单位，见 research §2）。

### BlockOverlay — 渲染层抽象（跨版本不变量 4）

| 字段 | 类型 | 说明 |
|---|---|---|
| `kind` | `OverlayKind` | |
| `frame_decode_order` | `int` | |
| `primitives` | `OverlayPrimitive[]` | 图元列表 |
| `legend` | `OverlayLegend` | 图例定义（FR-029） |
| `availability` | `AvailabilityState` | 不可用时 UI 提示而非静默空白（FR-031） |
| `opacity` | `float` | 默认值，UI 可覆盖（FR-028） |

### OverlayPrimitive — 图元联合类型

**v0.1 实现（H.264 用到的三类）**：

- `FilledRect` — `x/y/w/h/rgba`（宏块类型着色、QP 热力图）
- `BorderPath` — `points: list[(x,y)]` / `rgba` / `line_width` / `dashed`（划分边界、slice 边界）
- `Arrow` — `x0/y0/x1/y1/rgba/head_size`（运动矢量）

**v0.1 定义但不实现（后续标准必需，类型先占位）**：

- `LineSegment` — `x0/y0/x1/y1/rgba/line_width`（VTMBMS 的 `Line` 类型）
- `FilledPolygon` — `points: list[(x,y)]`（3–5 角点）/ `rgba`
  （VVC 的 GPM 几何划分；VTMBMS 的 `FlagPolygon`/`VectorPolygon`/`IntegerPolygon`）
- `ControlPoints` — `points: list[(x,y,dx,dy)]` / `rgba`
  （VVC Affine 的控制点 MV；VTMBMS 的 `AffineTFVectors`）

**为什么现在就定义后三类**：VTMBMS 的八种统计类型（[research §4.1](./research.md)）
已证明这五类图元都会用到。若 v0.1 只定义三类，v0.4 接入时需扩展联合类型
并改动渲染层分派逻辑——而渲染层属于 `gui/`，正是 v0.2 的 SC-204
（新增标准导致的 `gui/`+`core/` 改动 ≤ 200 行）要度量的部分。
现在多写三个 dataclass 的成本远低于后期返工。

**为什么抽象成图元而非直接绘制**：VQ Analyzer 的环路滤波可视化（research §1）
需要"逐样点着色 + 可点击边"这类新叠加，若叠加层与 H.264 宏块概念耦合，
后续扩展需改渲染层。图元化后 `overlay_builder` 是唯一需改动处。

### OverlayLegend

`title_zh` / `entries: list[LegendEntry]`（`label_zh` + `rgba`）/
`colormap`（连续量用，含 `min` / `max` / `ramp_name`）。

---

## 统计层

### StreamStatistics (FR-032/033/034)

`frame_sizes: list[int]` / `frame_types: list[FrameType]` /
`avg_qp_per_frame: list[float | None]` / `gop_summary: GopSummary` /
`avg_bitrate_bps: float | None` / `peak_bitrate_bps: float | None`
（帧率不可知时码率为 `None`）。

### GopSummary

`gop_lengths: list[int]` / `gop_length_histogram: dict[int, int]` /
`frame_type_counts: dict[FrameType, int]` / `avg_gop_length: float` /
`has_open_gop: bool | None`。

---

## 横切

### AnalysisIssue (FR-011)

`severity: Severity` / `code: str`（稳定错误码，如 `NAL_TRUNCATED`）/
`message_zh: str` / `nal_index: int | None` / `frame_decode_order: int | None` /
`bit_offset: int | None` / `byte_offset: int | None` / `source: SourceKind`。

定位字段全为可选但**至少一项非空**（否则问题无法定位，构造时校验）。

### 缓存策略（章程 VI.3）

| 缓存 | 键 | 默认上限 | 淘汰 |
|---|---|---|---|
| `DecodedFrame` | `decode_order` | 24 帧或 512MB（取先到） | LRU |
| `BlockInfo[]` | `decode_order` | 120 帧 | LRU |
| 缩略图 | `decode_order` | 全流（降采样至 ≤160px 宽） | 不淘汰 |
| `SyntaxNode` 树 | `nal_index` | 2000 个 NAL | LRU，参数集永驻 |

参数集语法树永驻是因为工具面板与逐帧关联随时需要，且数量极少。

---

## 数据流不变量

1. `ElementaryStream` 一旦构造即不可变；后续所有偏移均相对其字节起点
2. `FrameIndexEntry` 在索引完成后不可变；`display_order` 在全流索引完成后才可填
3. 任何呈现给用户的数值必须能追溯到 `source`；`derived` 值须在文档中记录推导公式
4. `AvailabilityState != available` 时对应数据字段必须为 `None` 或空集合，
   不得为零值——这是章程 I.1 在类型层面的强制