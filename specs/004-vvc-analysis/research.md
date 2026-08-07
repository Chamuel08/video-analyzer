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
| VTM 可构建性（`K0149_BLOCK_STATISTICS`） | ⏸ 未做 —— 先用 vvenc/vvdec 推进语法层，见 §6 |
| `BLOCK_STATS_AS_CSV` 取舍 | ⏸ 依赖 VTM |
| VTM 解码速度 | ⏸ 依赖 VTM |
| trace 能否只针对指定帧 | ⏸ 依赖 VTM |
| **APS 与图像的关联方式** | ✅ trace_headers 可见完整关联链，见 §4 |
| VTMBMS 作为统一中间格式 | ⏸ 依赖 VTM |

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

## 6. 逐块层（VTM）暂缓的理由

plan 原定 P0 就构建 VTM，实施时改为**先推进语法层**：

1. VTM 仓库远大于 libaom，构建耗时长，而语法层（P2/P3/P4）
   占 v0.4 的大部分工作量且**完全不依赖 VTM**
2. vvenc/vvdec 已足够造 fixture 与做交叉验证
3. 逐块数据只影响 P6/P7（叠加层），可在语法层交付后再接

VTM 的四项待验证（构建、CSV 开关、解码速度、按帧 trace）
留待 P6 前完成。plan 的 Performance Goals 已预告
「本 feature 唯一可能需要放宽 v0.1 阈值的地方」——
那个判断需要 VTM 实测数据支撑，届时补入本文。

**备选**：spec 提过为 FFmpeg vvcdec 补 side data（架构与 v0.1 同构、速度最快）。
若 VTM 实测速度不可接受，该方案重新进入视野。

---

## 7. 对 plan 的修订

1. **P0 拆分**：语法层相关四项已完成，VTM 相关四项移至 P6 前
2. **新增依赖**：vvenc/vvdec（brew，BSD-3），仅用于 fixture 生成与交叉验证
3. fixture 生成需两步（ffmpeg 合成 YUV → vvenc 编码），
   `gen_fixtures.py` 的 AV1 组是单步，VVC 组需调整
4. **`-f vvc` 必须显式指定**，否则 trace_headers 不出逐字段 ——
   这条要写进测试代码的注释，否则后人会重踩
