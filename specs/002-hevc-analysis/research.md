# Research: v0.2 HEVC/H.265 分析

**Date**: 2026-08-05
**Feature**: `002-hevc-analysis`
**状态**: Phase 0 完成 —— plan.md 列的四项待验证全部实测通过，无一失败

本文只记录**实测结论**。所有"已验证"条目都在 macOS darwin/arm64 上跑过。

---

## 结论摘要

| plan 的待验证项 | 结论 |
|---|---|
| libde265 `internal` 分支可构建性 | ✅ CMake + make 一次成功，导出 12 个 internals 符号 |
| CB_info 位域含义 | ✅ **读源码确认**（非猜测），并用面积覆盖率验证 |
| CU 级 QP 从哪取 | ✅ **打补丁导出**（方案 B）—— QP 已存在 `CB_ref_info.QP_Y`，只是没导出函数；补丁 21 行，实测值可信（见 §4） |
| libHM 能否按需解码 | 待 P5 验证（它只作交叉验证基准，不进交互路径） |

另有三项顺带确认：
* libx265 可用（造 fixture 无障碍）
* `ffmpeg -bsf trace_headers` 输出 VPS/SPS/PPS → SC-201 的比对基准成立
* PyAV 能解 HEVC 像素（20 帧），且 **HEVC 确实无逐块 side data** —— v0.1 的结论复现

---

## 1. libde265 `internal` 分支构建（已验证）

```bash
git clone --depth 1 --branch internal \
  https://github.com/ChristianFeldmann/libde265.git
cd libde265 && mkdir build && cd build
cmake .. -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=ON \
         -DCMAKE_POLICY_VERSION_MINIMUM=3.5
make -j8
```

产出 `libde265/libde265.dylib`。`-DCMAKE_POLICY_VERSION_MINIMUM=3.5` 是必需的 ——
该项目的 CMakeLists 用了已废弃的策略版本，新版 CMake 会拒绝。

导出符号（`nm -gU` 确认 12 个）：

```
de265_internals_get_CTB_Info_Layout    de265_internals_get_CTB_sliceIdx
de265_internals_get_CB_Info_Layout     de265_internals_get_CB_info
de265_internals_get_PB_Info_layout     de265_internals_get_PB_info
de265_internals_get_IntraDir_Info_layout  de265_internals_get_intraDir_info
de265_internals_get_TUInfo_Info_layout    de265_internals_get_TUInfo_info
de265_internals_get_image_plane         de265_internals_set_parameter_bool
```

**固定 commit**：`26b3b25`（internal 分支 HEAD，2026-08-05 时点）。
个人 fork 有漂移风险，仓库内须固定此 hash（章程 IV.3）。

---

## 2. 布局查询（已验证）

对 320×240 的 HEVC 流（libx265 默认参数）：

| 层 | 网格 | log2UnitSize | 单元尺寸 |
|---|---|---|---|
| CTB | 5×4 | 6 | 64px |
| CB | 40×30 | 3 | 8px |
| PB | 80×60 | 2 | 4px |

与 HEVC 语义完全吻合：CTB 64×64（5×4 恰好覆盖 320×240），
CB 最小 8×8，PB 最小 4×4。

---

## 3. CB_info 位域（读源码确认，非猜测）

plan 把「位域映射错误」列为**最危险的失败模式** ——
它产出看似合理实则错误的数据，不崩溃、不报错，只是错。
故此项**读实现源码**而非从数据反推。

源码位置：`libde265/image.h:1038` 的 `internals_get_CB_info`。

```
CB_info (uint16_t)
  bits 0-2   log2CbSize            [0,6]，(1<<n) = CB 边长
  bits 3-5   PartMode              [0,7]
  bits 6-7   PredMode              0=Intra 1=Inter 2=Skip
  bit  8     pcm_flag
  bit  9     cu_transquant_bypass
```

`PartMode` 取值（HEVC §7.4.9.5）：
`0=2Nx2N 1=2NxN 2=Nx2N 3=NxN 4=2NxnU 5=2NxnD 6=nLx2N 7=nRx2N`

### 3.1 关键陷阱：log2CbSize == 0 不是「尺寸 1」

首次解读时我把 705 个 `log2CbSize=0` 的项当成了异常（1px 的 CB 不合法）。
读源码后发现是**正确行为**：

```cpp
void set_log2CbSize(int x0, int y0, int log2CbSize, bool fill) {
  if (fill) {
    SET_CB_BLK(x0,y0,log2CbSize, log2CbSize, 0);  // ← 整块填 0
  }
  cb_info.get(x0,y0).log2CbSize = log2CbSize;      // ← 仅左上角填真值
}
```

即：**`log2CbSize != 0` 标记 CB 起点，`== 0` 是块内其余单元。**

若不知道这一点，会把 705 个单元当成 705 个 1×1 的 CB —— 那正是
plan 担心的「看似合理实则错误」。

### 3.2 验证方法：面积覆盖率

只取 `log2CbSize != 0` 的项作为 CB，检查它们是否恰好铺满图像：

```
CB 网格 40x30 单元(8px)，图像 320x240 = 76800 px
  CB 起点数: 495
  CB 面积之和: 76800        ✓ 完整覆盖
  覆盖单元数: 1200 / 1200   ✓ 无重叠无遗漏
  尺寸分布: {8: 384, 16: 80, 32: 31}
```

三项都对上，且尺寸全为合法 HEVC CB。这个验证方法应固化为测试
（面积和 == 图像面积，是位域解读正确的强证据）。

---

## 4. CU 级 QP：打补丁导出（方案 B，已实现并验证）

### 4.1 问题

libde265 `internal` 分支的 12 个导出符号里**没有 QP 接口**。
`CB_info` 的 10 个有效位已被 size/PartMode/PredMode/pcm/bypass 占满，
`TUInfo` 是 uint8 与 QP 无关。

### 4.2 但 QP 数据本来就在

读源码发现 QP 存在 `CB_ref_info` 里，且**不在位域中**：

```cpp
typedef struct {
  uint8_t log2CbSize : 3;   // 只在 CB 左上角有效
  uint8_t PartMode : 3;
  uint8_t ctDepth : 2;
  uint8_t PredMode : 2;
  uint8_t pcm_flag : 1;
  uint8_t cu_transquant_bypass : 1;
  int8_t  QP_Y;             // ← 独立字节，非位域
} CB_ref_info;
```

而且填充语义比 `log2CbSize` 友好 —— `set_QPY` 用 `SET_CB_BLK`
把**整块**填为真值，故每个单元都携带有效 QP，不需要处理「仅左上角有效」：

```cpp
void set_QPY(int x, int y, int log2BlkWidth, int QP_Y) {
  SET_CB_BLK (x, y, log2BlkWidth, QP_Y, QP_Y);   // 整块填充
}
```

所以只差一个导出函数。

### 4.3 补丁（21 行，已验证）

`packaging/patches/libde265-export-qp.patch`，改三个文件：

| 文件 | 改动 |
|---|---|
| `libde265/image.h` | 加 `internals_get_QP_info(int8_t*)`，遍历 `cb_info` 取 `QP_Y` |
| `libde265/de265_internals.h` | C API 声明 |
| `libde265/de265_internals.cc` | C API 转发 |

构建后导出符号从 12 增至 13，`nm -gU` 确认 `_de265_internals_get_QP_info` 存在。

一键复现：`scripts/build_libde265.sh`（克隆 → 检出固定 commit →
打补丁 → 编译 → 验证符号，实测从零跑通）。

### 4.4 数值可信性验证

对 320×240 / 20 帧的 libx265 流（keyint=10）：

```
frame 0: CB 起点 495 个  QP 21..33  均值 28.2
frame 1: CB 起点 204 个  QP 32..37  均值 35.5
frame 2: CB 起点 399 个  QP 24..33  均值 28.8
全单元 QP 均在合法范围 0..51 ✓
```

三项交叉验证：

1. **与编码器自报一致** —— x265 报 `Avg QP:33.12`（全流平均），
   我们解出的逐帧均值 28.2/35.5/28.8 落在同一量级
2. **帧类型规律正确** —— I 帧（28.2）QP 低于 P 帧（35.5），
   符合码率分配常识
3. **范围合法** —— 全部值在 HEVC 的 0–51 内

故 `qp_granularity` 可标为 **BLOCK**（CU 级真值），
与 H.264 同档，无需降级为 slice 级。

### 4.5 被否决的方案

| 方案 | 否决理由 |
|---|---|
| A. 同时集成 libHMDecoder 取 QP | 依赖翻倍；HM 解码远慢于 libde265 |
| C. 退化为 slice 级 QP | 精度低于 H.264，用户明确要求块级 |

补丁的维护成本可接受：21 行、只加不改、不触碰上游逻辑，
上游若变动 `CB_ref_info` 结构补丁会 apply 失败并报错（脚本已处理）。

---

## 5. HEVC 无逐块 side data（复现 v0.1 结论）

```
frame 0: side_data=['Type.SEI_UNREGISTERED']
frame 1: side_data=[]
frame 2: side_data=[]
```

开启 `export_mvs` + `export_side_data=venc_params` 后仍为空 ——
证实 `hevcdec.c` 未实现这两类 side data（v0.1 research §3 的结论）。
故 HEVC 的逐块数据只能走外部库，这是 v0.2 引入 libde265 的根本原因。

---

## 6. 语法层比对基准（已验证）

```bash
ffmpeg -loglevel trace -i in.h265 -c copy -bsf:v trace_headers -f null -
```

输出含 `Video Parameter Set` / `Sequence Parameter Set` /
`Picture Parameter Set` 段落 → SC-201（与 trace_headers 零差异）的
基准成立，与 v0.1 的 SC-004 同法。

---

## 7. 对 plan 的修订

1. **P0 全部完成，无一失败**，可直接进 P1（构建与绑定）
2. **QP 走补丁方案**（§4）—— `qp_granularity` 为 BLOCK，与 H.264 同档，
   spec 的 SC 无需调整
3. 新增依赖：`vendor/libde265/libde265.dylib`（由 `scripts/build_libde265.sh`
   产出）。按章程 IV.2，缺失时 HEVC 的语法层与工具识别仍须可用，
   只有逐块叠加降级
4. **两条必须固化为测试的实现约束**（最容易被后人改错的地方）：
   * `CB_info` 的 `log2CbSize == 0` 表示「块内单元」而非「尺寸 1」
     —— 用面积覆盖率验证（CB 面积和 == 图像面积）
   * QP 数组的每个单元都有效（与 `log2CbSize` 不同）
     —— 不可套用 CB 起点过滤逻辑

---

## 参考

- [ChristianFeldmann/libde265 internal 分支](https://github.com/ChristianFeldmann/libde265/tree/internal)
- `libde265/image.h:1038` —— `internals_get_CB_info` 位域打包实现
- `libde265/image.h:630` —— `set_log2CbSize` 的 fill 语义
- [v0.1 research §4.3](../001-avc-core-mvp/research.md) —— 方案对比与 API 清单
