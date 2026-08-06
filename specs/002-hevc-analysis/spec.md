# Feature Specification: v0.2 HEVC/H.265 分析

**Feature Branch**: `002-hevc-analysis`
**Created**: 2026-07-31
**Status**: Planned（未细化，待 v0.1 完成后展开）
**Depends on**: [`001-avc-core-mvp`](../001-avc-core-mvp/)

## 目标

在 v0.1 建立的三层架构上接入 HEVC/H.265，验证"新增标准 = 新增 adapter + 新增 syntax 子包"
这一扩展模型（章程 IV、跨版本不变量 3）。

## 范围

### 新增能力

- **容器**：HEVC in MP4（hvc1/hev1）、TS、MKV、裸 Annex-B
- **语法层**：VPS/SPS/PPS 三级参数集、slice segment header、HEVC SEI；
  新增 `syntax/hevc/` 子包，复用 `bitreader.py`、`nal_scanner.py`、`tree.py`
- **编码工具识别**（对应 v0.1 的 FR-014，HEVC 版）：
  CTU 尺寸、四叉树深度范围、TU 尺寸范围、AMP、SAO、
  强帧内平滑、PCM、变换跳过、符号数据隐藏、
  时域 MV 预测、加权预测、跨分量预测、残差自适应变换、
  分块结构（tile / WPP / slice segment）、
  RExt 工具（若 profile 适用）、位深与色度格式
- **逐块层**：CTU 四叉树划分、CU 预测模式、PU 分区、MV、CU 级 QP、SAO 参数
- **叠加层新增**：CTU 四叉树边界、SAO 类型着色

### 逐块数据来源：libde265 `internal` API（libHMDecoder 作校验基准）✅

方案已明确，**无需打补丁**。源码级核对详见
[v0.1 research.md §4.3](../001-avc-core-mvp/research.md)。

三个已核实的事实：

1. v0.1 本机实测：**FFmpeg 的 HEVC 解码器不产出 `export_mvs` 与 `venc_params`
   side data**（`AV_FRAME_DATA_VIDEO_ENC_PARAMS` 的生产者只有
   `h264dec.c`/`mpegvideo_dec.c`/`vp9.c`）
2. **HM 官方**（[vcgit.hhi.fraunhofer.de/jvet/HM](https://vcgit.hhi.fraunhofer.de/jvet/HM)，
   GitLab 托管，非 GitHub）**确实没有** VTM 那样的 block statistics 设施。
   已用 GitLab API 枚举 master 全部 557 个条目确认：唯一相关文件
   `TComCodingStatistics.h` 是 **CABAC 比特计数**（按语法元素聚合 bin 数与比特数），
   拿不到"某个 CU 在哪、是什么模式"；`Debug.h` 只有环境变量驱动的文本日志。
   分支仅 `master`/`dev-multiview444`/`HM-SCC-extensions`，无分析分支
3. **但有两个现成的第三方 C API 包装可用**，都出自 YUView 生态

#### 首选：libde265 的 `de265_internals` API

`ChristianFeldmann/libde265` 的 **`internal` 分支**（注意：master 上无此文件）。
已核实接口：布局查询 `de265_internals_get_{CTB,CB,PB,IntraDir,TUInfo}_*_Layout`
（返回 `widthInUnits`/`heightInUnits`/`log2UnitSize`）+ 数据提取
`de265_internals_get_{CTB_sliceIdx,CB_info,PB_info,intraDir_info,TUInfo_info}`。

`PB_info` 一次返回六个数组：`refPOC0`/`refPOC1`/`x0`/`y0`/`x1`/`y1`。

**选它的理由**：数组式（SoA）接口可用 `np.frombuffer` 直接接收，
无子进程、无文本解析，是四标准中效率最高的取数形态；LGPL；速度远快于 HM。
另有 `SAVE_PREDICTION`/`SAVE_RESIDUAL`/`SAVE_TR_COEFF` 三个开关可取
预测/残差/系数信号，为后续深度视图留口。

⚠️ **不要混淆 `visualize.h`**：那组 `draw_CB_grid`/`draw_Motion`/`draw_QuantPY`
是把叠加**画到像素缓冲**的函数，对本项目没用——我们要数值，不要它画好的图。

#### 校验基准：libHMDecoder

`ChristianFeldmann/libHM` 的 `source/App/libHMDecoder/`（在 HM 之上加的 C API 层）：
`libHMDEC_get_internal_info(ctx, pic, type)` 返回 `vector<libHMDec_BlockValue>`。

`libHMDec_info_type` 覆盖 CU/PU/TU 全套：预测模式、transquant bypass、skip 标志、
帧内模式（亮度/色度）、root CBF、merge 标志与索引、单双向预测、
双列表参考 POC 与 MV、各分量 CBF、变换跳过标志、各分量系数能量。

**它基于参考软件因而权威**，适合做 libde265 的正确性比对——
与 v0.1 用 `trace_headers` 校验自研解析器同一思路（见 SC-205）。

`HM16.15` 分支另有自描述元信息 API：`libHMDEC_get_internal_type_name`/`_type`/
`_type_max`/`_type_vector_scaling`/`_type_description`，
类型种类 `FLAG`/`RANGE`/`RANGE_ZEROCENTER`/`VECTOR`/`INTRA_DIR`。
**统计项名称、取值范围、矢量缩放因子均可运行期查询，无需硬编码**（利于章程 IV.3）；
`libHMDec_get_version()` 用于版本断言。

#### 兜底：为 FFmpeg hevcdec 补 side data

架构与 v0.1 完全同构、速度最快，但需维护补丁与自编译分发。
鉴于前两条都是现成 C API（`ctypes`/`cffi` 绑定即可），**降为兜底**。

#### 共同风险

两个库都是**个人 fork 而非上游官方**，需在仓库内固定 commit
或提供 vendored 构建脚本，并用自描述类型 API 检测接口漂移。

### 架构影响：adapter 不能假定子进程形态

HEVC 走 `ctypes` 绑定 C API 直接拿数组，与 H.264（FFmpeg 子进程）、
AV1（libaom 子进程 + JSON）、VVC（VTM 子进程 + 文本）形态完全不同。

**这是对 v0.1 adapter 基类协议的第一次真实检验**：若协议层泄漏了"子进程调用"假设
（签名带命令行参数、返回值是文件路径），本 feature 就需重构 `adapters/base`。
v0.1 的 plan 已把"接口签名以帧为单位、返回本仓库模型"列为硬约束。

**语法层无此问题**：FFmpeg CBS 含 h265 语法模板，
`ffmpeg -bsf trace_headers` 可作比对基准（与 v0.1 同法，见 SC-201）。

## 不变的部分

以下 v0.1 产物不应因本 feature 而修改（若必须修改，说明 v0.1 的抽象有缺陷）：

- `ElementaryStream` 契约（仅扩展 `codec` 取值为 `hevc`）
- `BlockOverlay` / `OverlayPrimitive` 数据模型
- `gui/` 全部视图代码（叠加层新增类型通过 `OverlayKind` 扩展，不改渲染逻辑）
- `core/session.py`、`core/cache.py`、`core/index_builder.py` 的接口
- `export/` 的 JSON 与 CSV 导出框架（schema 版本升为 v2 或增加 codec 分支）

**验证方式**：本 feature 完成后统计 `001` 阶段文件的改动行数。
若 `gui/` 与 `core/` 改动显著，说明抽象需重构——这个度量本身是 v0.1 架构的验收。

## Success Criteria（草案）

- SC-201: HEVC 的 VPS/SPS/PPS/slice header 解析与 `ffmpeg -bsf trace_headers` 零差异
  （已验证 FFmpeg CBS 支持 h265）
- SC-202: 工具识别能区分至少 6 组 HEVC 对照码流（x265 参数对照）
- SC-203: CTU 四叉树划分叠加与来源数据一致
- SC-204: 新增标准导致的 `gui/` + `core/` 改动 ≤ 200 行（架构扩展性验收）
- SC-205: **libde265 与 libHMDecoder 双源交叉验证**——对同一码流抽样 100 个 CU/PU，
  两个库给出的预测模式、MV、参考 POC 差异数为 0。
  若出现冲突，按章程 I.4 同时展示两者并标注冲突，不得静默择一
- SC-206: `adapters/base` 协议**无需修改**即可容纳 C API 绑定形态的 adapter
  （若需修改则记入 Complexity Tracking 并回溯评估 v0.1 抽象缺陷）

## 待明确项

- [x] ~~逐块数据来源~~ → 已定：libde265 `internal` 分支的 `de265_internals` API，
      libHMDecoder 作交叉验证基准（API 已核实，见上）
- [ ] 两个库的构建方式：vendored 构建脚本（`scripts/build_libde265.sh`）
      还是要求用户自备预编译库
- [ ] libde265 的 CU 级 QP 从哪个接口取——已核实的接口里没有直接的 QP 数组，
      需确认 `CB_info` 是否编码了 QP，或改用 libHMDecoder 取 QP
- [ ] `de265_internals_get_CB_info` 返回的 `uint16_t` 位域含义（需读实现）
- [ ] 是否支持 MV-HEVC（多视点）— 倾向不支持
- [ ] 是否支持 SCC（屏幕内容编码）工具集
- [ ] RExt 高位深/4:4:4 的支持范围
