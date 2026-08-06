# Feature Specification: v0.3 AV1 分析

**Feature Branch**: `003-av1-analysis`
**Created**: 2026-07-31
**Status**: Planned（未细化，待 v0.2 完成后展开）
**Depends on**: [`001-avc-core-mvp`](../001-avc-core-mvp/), [`002-hevc-analysis`](../002-hevc-analysis/)

## 目标

接入 AV1。这是对 v0.1 架构的**更强扩展性检验**：AV1 的码流单元是 OBU 而非 NAL，
容器以 IVF/MP4/WebM 为主，与 H.26x 系列差异显著。

## 范围

### 新增能力

- **容器**：IVF、MP4、WebM/MKV、Annex-B（AV1 的 length-delimited 与低开销两种形式）
- **ES 格式扩展**：`ElementaryStream.format` 新增 `obu`（v0.1 已预留该取值）
- **语法层**：OBU 切分与 header 解析、Sequence Header、Frame Header、
  Tile Group、Metadata OBU、Temporal Delimiter；新增 `syntax/av1/` 子包。
  已验证 FFmpeg CBS 支持 av1（`trace_headers` 实测可输出 OBU header 与 Sequence Header）
- **编码工具识别**（AV1 版）：
  superblock 尺寸（64/128）、划分类型（含 T 型与 4:1 划分）、
  帧内工具（CfL、Paeth、平滑方向预测、Palette、Intra Block Copy、滤波帧内）、
  帧间工具（复合预测模式、Warped Motion、Global Motion、OBMC、
  Wedge/Diff-weighted 掩码预测、运动模式）、
  变换（多种变换核与尺寸、变换划分）、
  量化（分段量化 Segmentation、Delta Q、量化矩阵）、
  环路工具（CDEF、Loop Restoration 的 Wiener/自导滤波、超分辨率）、
  Film Grain 合成、参考帧机制（8 个参考槽、显示帧重排、show_existing_frame）、
  分块（Tile 行列、Tile Group）
- **逐块层**：superblock 划分树、block 预测模式、MV、块级 QP/segment id、
  CDEF 强度、变换类型与尺寸
- **叠加层新增**：superblock 划分（含 T 型）、CDEF 强度、segment id、变换划分

### 逐块数据来源：libaom inspect ✅

**已确定**。libaom 的 `examples/inspect.c` 通过
`aom_codec_control(&codec, AV1_SET_INSPECTION_CALLBACK, &ii)` 注册回调，
输出 JSON 数组（每解码帧一个对象）。源码级核对结论见
[v0.1 research.md §4.2](../001-avc-core-mvp/research.md)。

v0.1 实测确认：FFmpeg 的 AV1 解码路径（libdav1d 与内置 av1dec）
**不产出任何逐块 side data**，故必须走 libaom。

已确认的逐块字段（每项为 `mi_rows` × `mi_cols` 嵌套数组）：

`blockSize`、`transformSize`、`transformType`、`dualFilterType`、
`mode`、`uv_mode`、`motion_mode`、`compound_type`、`skip`、
`filter`（2 项）、`referenceFrame`（2 项）、
`motionVectors`（4 值：`mv[0].col/row`、`mv[1].col/row`）、
`cdef_level`、`cdef_strength`、`cfl_alpha_idx`、`cfl_alpha_sign`、
`delta_q`、`seg_id`、`intrabc`、`palette`、`uv_palette`

**枚举型字段自带 `"<name>Map"` 映射对象**（`blockSizeMap`、`modeMap`、
`referenceFrameMap` 等），把符号名映射到整数
→ 不需要我们硬编码 libaom 内部枚举，且枚举变更时能自动感知（利于章程 IV.3）。

帧级标量：`frame`、`showFrame`、`frameType`、`baseQIndex`、
`tileCols`、`tileRows`、`deltaQPresentFlag`、`deltaQRes`、
`config`（含 `MI_SIZE`）、`configString`（来自 `aom_codec_build_config()`）
→ **`configString` 用于版本断言**（章程 IV.3）。

有用选项：`--limit n`（限帧数，支持按需加载）、`-A/--all`、`-x/--compress`（行内 RLE）。

### 已知风险（源码级发现）

- **`inspect()` 分配固定 256MB 缓冲且不做边界检查**，源码注释直言
  "Totally unsafe but this speeds things up"。高分辨率 + 全层启用可能溢出。
  缓解：限制启用层数、对 UHD 素材先小规模验证、adapter 侧检测子进程异常退出并降级
- **`show_existing_frame` 的帧被 inspect 直接跳过**（注释称其无新信息），
  显示顺序映射需我们自己处理
- `CONFIG_INSPECTION` 未出现在 `inspect.c` 本身（该文件只用 `CONFIG_ACCOUNTING`
  门控 `-a/--accounting`），构建开关需在 CMake 层确认
- 本机 `brew list aom` 显示未安装，需自行编译（macOS arm64 构建可行性待验证）

### 架构影响点

AV1 是首个非 NAL 结构的标准，会检验以下抽象是否足够通用：

| 抽象 | 检验点 |
|---|---|
| `NalUnit` | 命名偏向 H.26x。可能需要重命名为 `CodedUnit` 或引入并列的 `ObuUnit` |
| `nal_scanner.py` | OBU 有显式 size 字段，无起始码竞争问题，扫描逻辑不同 |
| `FrameIndexEntry.frame_type` | AV1 帧类型（KEY/INTER/INTRA_ONLY/SWITCH）与 I/P/B 不对应 |
| `BlockOverlay` | AV1 的 T 型划分需要非矩形边界图元 |
| 显示顺序 | `show_existing_frame` 使一个编码帧可被多次显示 |

**若上述任一抽象需要破坏性修改，应在本 feature 的 plan 中记录，
并回溯评估是否是 v0.1 的设计缺陷。**

## Success Criteria（草案）

- SC-301: OBU 语法解析与 `ffmpeg -bsf trace_headers` 零差异
- SC-302: 工具识别能区分至少 6 组 AV1 对照码流（SVT-AV1 / libaom 参数对照）
- SC-303: superblock 划分树叠加与 libaom inspect 输出一致
- SC-304: `show_existing_frame` 场景的显示顺序正确

## 待明确项

- [ ] `NalUnit` 是否需要重命名/泛化（影响 v0.1 代码）
- [ ] T 型划分的叠加渲染方案
- [ ] libaom 构建是否纳入仓库脚本（`scripts/build_libaom.sh`）还是要求用户自备
- [ ] inspect JSON 是否转换为 VTMBMS 格式以统一逐块中间格式（见 v0.4 spec 的同名议题）
- [ ] 是否支持 Scalability（多层 AV1）— 倾向不支持
