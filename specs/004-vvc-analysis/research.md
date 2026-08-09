# Research: v0.4 VVC 分析

**Date**: 2026-08-07
**Feature**: `004-vvc-analysis`
**状态**: Phase 0 部分完成 —— 语法层路线全部验证通过；
逐块层（VTM）待定，见 §6

本文只记录**实测结论**（macOS darwin/arm64）。

---

## 结论摘要

| plan 的待验证项 | 结论 |
|---|---|
| VTM 可构建性（`K0149_BLOCK_STATISTICS`） | ✅ 构建一次成功，但**该宏默认已是 1**，真正要开的是 `ENABLE_TRACING`（见 §8） |
| `BLOCK_STATS_AS_CSV` 取舍 | ✅ 默认 0（YUView 兼容格式），保持默认；见 §8.3 |
| VTM 解码速度 | ✅ 320x240/10 帧：基线 59ms、带统计 89ms（+51%）；见 §8.4 |
| trace 能否只针对指定帧 | ✅ `--TraceRule` 支持 `poc>=N` 等条件；见 §8.2 |
| **APS 与图像的关联方式** | ✅ trace_headers 可见完整关联链，见 §4 |
| VTMBMS 作为统一中间格式 | ⏸ 暂不采用 —— 理由见 §8.5 |

⚠️ **VTM 的 block statistics 有一处自身缺陷**：遇到 IBC 或 Palette
编码的 CU 会直接抛异常中断。这是 P6 的主要约束，详见 §8.1。

**额外验证**（plan 未列但影响整条路线）：

| 项 | 结论 |
|---|---|
| ffmpeg 的 VVC 支持 | ✅ 解码器 `vvc`、demuxer `vvc`、bsf `vvc_metadata`/`vvc_mp4toannexb` |
| **trace_headers 的逐字段输出** | ✅ 与 H.264 同样详尽，2090 行含位偏移，SC-401 基准成立 |
| **编码器（造 fixture 的前提）** | ✅ vvenc 1.14.0 + vvdec 3.2.0（brew 安装，BSD-3） |
| **工具开关是否真进语法层** | ✅ **15/16 组在 SPS 标志位翻转**，见 §5 |

---

## 1. 工具链（已验证）

本机原先**没有 VVC 编码器** —— ffmpeg 8.0.1 只有解码器。经 brew 安装：

```bash
brew install vvenc vvdec
```

* `vvencapp` / `vvencFFapp` 1.14.0 —— Fraunhofer VVC 编码器（BSD-3）
* `vvdecapp` 3.2.0 —— Fraunhofer VVC 解码器（BSD-3），可作交叉验证

**对打包无影响**：编码器只用于 `gen_fixtures.py` 造测试码流，
角色同 x264/x265/libsvtav1。产品本身不编码（README「明确不做」第一条）。
`packaging/video_analyzer.spec` 的 `binaries`/`datas` 均为空 ——
外部工具一律靠 `vendor/` + 构建脚本，缺失时降级并由 `doctor` 报告（章程 IV.2）。

`vvencapp` 只吃 YUV，故 fixture 生成需两步：ffmpeg 合成 YUV → vvenc 编码。

---

## 2. trace_headers 基准（SC-401 的前提，已验证）

**必须显式指定 `-f vvc`**，否则只输出 NAL 头一行而无逐字段
（踩过的坑：不加时以为 VVC 的 CBS 不支持逐字段，实为 demuxer 探测路径不同）。

```bash
ffmpeg -f vvc -i x.266 -c:v copy -bsf:v trace_headers -f null -
```

20 帧 320x240 的流输出 **2090 行**，与 H.264 同样详尽 ——
每行含位偏移、字段名、二进制值、十进制值：

```
16          sps_seq_parameter_set_id                                 0000 = 0
20          sps_video_parameter_set_id                               0000 = 0
```

可见的结构：`Sequence Parameter Set`、`Picture Parameter Set`、
`Prefix Adaptation parameter set`、`Slice Header`（20 个）、`Extradata`。

**SC-401 成立** —— 与 v0.1/v0.2/v0.3 同法可做零差异比对。

---

## 3. 一条 20 帧的流已覆盖 v0.4 的主要难点

`vvencapp --preset faster` 默认产出的码流即含：

* SPS / PPS / **Prefix APS** / IDR_W_RADL / 20 个 Slice Header
* APS 内含完整 ALF 与 **CC-ALF** 系数字段
* Slice Header 内含 `sh_alf_aps_id_chroma`、`sh_alf_cc_cb_aps_id` 等引用字段
* 有 ALF 开/关的天然对照（部分 slice 的 `sh_alf_enabled_flag=0`）

即 fixture 门槛低，不需要精心构造就能测到 APS 关联。

---

## 4. APS 关联（SC-404，已验证可行）

关联链的两端在 trace 中都可见：

**APS 侧**（声明）：

```
16          aps_params_type                                           000 = 0     ← 0=ALF
19          aps_adaptation_parameter_set_id                         00111 = 7
24          aps_chroma_present_flag                                     1 = 1
25          alf_luma_filter_signal_flag                                 1 = 1
27          alf_cc_cb_filter_signal_flag                                1 = 1
```

**Slice Header 侧**（引用）：

```
35          sh_alf_enabled_flag                                         1 = 1
36          sh_num_alf_aps_ids_luma                                   001 = 1
44          sh_alf_aps_id_chroma                                      111 = 7    ← 指向 id=7
48          sh_alf_cc_cb_aps_id                                       111 = 7
52          sh_alf_cc_cr_aps_id                                       111 = 7
```

`aps_adaptation_parameter_set_id=7` 与 `sh_alf_*_aps_id=7` 对应 ——
**关联可由语法层自行完成**，不依赖 VTM 的 trace 输出。

这消除了 plan 风险表里「若 trace 不含 APS 归属则需自行关联」的不确定性：
自行关联本来就是可行路径，且 `(aps_id, aps_type, version)` 三元组
可复用 v0.1 的参数集版本管理机制。

---

## 5. 工具开关**真的**进语法层（SC-402，15/16 组）

这是本次 research 最重要的结论。AV1 那边的教训是 SVT-AV1 会忽略大半
`enable-*` 参数（序列头标志位不变），用它们造的「对照流」是假对照。
**VVC 这边没有这个问题。**

`vvencFFapp --fullhelp` 暴露的工具开关（501 行帮助）覆盖极全：

```
--ALF --CCALF --LMCS --MTS --LFNST --SBT --BDOF --DMVR --Affine --Geo
--CIIP --MMVD --MIP --MRL --BCW --SMVD --AMVR --IBC --DepQuant
--JointCbCr --SAO --DualITree --MaxMTTDepth --CTUSize --SbTMVP --ISP --PROF
```

实测 `--<Tool>=1` 与 `=0` 两版，比对 SPS 标志位：

| 工具 | SPS 字段 | on → off |
|---|---|---|
| ALF | `sps_alf_enabled_flag` | 1 → 0 ✅ |
| LMCS | `sps_lmcs_enabled_flag` | 1 → 0 ✅ |
| LFNST | `sps_lfnst_enabled_flag` | 1 → 0 ✅ |
| SBT | `sps_sbt_enabled_flag` | 1 → 0 ✅ |
| BDOF | `sps_bdof_enabled_flag` | 1 → 0 ✅ |
| Affine | `sps_affine_enabled_flag` | 1 → 0 ✅ |
| Geo (GPM) | `sps_gpm_enabled_flag` | 1 → 0 ✅ |
| MIP | `sps_mip_enabled_flag` | 1 → 0 ✅ |
| ISP | `sps_isp_enabled_flag` | 1 → 0 ✅ |
| SAO | `sps_sao_enabled_flag` | 1 → 0 ✅ |
| CIIP | `sps_ciip_enabled_flag` | 1 → 0 ✅ |
| MMVD | `sps_mmvd_enabled_flag` | 1 → 0 ✅ |
| DMVR | `sps_dmvr_enabled_flag` | 1 → 0 ✅ |
| IBC | `sps_ibc_enabled_flag` | 1 → 0 ✅ |
| JointCbCr | `sps_joint_cbcr_enabled_flag` | 1 → 0 ✅ |
| **MTS** | `sps_mts_enabled_flag` | **1 → 1** ⚠️ |

MTS 是唯一例外：`--MTS=0` 时 SPS 标志仍为 1，vvenc 另有
`--MTSImplicit` 控制。P4 造 MTS 对照流时改用该开关或
比对 `sps_explicit_mts_intra_enabled_flag`。

**15 组 > SC-402 要求的 10 组**，且都是语法层可见的真实差异。

---

## 6. 实施顺序：语法层先于逐块层

plan 原定 P0 就构建 VTM，实施时改为**先做语法层（P1–P5），再验 VTM**：

1. 语法层占 v0.4 的大部分工作量且**完全不依赖 VTM**
2. vvenc/vvdec 已足够造 fixture 与做交叉验证
3. 逐块数据只影响 P6/P7（叠加层）

事后看这个顺序是对的：P1–P5 交付后 VTM 才构建，
而 VTM 的实测结果（§8）暴露了一个会影响 fixture 设计的约束
（IBC 会让统计崩溃）—— 若一开始就编 VTM，那个约束会在
语法层尚未稳定时就搅进来。

**备选未启用**：spec 提过为 FFmpeg vvcdec 补 side data。
VTM 的解码速度实测可接受（§8.4），故不需要该方案。

---

## 8. VTM 与 VTMBMS 逐块数据（P6 的前提，已实测）

VTM 版本：`VVCSoftware_VTM` master（2026-08-08 克隆）。

### 8.1 ⚠️ VTM 自身的缺陷：IBC/Palette 会让 block statistics 崩溃

**这是 P6 最重要的约束。**

`dtrace_blockstatistics.cpp` 的两条写出路径都只覆盖
`MODE_INTRA` 与 `MODE_INTER`：

```cpp
switch (pu.cu->predMode) {
  case MODE_INTRA: ... break;
  case MODE_INTER: ... break;
  default: THROW("Invalid prediction mode");   // ← MODE_IBC(2) / MODE_PLT(3)
}
```

而 `PredMode` 有四个取值（`TypeDef.h:537`）：`MODE_INTER`=0、
`MODE_INTRA`=1、**`MODE_IBC`=2、`MODE_PLT`=3**。

实测：默认 vvenc 参数产出的流启用了 IBC，解码到含 IBC 的 CU 时
`writeAllCodedData` 与 `writeAllData` 都在同一处抛异常，
统计输出被截断（11126 B 后中断）。

**用 `--IBC=0` 编码的流可完整取数**（47359 数据行、10 帧全解、无 ERROR）。

对 adapter 的要求：
* 子进程异常退出时降级为 `unavailable` 并说明原因，
  **不能把截断的输出当完整数据用**（章程 I.1）
* 错误信息要指向真正的原因（「该流含 IBC/Palette 编码块，
  VTM 的统计设施不支持」），而非笼统的「解码失败」
* fixture 需专门造 `--IBC=0` 的版本供逐块测试用

不打补丁绕过：改 VTM 源码会让「用户自备的 VTM」与我们的行为不一致
（章程 IV.3 的版本适应）。如实报告限制更诚实。

### 8.2 构建与调用

```bash
git clone --depth 1 https://vcgit.hhi.fraunhofer.de/jvet/VVCSoftware_VTM.git
cd VVCSoftware_VTM && mkdir build && cd build
cmake .. -DCMAKE_BUILD_TYPE=Release -DENABLE_TRACING=ON
make DecoderApp -j8
```

产物在 `bin/umake/clang-17.0/arm64/release/DecoderApp`（路径含编译器与架构）。

**要开的宏不是 plan 写的那个**：`K0149_BLOCK_STATISTICS` 默认已是 1
（`TypeDef.h:121`），真正默认关闭的是 **`ENABLE_TRACING`**
（`TypeDef.h:117`，注释自承「开启后解码慢 15%」）。
block statistics 依赖 tracing 设施，故必须 `-DENABLE_TRACING=ON`。

调用：

```bash
DecoderApp -b in.266 -o /dev/null \
  --TraceFile=stats.txt --TraceRule="D_BLOCK_STATISTICS_CODED:poc>=0"
```

`--TraceRule` 支持 `poc>=N` / `poc==N` 条件 —— **可按帧取数**，
消除了 plan 风险表里「必须全流 trace」的担忧。

两条通道（不可同时用，VTM 有 CHECK 断言）：
* `D_BLOCK_STATISTICS_ALL` —— 全部预测相关数据
* `D_BLOCK_STATISTICS_CODED` —— 只写实际编码用到的，体积更小

### 8.3 输出格式（与 spec 记载一致）

```
# VTMBMS Block Statistics
# Sequence size: [320x 240]
# Block Statistic Type: PredMode; Integer; [0, 4]
# Block Statistic Type: Depth; Integer; [0, 7]
...
BlockStat: POC 15 @(   0,   0) [ 4x 4] Depth=4
BlockStat: POC 15 @(   0,   0) [ 4x 4] QT_Depth=4
BlockStat: POC 15 @(   0,   0) [ 4x 4] QP=29
```

74 个统计项，含 SC-403 需要的 **QT_Depth / BT_Depth / MT_Depth**
（QTMT 划分树）与双树的 `*_Chroma` 变体
（`Depth_Chroma`、`BT_Depth_Chroma`、`MT_Depth_Chroma`）——
P7 的双树分量切换有数据支撑。

`BLOCK_STATS_AS_CSV` 默认 0，输出上述 YUView 兼容格式。
**保持默认**：CSV 形式 YUView 不支持，而我们要保留用 YUView
交叉验证的能力。adapter 仍按 spec 要求识别两种形式
（按首个数据行的形态自动判定）。

### 8.4 性能：**体积是瓶颈，不是解码速度**

320x240 / 10 帧实测：

| 项 | 耗时 |
|---|---|
| 解码（无统计） | 59 ms |
| 解码 + `D_BLOCK_STATISTICS_CODED` | 89 ms（+51%） |

解码本身够快。但**输出体积按分辨率平方增长**：

| 分辨率 | 每帧统计输出 |
|---|---|
| 320x240 | 234 KB |
| 1080p（推算） | **6.2 MB** |
| UHD（推算） | **24.6 MB** |

这与 v0.3 的 libaom inspect 是同类问题（AV1 的 UHD 全量 31MB），
且当时的结论适用：**按需取数而非全量**。VTM 这边的手段是
`--TraceRule` 的 poc 条件（按帧）—— 但**没有「只取某些统计项」的开关**，
一帧就是全部 74 项。

故 P6 的实现约束：
* 按帧调用（`poc==N`），不全流 trace
* 单帧输出在 UHD 下约 25MB，解析成本需实测（v0.3 的 AV1
  在 31MB 时解析耗 403ms，超 SC-010 的 200ms 预算）
* 若 UHD 超预算，按 v0.3 的先例：如实记录并在 spec 显式放宽
  VVC 的逐块加载指标，不静默降标准

### 8.5 VTMBMS 暂不作为统一中间格式

spec 的待明确项之一。结论：**暂不采用**。

理由：VTMBMS 是纯文本、每个统计项一行，320x240 单帧就 234 KB。
作为四标准统一的落盘格式意味着 H.264/HEVC/AV1 的逐块数据也要
经这一层，而它们现有的路径（side data / C API / JSON）都更紧凑。
统一格式的收益（YUView 可读）不足以抵偿体积与解析成本。

保留的做法：`export/` 若要支持 YUView 交叉验证，
可作为**导出选项**而非内部中间格式。

## 9. 对 plan 的修订

1. **P0 全部完成**（语法层四项 + VTM 四项）
2. **新增依赖**：
   * vvenc/vvdec（brew，BSD-3）—— 仅用于 fixture 生成与交叉验证，不进产品
   * VTM DecoderApp（自行编译，BSD-3）—— P6 的运行期依赖，
     按现有模式进 `vendor/` + `scripts/build_vtm.sh`，不打进包
3. fixture 生成需两步（ffmpeg 合成 YUV → vvenc 编码），
   `gen_fixtures.py` 的 AV1 组是单步，VVC 组需调整
4. **`-f vvc` 必须显式指定**，否则 trace_headers 不出逐字段 ——
   这条要写进测试代码的注释，否则后人会重踩
5. **要开的宏是 `ENABLE_TRACING` 而非 `K0149_BLOCK_STATISTICS`**
   （后者默认已开）—— plan 的 Phase 0 表格该处记载有误
6. **P6 需要专门的 `--IBC=0` fixture**：VTM 的统计设施遇到 IBC/Palette
   会抛异常（§8.1），而 vvenc 默认启用 IBC
7. **VTMBMS 不作为统一中间格式**（§8.5）—— spec 的待明确项已决

## 10. P6 实现期的两处实测修正

P0 的 §8 是「能不能取到数」，本节是「取到的数怎么解释」——
两处只有真正解析 47359 行输出才会暴露的问题。

### 10.1 块的切分依据是行序，不是坐标

**色度树的数据行写的是亮度坐标。** `dtrace_blockstatistics.cpp:132`
在 `isChroma` 分支里写 `cu.Cb().x*2` / `cu.Cb().width*2` ——
已折算到亮度平面。故双树帧里亮度 CU 与色度 CU 会出现
**完全相同的 `(x, y, w, h)`**：实测 `vvc_ibc_off.266` 的 POC 7
有 302 处这样的重合。

按 `(x, y, w, h)` 聚合会把两棵树的统计项混进同一条记录 ——
色度的 `Depth_Chroma=3` 与亮度的 `Depth=4` 出现在同一个块上，
叠加层重复绘制，块计数也不对。

正确的切分是**按行序**：VTM 是「每个 CU 连续写出它的全部项」，
遇到锚点项即新块。锚点不能硬编码：

| 通道 | 首个写出项 |
|---|---|
| `D_BLOCK_STATISTICS_CODED` | `Depth` |
| `D_BLOCK_STATISTICS_ALL` | `PredMode` |

故实现取「文件首个数据行的项名」作亮度锚点，`Depth_Chroma` 作色度锚点。
两条通道实测均得 2874 条记录（2496 亮度 + 378 色度）、零孤立行、
两棵树零交叉污染。

⚠️ 连带结论：`parse_file` **必须保持原始行序**，
按 POC 排序或去重都会破坏切分依据。

### 10.2 多边形项不能按项名存

一个 GPM 的 CU 有**两条项名相同**的 `GeoMVL0`（两个分区各一条），
只有出现顺序能区分。用 `dict[项名] → 值` 存会让后者覆盖前者，
结果每个 GPM CU 只剩一片 —— 而 GPM 的定义就是两片。

故 `BlockRecord` 把多边形行单独收进 `polygons` 列表而非 `values` 字典。
另外多边形行的「位置」是角点列表而非 `[WxH]`，
故它们也不参与 §10.3 的退化位置修正。

### 10.3 `[ 0x 0]` 不是垃圾行，是局部双树的色度 CU

实测每帧有约 18 条锚点尺寸为 `[ 0x 0]` 的记录。它们是
**局部双树（local dual tree）里亮度区域无效的色度 CU** ——
`cu.lwidth()` 返回 0，但紧随其后的色度项行带着真实位置与尺寸
（如 `@( 232,  40) [ 8x 8]`）。

实测 18/18 个这类记录都能唯一恢复（后续行只有一种几何）。
**故不丢弃而是修正位置** —— 丢弃会丢掉真实存在的编码块（章程 I.1）。

### 10.4 值的形态有四种，不止标量与向量

花括号里的数字个数决定类型（源自三个不同的 format 串）：

| 个数 | 类型 | 项 |
|---|---|---|
| 2 | Vector | `MVL0`、`MVDL0`、`MotionBufL0` |
| 4 | Line | `GeoPartitioning`（GPM 划分线端点） |
| 6 | AffineTFVectors | `AffineMVL0`（三个控制点） |

另有多边形形式，其**位置**部分是角点列表 `@[(x,y)--(x,y)--...]`
而非 `@(x,y) [WxH]`（`GeoMVL0`）。

`Scale` 也不统一：`MVL0`/`MVL1` 是 4（VTM 写出前已从内部 1/16
右移到 1/4），但 `MotionBufL0/L1` 声明的是 16。故换算到
`MotionVector` 的 1/4 像素约定时按声明取值，不假定全是 4。

### 10.5 SC-403 需要专门的 fixture

`faster` 预设**产不出任何 BT/TT 划分** —— `vvc_ibc_off.266`
全 10 帧是纯四叉树，非方块 CU 数为 0，`BT_Depth`/`MT_Depth` 全为 0。
用它验证不了「BT/TT 可区分」。

新增 `vvc_qtmt.266`：`--preset medium --MaxMTTDepth=3
--MaxMTTDepthI=3 --QtbttExtraFast=0 --IBC=0`，
实测 1141 个非方块 CU、BT/MT 深度均大于 0，且解码零 ERROR。

### 10.6 性能：一次解码服务全部帧

`--TraceRule` 支持 `poc==N`，但 VTM 无论如何都要**全流解码**才走到目标帧。
故按帧调用会让「浏览 10 帧」跑 10 次解码。当前实现改为
一次解码后把全部帧填进缓存：

| 项 | 实测（320x240 / 10 帧） |
|---|---|
| 首帧（含解码 + 解析全部 10 帧） | 196–257 ms |
| 其余帧（命中缓存） | 1–2 µs |

远低于 SC-010 的 200ms 逐帧预算。**UHD 长流需要改回按帧取数**
（单帧约 25MB，全流内存不可承受）—— 那时 `poc==N` 的通路仍在，
但要接受每帧一次全流解码的代价。当前流规模下先取一次解码的收益。

## 11. P7 的两处实测发现（新图元与双树）

### 11.1 GPM 只在 `_ALL` 通道输出，且两条通道互斥

**这是 P7 最主要的约束。** `dtrace_blockstatistics.cpp` 里：

| 项 | `_CODED`（:969 起） | `_ALL`（:533 起） |
|---|---|---|
| `AffineMVL0/L1` | ✅ :1148 / :1164 | ✅ :671 / :687 |
| `GeoPartitioning`（划分线） | ❌ | ✅ :828 |
| `GeoMVL0/L1`（多边形） | ❌ | ✅ :848 / :873 |

而 `getAndStoreBlockStatistics`（:525）有
`CHECK(writeAll && writeCoded, "...Not both at once!")` ——
**两条通道不能同时开**。故要 GPM 就必须单独跑一次 `_ALL` 的解码。

实测代价（320x240 / 10 帧、`vvc_geo_affine.266`）：

| 通道 | 耗时 | 行数 | 体积 |
|---|---|---|---|
| `_CODED` | 101 ms | 39262 | 1.99 MB |
| `_ALL` | 207 ms | 126720 | 6.96 MB |

**决定：按需切换**。默认路径仍用 `_CODED`，
`get_geometry()` 用 `_ALL` 并单独缓存。理由是日常浏览不该为
一个可选叠加层付 3.5 倍体积；开启 GPM 叠加层时接受一次重跑。

⚠️ 连带：**Affine 在两条通道都有**，故只要仿射控制点的话
`get_blocks()` 就够了 —— `get_geometry()` 是为 GPM 而存在。
测试里专门锁住「默认通道拿不到 GPM」这一行为，
否则有人「优化」掉额外解码后 GPM 会静默消失。

### 11.2 GPM 的划分线是 CU 相对坐标，多边形是绝对坐标

同一个工具的两项数据用了**两套坐标系**。
`retrieveGeoPolygons`（:471 起）只给多边形加了 CU 左上角偏移：

```cpp
Position TL = cu.Y().topLeft();
geoPartitions[...]  = allGeoPartitionings[...];
linePositions[...]  = allGeoPartitioningLines[...];
for (auto geoPartIdx = 0; geoPartIdx < 2; geoPartIdx++)
  for (Position &polygonCorner : geoPartitions[geoPartIdx])
    polygonCorner.repositionTo(polygonCorner.offset(TL));   // ← 只有多边形
```

`linePositions` 不在这个循环里，故写出的线坐标仍是 CU 内偏移。
实测印证：CU `@(64,36) [16x8]` 的线是 `{16,2,0,3}` ——
落在 `0..16 / 0..8` 内，不在绝对范围 `64..80 / 36..44` 内。

**决定：在 adapter 内换算为绝对坐标**（章程 IV：工具的怪癖封在
adapter 内，上层坐标系统一）。换算后 `(80,38)→(64,39)`
正好是两个多边形的公共边端点，可交叉验证。

若不换算，划分线会画到画面左上角一小片区域里 ——
**症状是「线的位置明显不对」而非报错**，容易被当成渲染 bug 排查。

### 11.3 双树采用分量切换而非同屏

plan 的风险表倾向分量切换，实测支持这个选择：双树帧里亮度与色度
的划分不同且**几何常常重合**（§10.1），同屏叠两棵树会互相遮盖，
看不出任何一棵的结构。

实现为 `ViewState.show_chroma_tree` + 叠加层菜单里的一个勾选项。
`session.chroma_blocks()` 与 `session.blocks()` 并列，
**不给 `blocks()` 加分量参数** —— 其余三个标准没有独立色度树，
加一个恒为 None 的参数会污染通用接口。

`core/` 对新能力的分发用 `hasattr` 而非 `if codec == "vvc"`
（`blocks_for_overlay` / `chroma_blocks`）。实测 `gui/` 的
codec 字面量仍为 **0 处**、`core/` 为 5 处（上限 12）。

### 11.4 v0.1 预留的三个图元恰好够用

`models/blocks.py` 在 v0.1 就预留了 `LineSegment`、`FilledPolygon`、
`ControlPoints` 三个图元并注明「v0.1 不使用」，
`gui/views/overlay_layer.py` 的 `_draw_vector` 也已实现它们的绘制。
P7 实测**三个都刚好够用**，渲染层零改动。

唯一需要确认的是 `ControlPoints.points` 的语义：
渲染层画的是 `(x, y) → (x + dx, y + dy)`，即后两个数是**位移**
而非终点坐标。v0.1 的 docstring 只写了「控制点位移」，
P7 补全了说明，避免后人按终点填。
