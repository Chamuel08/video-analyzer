# Research: v0.1 核心框架 + H.264/AVC 分析

**Date**: 2026-07-31
**Feature**: `001-avc-core-mvp`

本文记录 v0.1 技术选型的调研结论。**标注"已本机验证"的条目均在 macOS darwin/arm64 +
FFmpeg 8.0.1 上实测过**；其余为文献调研结论，实现前需二次验证。

---

## 1. 对标产品能力盘点

### Elecard StreamEye Studio

套件由四个独立应用构成：StreamEye（码流深度分析，可下钻到宏块/CTU/superblock）、
Stream Analyzer（语法分析与 TS 校验）、Video Quality Estimator（客观指标）、
YUV Viewer（裸数据查看与比对），另有对应的命令行工具集。

关键视图（据官网截图说明）：柱状图导航 + DPB 可视化、缩略图导航、
划分与运动矢量叠加、语法结构树、差异可视化（Temperature / PSNR Clip 两种模式）、
选区 YUV 原始像素值。跨应用支持"绑定模式"同步与注释共享。

覆盖标准：MPEG-1/2、AVC、HEVC、MV-HEVC、VP9、AV1、VVC、AVS3、APV。
容器：MPEG-1 SS、MPEG-2 TS/PS、MP4/MOV、MKV/WebM、AVI、FLV、IVF、MXF、HEIC、DASH MPD。

**对 v0.1 的取舍**：本工具聚焦 StreamEye 那一个应用的能力（语法树 + 逐帧解码图 + 逐块叠加
+ 统计），明确不做质量指标与 TS 合规校验（拆到独立 feature）。

### ViCueSoft VQ Analyzer

值得借鉴的是它把**环路滤波过程本身**做成了可视化对象：Loop Filter 视图用绿/黄/红
区分强/弱/未滤波边界，Detail 模式展示逐样点滤波前后值并可点击查看滤波输入与边界强度，
SAO 视图显示模式与四个偏移量及 merge 标志箭头，ALF 视图显示每 CU 开关与滤波器索引。

**对 v0.1 的取舍**：这一层深度（滤波前后逐样点对比）需要修改解码器内部才能拿到中间结果，
v0.1 不做，记入 ROADMAP 后续评估。但**数据模型需为此预留**——这是把 `BlockOverlay`
设计成通用图元容器（着色块/边界线/矢量）而非硬编码几种叠加的原因。

### 开源参照

- **YUView** — 其 Statistics CSV 格式已成事实标准，v0.1 直接兼容以便复用其渲染做交叉验证
- **aomanalyzer**（xiph）— 基于 libaom `CONFIG_INSPECTION` 的 AV1 分析器，v0.3 的参照
- **GitlHEVCAnalyzer** — Qt + 修改版 HM，验证了"参考软件 + GUI"路线的可行性
- **hevcesbrowser** — 纯语法层浏览器，印证了语法层可独立于像素层交付（章程 II）

---

## 2. YUView Statistics CSV 格式（调研结论，需实现时验证）

分号分隔。`%` 开头为头部行，`%%` 为注释，无前缀为数据行。

头部：

```
%;syntax-version;v1.22
%;seq-specs;<basename>;<layerId>;<width>;<height>;<framerate>
%;type;<id>;<name>;<map|range|vector>
```

三种类型各自的后续行：

- `map` — 每个取值一行 `%;mapColor;<value>;R;G;B;A`
- `range` — `%;range;min;max;minR;maxR;minG;maxG;minB;maxB;minA;maxA`
  或 `%;defaultRange;min;max;<rampName>`（内置色带：heat/jet/hsv/hot/cool/spring/
  summer/autumn/winter/gray/bone/copper/pink/lines）
- `vector` — `%;vectorColor;R;G;B;A` + `%;scaleFactor;4`（分量除以该值得到像素精度）

`range` 类型可加 `%;scaleToBlockSize;1` 表示按块面积归一化（如系数密度）。

数据行固定 8 列：`POC;x;y;width;height;typeID;value_or_vecX;vecY`，第 8 列仅 vector 类型填。

```
0;64;32;16;16;1;26          # 标量：type 1 值 26
0;64;32;16;16;9;12;-8       # 矢量：scaleFactor=4 时为 (3.0, -2.0) 像素
```

**关键约束**：解析器按 (POC, type) 记录文件偏移，**同一 POC + type 的行必须连续**，
否则部分数据不显示。这直接约束了导出器的写出顺序 → 见 `contracts/` 与 tasks 中的导出任务。

对 H.264 的 `scaleFactor`：MV 为 1/4 像素精度，故 `scaleFactor = 4`。

---

## 3. FFmpeg 能力实测（已本机验证，FFmpeg 8.0.1）

这一节是 v0.1 范围限定为 H.264 的直接依据。

### 3.1 `trace_headers` 逐语法元素输出 — 可用

```
ffmpeg -loglevel trace -i in.h264 -c copy -bsf:v trace_headers -f null -
```

输出形如（**含比特偏移**，这正是 FR-009 需要的）：

```
[trace_headers] Sequence Parameter Set
[trace_headers] 0    forbidden_zero_bit    0 = 0
[trace_headers] 1    nal_ref_idc          11 = 3
[trace_headers] 3    nal_unit_type     00111 = 7
[trace_headers] 8    profile_idc    01100100 = 100
```

格式为 `<比特偏移> <元素名> <比特串> = <值>`。**H.264、HEVC、AV1 均实测可用**
（AV1 输出 OBU header / Sequence Header 等）。MP4 输入时会先经 mp4toannexb 正常工作。

CBS 支持的标准（本机源码树确认存在语法模板）：h264、h265、h266、av1、vp8、vp9、
mpeg2、jpeg。**即 VVC 语法层解析在 FFmpeg 中已具备**，这对 v0.4 是好消息。

**用途定位**：`trace_headers` 输出是**验证基准**（SC-004 的比对对象），
不作为主数据通路——它是非结构化 stderr 文本，章程 IV.4 禁止把这类输出作为主通路。
自研解析器产出结构化数据，用 trace_headers 做正确性交叉验证。

### 3.2 运动矢量导出 `+export_mvs` — 仅 H.264 可用

```
ffprobe -flags2 +export_mvs -show_frames \
  -show_entries frame=pict_type:frame_side_data=side_data_type in.h264
```

实测结果：

| 输入 | 帧类型 | side_data |
|---|---|---|
| H.264 (`out.h264`) | I | User Data Unregistered SEI |
| H.264 | B | **Motion vectors** ✅ |
| H.264 | P | **Motion vectors** ✅ |
| HEVC (`out.mp4`) | I/B/B/P | 仅 SEI，**无 Motion vectors** ❌ |
| AV1 (`out.ivf`) | I/P/P/P | **无 side data** ❌ |

### 3.3 逐块 QP `venc_params` — 仅 H.264/MPEG/VP9 可用

```
ffprobe -export_side_data +venc_params -show_frames \
  -show_entries frame_side_data=side_data_type in.h264
```

H.264 实测输出 `Video encoding parameters` ✅。

源码树 grep 确认 `AV_FRAME_DATA_VIDEO_ENC_PARAMS` 的生产者仅三处：
`h264dec.c`、`mpegvideo_dec.c`、`vp9.c`。**hevcdec / av1dec / vvcdec 均未实现**。

### 3.4 结论：v0.1 选 H.264 的技术依据

| 标准 | 语法层 (CBS) | 像素解码 | 逐块 MV | 逐块 QP | v0.1 可行 |
|---|---|---|---|---|---|
| H.264 | ✅ | ✅ | ✅ | ✅ | **是** |
| HEVC | ✅ | ✅ | ❌ | ❌ | 需 HM adapter |
| AV1 | ✅ | ✅ (libdav1d) | ❌ | ❌ | 需 libaom inspect |
| VVC | ✅ | ✅ | ❌ | ❌ | 需 VTM trace |

H.264 是唯一能纯靠 FFmpeg 打通三层的标准 → 用它把框架跑通，
后续标准通过新增 adapter 接入（章程 IV，跨版本不变量 3）。

---

## 4. 后续版本的逐块数据来源（源码级调研，v0.1 不实现）

用户已决策：**H.264 靠 FFmpeg，其余标准从开源软件获取**。以下为各标准的具体取数方案，
已核对上游源码，不是猜测。

### 4.1 VVC (v0.4) — VTM 的 VTMBMS Block Statistics ✅ 方案最明确

**结论**：VTM master 分支**内置**逐块统计导出，无需打补丁，且有现成的格式规范与参照解析器。

源码位置（已核对 `jvet/VVCSoftware_VTM` master）：

- `source/Lib/CommonLib/dtrace_blockstatistics.h` / `.cpp`
- 两个 DTrace 通道定义在 `dtrace_next.h` 的 `DTRACE_CHANNEL` 枚举中，
  由编译期宏 `K0149_BLOCK_STATISTICS` 门控：

  ```c
  #if K0149_BLOCK_STATISTICS
    , D_BLOCK_STATISTICS_ALL,
      D_BLOCK_STATISTICS_CODED,
  #endif
  ```

- 采集入口：`getAndStoreBlockStatistics(const CodingStructure& cs, const UnitArea& ctuArea)`，
  另有 `writeAllData` / `writeAllCodedData` 两种粒度
  （前者导出全部统计，后者仅导出码流中实际signal的）

**关键点：这是解码期采集**——从 `CodingStructure` 读取，
所以 decoder 侧即可产出，不需要重新编码。这正是本工具需要的。

输出格式（`writeBlockStatisticsHeader` 与 `dtrace_block_*` 的格式串）：

```
# VTMBMS Block Statistics
# Sequence size: [832x 480]
# Block Statistic Type: PredMode; Integer; [0, 4]
# Block Statistic Type: MVL0; Vector; Scale: 4
# Block Statistic Type: QP; Integer; [0, 51]
...
BlockStat: POC 0 @(  64,  32) [16x16] QP=26
BlockStat: POC 0 @(  64,  32) [16x16] MVL0={ -24,  -2}
```

`BlockStatisticType` 枚举八种：`Flag` / `Vector` / `Integer` / `AffineTFVectors` /
`Line` / `FlagPolygon` / `VectorPolygon` / `IntegerPolygon`。
`Integer` 带取值范围（如 `[0, 51]`），`Vector` 带 `Scale: N`
（`MVL0`/`MVDL0` 为 4，`MotionBufL0`/`MotionBufL1` 为 16）。

注意还有个 `BLOCK_STATS_AS_CSV` 编译开关，开启后数据行变为
`BlockStat;%d;%4d;%4d;%2d;%2d;%s;%d`（纯分号分隔）。头部不受该开关影响。

**参照实现**：YUView 有专门的解析器
`YUViewLib/src/statistics/StatisticsFileVTMBMS.cpp`（GPLv3），
其正则与分支逻辑可作为我们 adapter 的实现参考（注意授权：参考逻辑而非拷贝代码）。
它揭示的几个实现要点：

- 头部必须是文件顶部连续的 `#` 行，遇到首个非 `#` 行即停止解析头部
- 类型 ID 不在文件里，按声明顺序自动分配
- 判定类型关键字用**子串匹配**，`AffineTFVectors` 必须在 `Vector` 之前判定
  （否则会被 `Vector` 抢先命中）
- 数据行按 POC 分组，解析器记录每个 POC 首行的字节偏移以便 seek
  → **这正好支持我们的按需单帧加载**（章程 VI.2）
- 支持矩形块 `@( x, y) [ WxH]` 与多边形 `@[(x,y)--(x,y)--(x,y)--]`（3–5 个角点，
  用于 GPM 几何划分）

**这个格式值得作为本项目逐块层的统一中间格式吗？** 值得考虑：
它已覆盖标量/矢量/线段/仿射控制点/多边形五种图元，与我们 `OverlayPrimitive`
的设计需求高度吻合，且有现成工具生态。v0.4 的 plan 阶段应评估
把 `BlockOverlay` 的序列化形式对齐到 VTMBMS。

### 4.2 AV1 (v0.3) — libaom inspect ✅ 方案明确

`examples/inspect.c` 存在于 libaom 树中，通过
`aom_codec_control(&codec, AV1_SET_INSPECTION_CALLBACK, &ii)` 注册回调，
输出 **JSON 数组**（每解码帧一个对象）到 stdout。

已核对的逐块字段（每项为 `mi_rows` × `mi_cols` 嵌套数组）：

`blockSize`、`transformSize`、`transformType`、`dualFilterType`、
`mode`、`uv_mode`、`motion_mode`、`compound_type`、`skip`、
`filter`（2 项）、`referenceFrame`（2 项）、
`motionVectors`（4 值：`mv[0].col`、`mv[0].row`、`mv[1].col`、`mv[1].row`）、
`cdef_level`、`cdef_strength`、`cfl_alpha_idx`、`cfl_alpha_sign`、
`delta_q`（来自 `current_qindex`）、`seg_id`、`intrabc`、`palette`、`uv_palette`。

枚举型字段附带 `"<name>Map"` 对象（如 `blockSizeMap`、`modeMap`、`referenceFrameMap`），
把符号名映射到整数——**这解决了枚举值语义解析问题，不需要我们硬编码 libaom 的内部枚举**。

帧级标量：`frame`、`showFrame`、`frameType`、`baseQIndex`、`tileCols`、`tileRows`、
`deltaQPresentFlag`、`deltaQRes`，以及 `config`（含 `MI_SIZE`）与 `configString`
（来自 `aom_codec_build_config()`）→ **`configString` 可用于章程 IV.3 的版本断言**。

有用的选项：`--limit n`（限制帧数，支持按需加载）、`-A/--all`（启用全部层）、
`-x/--compress`（行内 RLE）。`show_existing_frame` 的帧被直接跳过
（注释说明其无新信息）→ 我们的显示顺序映射需自己处理这一点。

**实现风险（源码级发现）**：`inspect()` 分配固定 **256MB** 缓冲且**不做边界检查**，
源码注释直言 "Totally unsafe but this speeds things up"。
高分辨率 + 全层启用可能溢出。缓解：限制启用的层数、
对 UHD 素材先小规模验证、adapter 侧检测子进程异常退出。

`CONFIG_INSPECTION` 未出现在 `inspect.c` 本身（该文件只用 `CONFIG_ACCOUNTING`
门控 `-a/--accounting`），构建开关需在 CMake 层确认。
本机 `brew list aom` 显示未安装 → v0.3 需自行编译。

### 4.3 HEVC (v0.2) — 两条现成的 C API，方案已明确 ✅

**先纠正一个此前的判断**：HM 官方仓库托管在
[vcgit.hhi.fraunhofer.de/jvet/HM](https://vcgit.hhi.fraunhofer.de/jvet/HM)（GitLab），
不在 GitHub。已用 GitLab API 完整枚举 master 分支 557 个条目，结论：

- **HM 官方确实没有 VTM 那样的 block statistics 设施**。
  全树中与 trace/statistics 相关的只有 `source/Lib/TLibCommon/TComCodingStatistics.h`，
  而它是**CABAC 比特计数**（按语法元素类型聚合 bin 数与比特数，
  用于编码效率分析），**不是逐块空间统计**——拿不到"某个 CU 在哪、是什么模式"
- `source/Lib/TLibCommon/Debug.h` 提供的是环境变量驱动的文本调试输出
  （`DebugString_Structure`/`DebugString_Pred`/`printBlock` 等），给人读的日志，
  非结构化导出
- 分支只有三个：`master`、`dev-multiview444`、`HM-SCC-extensions`，均无分析分支

**但有两个现成的第三方 C API 包装，都是 YUView 生态的产物，二者皆可用：**

#### 方案 A：libde265 的 `de265_internals` API（`ChristianFeldmann/libde265`）

**关键**：该 API **只存在于 `internal` 分支，master 上没有**
（`libde265/de265_internals.h` 在 master 返回 404）。分支列表含
`internal`、`master`、`encoder`、`SHVC`、`frame-parallel` 等。

已核实的接口（`internal` 分支的 `de265_internals.h`）：

```c
// 布局查询：单位网格尺寸 + log2 单位大小
void de265_internals_get_CTB_Info_Layout(const de265_image*, int *widthInUnits, int *heightInUnits, int *log2UnitSize);
void de265_internals_get_CB_Info_Layout(...);
void de265_internals_get_PB_Info_layout(...);
void de265_internals_get_IntraDir_Info_layout(...);
void de265_internals_get_TUInfo_Info_layout(...);

// 数据提取：填充调用方分配的数组
void de265_internals_get_CTB_sliceIdx(const de265_image*, uint16_t *idxArray);
void de265_internals_get_CB_info(const de265_image*, uint16_t *idxArray);
void de265_internals_get_PB_info(const de265_image*, int16_t *refPOC0, int16_t *refPOC1,
                                 int16_t *x0, int16_t *y0, int16_t *x1, int16_t *y1);
void de265_internals_get_intraDir_info(const de265_image*, uint8_t *intraDir, uint8_t *intraDirChroma);
void de265_internals_get_TUInfo_info(const de265_image*, uint8_t *tuInfo);

// 可选：保存预测/残差/变换系数信号
enum de265_internals_param {
  DE265_INTERNALS_DECODER_PARAM_SAVE_PREDICTION = 0,
  DE265_INTERNALS_DECODER_PARAM_SAVE_RESIDUAL,
  DE265_INTERNALS_DECODER_PARAM_SAVE_TR_COEFF
};
void de265_internals_set_parameter_bool(de265_decoder_context*, enum de265_internals_param, int value);
```

**特点**：数组式（SoA）接口，调用方按 layout 分配数组后一次填充，
适合 numpy 直接接收（`np.frombuffer`），**无子进程、无文本解析**，
是四个标准中效率最高的取数形态。
`SAVE_PREDICTION`/`SAVE_RESIDUAL`/`SAVE_TR_COEFF` 还能拿到预测/残差/系数信号，
对标 VQ Analyzer 的深度视图（v0.1 range 外，但为后续留了口）。

注意：`libde265/visualize.h`（master 与 internal 都有）提供的是
`draw_CB_grid`/`draw_Motion`/`draw_QuantPY` 这类**把叠加画到像素缓冲**的函数——
对本项目**没用**，我们要数值不要它画好的图。别混淆这两组 API。

#### 方案 B：libHMDecoder 包装（`ChristianFeldmann/libHM`）

在 HM 之上加的 C API 层，位于 `source/App/libHMDecoder/libHMDecoder.{h,cpp}`。
分支：`master`、`HM16.15`、`HM16.0`、`compiledLibraries`、`originalSoftware` 等。

核心接口（master 分支）：

```c
std::vector<libHMDec_BlockValue> *libHMDEC_get_internal_info(
    libHMDec_context*, libHMDec_picture*, libHMDec_info_type type);
libHMDec_error libHMDEC_clear_internal_info(libHMDec_context*);
```

`libHMDec_info_type` 枚举（已核实的完整列表，**这是 HEVC 逐块能力的清单**）：

`LIBHMDEC_CTU_SLICE_INDEX`、`LIBHMDEC_CU_PREDICTION_MODE`、`LIBHMDEC_CU_TRQ_BYPASS`、
`LIBHMDEC_CU_SKIP_FLAG`、`LIBHMDEC_CU_INTRA_MODE_LUMA`、`LIBHMDEC_CU_INTRA_MODE_CHROMA`、
`LIBHMDEC_CU_ROOT_CBF`、`LIBHMDEC_PU_MERGE_FLAG`、`LIBHMDEC_PU_MERGE_INDEX`、
`LIBHMDEC_PU_UNI_BI_PREDICTION`、`LIBHMDEC_PU_REFERENCE_POC_0`、`LIBHMDEC_PU_MV_0`、
`LIBHMDEC_PU_REFERENCE_POC_1`、`LIBHMDEC_PU_MV_1`、
`LIBHMDEC_TU_CBF_Y/CB/CR`、`LIBHMDEC_TU_COEFF_TR_SKIP_Y/Cb/Cr`、
`LIBHMDEC_TU_COEFF_ENERGY_Y/CB/CR`

**类型系统值得注意**（`HM16.15` 分支保留了更完整的元信息 API）：

```c
typedef enum {
  LIBHMDEC_TYPE_FLAG = 0,          // 0/1 标志
  LIBHMDEC_TYPE_RANGE,             // 0..max
  LIBHMDEC_TYPE_RANGE_ZEROCENTER,  // -max..+max
  LIBHMDEC_TYPE_VECTOR,            // 矢量
  LIBHMDEC_TYPE_INTRA_DIR,         // HEVC 帧内方向 0..35
  LIBHMDEC_TYPE_UNKNOWN
} libHMDec_InternalsType;

unsigned int libHMDEC_get_internal_type_number();
const char  *libHMDEC_get_internal_type_name(unsigned int idx);
libHMDec_InternalsType libHMDEC_get_internal_type(unsigned int idx);
unsigned int libHMDEC_get_internal_type_max(unsigned int idx);
unsigned int libHMDEC_get_internal_type_vector_scaling(unsigned int idx);
const char  *libHMDEC_get_internal_type_description(unsigned int idx);
```

**这是运行期自描述的类型元信息**——类型名、种类、取值上限、矢量缩放因子都能查，
不需要硬编码。与 libaom 的 `<name>Map` 和 VTM 的 `# Block Statistic Type:` 声明
是同一设计思路（章程 IV.3 的版本适应性正好靠这类自描述接口）。
`libHMDec_get_version()` 可用于版本断言。

#### 方案对比与选择

| 维度 | A: libde265 internal | B: libHMDecoder | C: FFmpeg hevcdec 补丁 |
|---|---|---|---|
| 接口成熟度 | ✅ 已核实完整 API | ✅ 已核实完整 API + 自描述元信息 | ❌ 需自己写 |
| 数据形态 | 数组（SoA），可直接喂 numpy | `vector<BlockValue>` | side data |
| 解码速度 | 快（YUView wiki 称远快于 HM） | 慢（HM 本体） | 最快 |
| 权威性 | 独立实现，非参考软件 | ✅ 基于 HM 参考软件 | FFmpeg 实现 |
| 覆盖度 | CTB/CB/PB/IntraDir/TU + 预测残差系数 | CU/PU/TU 全套 + 系数能量 | 需自己决定 |
| 授权 | LGPL | HM 的 BSD 系 | LGPL/GPL |
| 分支风险 | ⚠️ 仅 `internal` 分支，非上游 master | ⚠️ 第三方 fork，非 HHI 官方 | 需维护补丁 |

**倾向：A 为首选，B 为交叉验证基准。**
A 速度快、数组接口效率高，适合交互式逐帧浏览；
B 基于参考软件因而权威，适合做 A 的正确性比对
（与 v0.1 用 `trace_headers` 校验自研解析器是同一思路）。
两者都是现成 C API，用 `ctypes`/`cffi` 绑定即可，**无需打补丁**，
故 C 方案降级为兜底。

**共同风险**：两者都是个人 fork 而非上游官方，需在仓库内固定 commit
（或 vendored 构建脚本），并用 `libHMDec_get_version()` /
libde265 版本宏做断言（章程 IV.3）。

### 4.4 共同的架构结论

| 标准 | 工具 | 集成方式 | 输出形式 | 自描述元信息 | 状态 |
|---|---|---|---|---|---|
| H.264 | FFmpeg | 子进程 | 二进制 side data | 无（需硬编码） | ✅ 本机实测可用 |
| HEVC | libde265 `internal` 分支<br>（校验用 libHMDecoder） | **C API 绑定** | 数组 (SoA) | 有（libHM 的类型查询 API） | ✅ API 已核实 |
| AV1 | libaom `inspect` | 子进程 | JSON | 有（`<name>Map`） | ✅ 源码已确认 |
| VVC | VTM `D_BLOCK_STATISTICS_*` | 子进程 | VTMBMS 文本 | 有（`# Block Statistic Type:`） | ✅ 源码已确认 |

**一个意外的收获**：除 H.264 外，三个标准的工具都提供**运行期自描述的类型元信息**
（libHM 的 `libHMDEC_get_internal_type_*` 系列、libaom 的 `<name>Map`、
VTM 的 `# Block Statistic Type: <名>; <类型>; <范围/Scale>`）。
这意味着 adapter 可以**从工具自身读取统计项的名称、种类、取值范围与矢量缩放因子**，
而不必硬编码——工具升级新增统计项时能自动感知。
这对章程 IV.3（版本断言）与章程 I（数据真实性）都是有利条件，
`BlockInfo` 的设计应支持这种动态发现的统计项，而非只有固定字段集。

**四条对 v0.1 架构的确认**：

1. **adapter 隔离是必需的**（章程 IV）——四个标准四种取数机制、
   两种集成方式（子进程 vs C API 绑定）、三种输出格式，
   没有隔离层会让 `core/` 变成 if-else 泥潭
2. **adapter 不能假定"子进程 + 解析输出"这一种形态**——HEVC 走的是
   `ctypes` 绑定 C API 直接拿数组，与其余三个的子进程形态完全不同。
   `adapters/` 的基类协议必须只约定"输入帧号 → 输出 `BlockInfo[]`"，
   不得在协议层泄漏进程调用假设
3. **按需单帧加载是可实现的**——VTMBMS 按 POC 分组可 seek、
   libaom inspect 有 `--limit`、libde265/libHM 是逐图像 API；章程 VI.2 不是空想
4. **`BlockOverlay` 的图元抽象方向正确**——VTMBMS 的八种类型
   （含多边形、仿射控制点、线段）验证了"通用图元容器"比"硬编码几种叠加"更合适；
   v0.4 应评估直接对齐 VTMBMS 的类型体系

**共同风险与缓解**：

| 风险 | 缓解 |
|---|---|
| 参考软件解码速度远低于 FFmpeg | 按需单帧提取 + LRU 缓存（章程 VI.2/VI.3）；HEVC 首选 libde265 而非 HM 正是出于速度 |
| 输出格式/API 随版本变化 | 版本断言（章程 IV.3）：libHM 用 `libHMDec_get_version()`，libaom 用 `configString`，VTM 用 magic 行 + 类型声明集合比对 |
| HEVC 的两个库都是个人 fork 而非上游官方 | 仓库内固定 commit 或提供 vendored 构建脚本；用自描述类型 API 检测接口漂移 |
| libaom `inspect()` 固定 256MB 缓冲无边界检查 | 限制启用层数；UHD 先小规模验证；adapter 检测子进程异常退出并降级 |

---

## 5. GUI 技术选型：PySide6

用户已决策桌面 GUI 形态。选 PySide6（Qt for Python）而非 PyQt6 或 Tkinter：

- **LGPL 授权** — PyQt6 为 GPL/商业双授权，会传染本项目授权选择
- **QGraphicsView 框架** — 内置场景图、变换、视口裁剪，正是"大图 + 多叠加层 + 缩放平移"
  的现成解法。自己在 Canvas 上实现等价能力成本高
- **QDockWidget** — 多面板停靠布局，对标 StreamEye 的多窗口体验
- **QAbstractItemModel** — 语法树可能有数十万节点，Qt 的模型/视图分离支持懒加载，
  避免一次性构造全部节点对象（配合章程 VI.1）
- **本机状态**：`brew list qt` 显示未安装 → PySide6 经 pip 安装（自带 Qt 运行时，无需 brew）

**性能注意点**（记入 plan 的风险）：
- Python 侧逐宏块构造 QGraphicsItem 在 UHD（8160 个宏块/帧）可能过慢 →
  叠加层考虑整层预渲染为 QImage 而非逐块 item
- 缩略图条需异步生成 + 降采样

---

## 6. 语法层解析器：自研 vs 绑定

v0.1 自研 Python 比特流解析器（H.264 的 SPS/PPS/slice header）而非绑定 libavcodec CBS：

**理由**：
1. 需要**逐元素比特偏移**（FR-009），CBS 虽内部有此信息但未通过公开 API 暴露结构化输出
2. 章程 IV.4 禁止把非结构化 stderr 作为主通路
3. H.264 参数集与 slice header 的语法量可控（数百个元素），Python 实现可行
4. 坏流容错行为需要自己掌控（章程 II.1、FR-011）——CBS 遇错的行为不完全可控
5. 无需编译扩展，降低跨平台构建成本

**代价**：解析正确性需自证 → 用 `trace_headers` 输出做逐元素自动比对（SC-004）。

**性能边界**：只解析参数集与 slice header（每帧一次），**不解析 slice data**
（宏块层留给 FFmpeg side data）。故解析成本与帧数线性相关但常数很小，
UHD 长流的索引瓶颈在 I/O 与 NAL 扫描而非语法解析。

NAL 扫描需处理起始码竞争（emulation prevention）：查找 `00 00 01` 时须正确跳过
`00 00 03`，且 RBSP 提取须去除 emulation prevention byte。

---

## 参考来源

- [Elecard StreamEye Studio](https://elecard.com/products/video-analysis/streameye-studio)
- [Elecard StreamEye Studio Release Notes](https://www.elecard.com/docs/en/ReleaseNotes/index.html)
- [Elecard Video Analyzers Now Support VVC](https://elecard.com/news/elecard-video-analyzers-now-support-vvc)
- [VQ Analyzer — Guided Tour: In-loop filtering](https://medium.com/vicuesoft-techblog/vq-analyzer-guided-tour-in-loop-filtering-da04c311e60d)
- [YUView Statistics Extension Syntax](https://github.com/IENT/YUView/wiki/Statistics-Extension-Syntax)
- [IENT/YUView](https://github.com/IENT/YUView)
- [xiph/aomanalyzer](https://github.com/xiph/aomanalyzer)
- [menyangyang/GitlHEVCAnalyzer](https://github.com/menyangyang/GitlHEVCAnalyzer)
- [virinext/hevcesbrowser](https://github.com/virinext/hevcesbrowser)
- [FFmpeg Codecs Documentation](https://ffmpeg.org/ffmpeg-codecs.html)
- [github/spec-kit — spec-driven.md](https://github.com/github/spec-kit/blob/main/spec-driven.md)
