# Feature Specification: v0.4 VVC/H.266 分析

**Feature Branch**: `004-vvc-analysis`
**Created**: 2026-07-31
**Status**: Planned（未细化，待 v0.3 完成后展开）
**Depends on**: [`001-avc-core-mvp`](../001-avc-core-mvp/), [`002-hevc-analysis`](../002-hevc-analysis/)

## 目标

接入 VVC/H.266，完成四标准覆盖。VVC 工具集最庞大，是"编码工具可视化"价值最高的标准。

## 范围

### 新增能力

- **容器**：VVC in MP4（vvc1/vvi1）、TS、MKV、裸 Annex-B。
  FFmpeg 8.0.1 已具备 `vvc` 解码器与 `vvc_metadata`/`vvc_mp4toannexb` bsf（本机已验证）
- **语法层**：VPS/SPS/PPS/APS（自适应参数集）/PH（图像头）/SH（slice 头）、
  DCI、OPI、VVC SEI；新增 `syntax/vvc/` 子包。
  **已验证 FFmpeg CBS 含 `cbs_h266_syntax_template.c`**，
  故 `trace_headers` 可作为比对基准（与 v0.1 同法）
- **编码工具识别**（VVC 版，这是本 feature 的核心价值）：
  - 划分：QT + 多类型树（BT/TT 二叉三叉）、划分深度约束、双树（亮度/色度独立）、
    虚拟边界、子图像（Subpicture）、Tile/Slice/矩形切片
  - 帧内：67 种角度模式 + 广角、MIP（矩阵加权帧内预测）、CCLM（跨分量线性模型）、
    ISP（帧内子划分）、MRL（多参考行）、PDPC、DIMD/TIMD（若适用）
  - 帧间：Affine 运动补偿（4/6 参数）、SbTMVP、AMVR、BDOF、DMVR、
    GPM（几何划分模式）、CIIP（联合帧内帧间）、MMVD、SMVD、BCW（双向加权）、
    Merge 候选列表扩展、LIC（若适用）
  - 变换与量化：MTS（多变换选择）、LFNST（低频不可分变换）、SBT（子块变换）、
    变换跳过、DQ（依赖量化/网格量化）、色度联合编码 JCCR、缩放矩阵（APS 携带）
  - 环路滤波：去块（含长滤波器与色度）、SAO、**ALF/CC-ALF**（APS 携带滤波系数）、
    **LMCS**（亮度映射与色度缩放）
  - 其它：RPR（参考图像重采样）、加权预测、IBC、Palette、
    自适应色彩变换 ACT、参考图像列表（RPL）机制、GDR（渐进解码刷新）
- **逐块层**：QTMT 划分树、CU 预测模式与工具标志、Affine 控制点 MV、
  CU 级 QP、ALF 开关与滤波器索引、LMCS 参数
- **叠加层新增**：QTMT 划分（BT/TT 边界需区分）、ALF 开关、
  Affine 控制点可视化、GPM 划分线

### 逐块数据来源：VTM VTMBMS Block Statistics ✅

**已确定**。VTM master **内置**该设施，无需打补丁。源码级核对结论见
[v0.1 research.md §4.1](../001-avc-core-mvp/research.md)，要点：

- 实现位于 `source/Lib/CommonLib/dtrace_blockstatistics.{h,cpp}`
- 两个 DTrace 通道 `D_BLOCK_STATISTICS_ALL` 与 `D_BLOCK_STATISTICS_CODED`
  由编译期宏 `K0149_BLOCK_STATISTICS` 门控
- 采集函数 `getAndStoreBlockStatistics(const CodingStructure&, const UnitArea&)`
  是**解码期**取数（从 `CodingStructure` 读），decoder 侧即可产出
- 输出为 VTMBMS 文本格式：magic 行 `# VTMBMS Block Statistics` +
  `# Sequence size: [WxH]` + 每统计项一行 `# Block Statistic Type: <名>; <类型>; <附加信息>`，
  数据行 `BlockStat: POC <n> @( x, y) [WxH] <名>=<值>`
- 八种统计类型：`Flag`/`Vector`/`Integer`/`AffineTFVectors`/`Line`/
  `FlagPolygon`/`VectorPolygon`/`IntegerPolygon`
  （`Integer` 附取值范围，`Vector` 附 `Scale: N`）

**参照实现**：YUView 的 `YUViewLib/src/statistics/StatisticsFileVTMBMS.cpp`（GPLv3）
是现成的解析器，其分支逻辑可作参考。注意授权差异——**参考逻辑，不拷贝代码**。

从该参照中已提取的实现要点：

- 头部必须是文件顶部连续 `#` 行；类型 ID 不在文件中，按声明顺序分配
- 类型关键字用子串匹配，`AffineTFVectors` 必须先于 `Vector` 判定
- **数据行按 POC 分组，可记录每 POC 首行字节偏移以 seek**
  → 直接支持按需单帧加载（章程 VI.2），这条消除了原先"全流 trace 数 GB"的担忧
- 多边形形式 `@[(x,y)--(x,y)--(x,y)--]` 支持 3–5 角点 → 正是 GPM 几何划分所需

### 待评估：把 VTMBMS 作为逐块层统一中间格式

VTMBMS 的八种类型已覆盖标量/矢量/线段/仿射控制点/多边形，
与 v0.1 `OverlayPrimitive` 的设计需求高度吻合，且有现成工具生态。
本 feature 的 plan 阶段应评估：把 `BlockOverlay` 的序列化形式对齐到 VTMBMS，
使四个标准的逐块数据有统一的落盘格式，并可直接用 YUView 交叉验证。

### 剩余风险

- **VTM 解码速度**远低于 FFmpeg，逐帧交互体验需实测（缓解：按 POC seek + 缓存）
- **格式随版本变化**：需版本断言（章程 IV.3），可用 magic 行 + 类型声明集合比对
- **`BLOCK_STATS_AS_CSV` 开关**会把数据行改为纯分号分隔
  （`BlockStat;POC;x;y;w;h;name;value`），adapter 需同时识别两种形式
- **构建成本**：需自行编译带 `K0149_BLOCK_STATISTICS` 的 VTM
  （决定是否纳入 `scripts/build_vtm.sh`）

备选方案仍保留：为 FFmpeg vvcdec 补 side data（架构与 v0.1 完全同构、速度最快），
但鉴于 VTM 已有成熟设施且格式有工具生态支持，**VTM 路线为首选**。

### 特有难点

| 难点 | 说明 |
|---|---|
| **APS 参数集** | ALF/LMCS/缩放矩阵的系数在 APS 中携带，需跨 APS 关联到使用它的图像 |
| **图像头 PH** | VVC 引入 PH，参数可在 PH 或 SH 中出现（由标志决定），工具识别需处理两处来源 |
| **双树划分** | 亮度与色度划分树可独立，叠加层需支持分量切换显示 |
| **子图像** | Subpicture 边界与独立解码特性，语法树需体现层级 |
| **RPR** | 参考图像分辨率可不同于当前图像，MV 缩放语义变化 |
| **工具数量** | 工具项数量远超 H.264（预估 40+），工具面板需分类折叠与搜索 |

## Success Criteria（草案）

- SC-401: VPS/SPS/PPS/APS/PH/SH 解析与 `ffmpeg -bsf trace_headers` 零差异
- SC-402: 工具识别能区分至少 10 组 VVC 对照码流（VTM/VVenC 参数对照）
- SC-403: QTMT 划分树叠加与来源数据一致，BT/TT 边界可区分
- SC-404: ALF 与 LMCS 参数能正确关联到引用它的图像（APS 关联正确性）
- SC-405: 工具面板在 40+ 工具项下仍可用（分类折叠 + 搜索）

## 待明确项

- [x] ~~逐块来源~~ → 已定：VTM `D_BLOCK_STATISTICS_*`（VTMBMS 格式）
- [ ] 是否把 VTMBMS 作为四标准统一的逐块中间格式（plan 阶段评估）
- [ ] VTM 构建是否纳入仓库脚本（`scripts/build_vtm.sh`）还是要求用户自备
- [ ] 双树划分的叠加层交互设计（分量切换 vs 同屏显示）
- [ ] 是否支持多层 VVC（Scalability）— 倾向不支持
- [ ] 是否做环路滤波前后对比视图（对标 VQ Analyzer 的 Loop Filter Detail，
      见 [research.md §1](../001-avc-core-mvp/research.md)）— 需修改解码器取中间结果，倾向不做
