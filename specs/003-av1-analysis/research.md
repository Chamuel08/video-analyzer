# Research: v0.3 AV1 分析

**Date**: 2026-08-06
**Feature**: `003-av1-analysis`
**状态**: Phase 0 完成 —— plan 列的待验证项全部实测通过

本文只记录**实测结论**（macOS darwin/arm64）。

---

## 结论摘要

| plan 的待验证项 | 结论 |
|---|---|
| `CONFIG_INSPECTION` 的 CMake 开关名与可构建性 | ✅ `-DCONFIG_INSPECTION=1`，构建一次成功 |
| inspect 能否随机访问指定帧 | ⚠️ 只有 `--limit=n`（从头解到第 n 帧），**无随机访问** |
| UHD 单帧 JSON 体积与解析成本 | ⚠️ 全量 `-A` 达 31MB / 473ms（超标），但**按需选层后 51–157ms 达标**（见 §4） |

三项顺带确认：
* libsvtav1 可用（造 fixture 无障碍）
* `ffmpeg -bsf trace_headers` 输出 OBU header 与 Sequence Header → SC-301 基准成立
* PyAV 能解 AV1 像素（经 libdav1d，20 帧）

---

## 1. libaom 构建（已验证）

```bash
git clone --depth 1 https://aomedia.googlesource.com/aom
cd aom && mkdir build_insp && cd build_insp
cmake .. -DCMAKE_BUILD_TYPE=Release -DCONFIG_INSPECTION=1 \
         -DENABLE_TESTS=0 -DENABLE_EXAMPLES=1 \
         -DENABLE_DOCS=0 -DENABLE_TOOLS=0 -DCONFIG_AV1_ENCODER=0
make inspect -j8
```

产物在 **`examples/inspect`** 而非构建根目录（踩过的坑：
`make` 报 "Built target inspect" 但根目录没有该文件）。

关闭编码器（`CONFIG_AV1_ENCODER=0`）能显著缩短构建时间 ——
我们只需解码侧。

版本：AOMedia AV1 Decoder v3.14.1。

---

## 2. 输入格式：**必须是 IVF，裸 OBU 不行**

```
$ inspect --limit=2 av1.obu   → "Failed to decode frame.: Unspecified internal error"
$ inspect --limit=2 av1.ivf   → 正常输出 JSON
```

这对 v0.3 的架构有直接影响：我们的 `ElementaryStream` 契约产出的是
**裸 OBU 流**（对应 H.26x 的 Annex-B），而 inspect 要 IVF。

故 `adapters/libaom/` 需要一步 **OBU → IVF 封装**。
IVF 头很简单（32 字节文件头 + 每帧 12 字节头），可自己写，
不必再调 ffmpeg（也避免了「分析工具依赖外部工具产出中间格式」的绕路）。

---

## 3. 逐块数据结构（已验证）

对 320×240 单帧 `-A` 全量输出：**323 KB**，16 个逐块数组。

网格：**60×80**，`config.MI_SIZE = 4` —— 即 4×4 的 mode info 单元
（240/4 = 60 行，320/4 = 80 列）。注意行列顺序是 `[row][col]`。

数组类型分三种：

| 形态 | 数组 | 说明 |
|---|---|---|
| 标量 60×80 | `blockSize` `transformSize` `transformType` `mode` `uv_mode` `motion_mode` `compound_type` `skip` `intrabc` `palette` `uv_palette` `cdef_level` `cdef_strength` `delta_q` `seg_id` `cfl_alpha_idx` `cfl_alpha_sign` `dualFilterType` | 每单元一个整数 |
| 每项 2 值 | `filter` `referenceFrame` | 双向滤波 / 双参考帧 |
| 每项 4 值 | `motionVectors` | mv[0].row/col、mv[1].row/col |

### 3.1 自描述映射表 —— 关键优势

13 个 `<name>Map` 字段把符号名映射到整数：

```
blockSizeMap  transformSizeMap  transformTypeMap  dualFilterTypeMap
modeMap  uv_modeMap  motion_modeMap  compound_typeMap
skipMap  intrabcMap  paletteMap  uv_paletteMap  referenceFrameMap
```

**这意味着不用硬编码 libaom 的内部枚举** —— adapter 直接读映射表，
libaom 升级新增取值时能自动感知（利于章程 IV.3）。

这与 HEVC 形成对比：libde265 的 `CB_info` 位域含义只能靠读源码
（v0.2 research §3 的陷阱）。AV1 这边工具自己告...[truncated 869 chars]
---

## 4. 性能：**必须按需选层**（实测数据）

全量 `-A` 的体积随分辨率平方增长：

| 分辨率 | 网格 | 单帧 `-A` | JSON 解析 |
|---|---|---|---|
| 320×240 | 60×80 | 316 KB | ~10ms |
| 1920×1080 | 270×480 | 8.1 MB | ~100ms |
| 3840×2160 | 540×960 | **31.4 MB** | **403ms** |

UHD 的 473ms（提取 70 + 解析 403）**超出 SC-010 的 200ms 预算**。

### 4.1 但按需选层完全达标

任一叠加层只需 1–3 个数组，而非全部 16 个。UHD 实测：

| 叠加层 | inspect 开关 | 体积 | 提取 | 解析 | 合计 |
|---|---|---|---|---|---|
| 宏块类型着色 | `-bs` | 1.4 MB | 41ms | 13ms | **54ms** ✓ |
| QP 热力图 | `-dq` | 1.5 MB | 39ms | 12ms | **51ms** ✓ |
| 运动矢量 | `-mv -r` | 8.4 MB | 43ms | 114ms | **157ms** ✓ |
| 划分 + 类型 | `-bs -m` | 2.4 MB | 40ms | 24ms | **64ms** ✓ |
| 全量 | `-A` | 31.4 MB | 70ms | 403ms | 473ms ✗ |

**这是 v0.3 的核心实现约束**：`adapters/libaom/` 的 `get_blocks`
必须接受「需要哪些层」参数，而非无条件全量抓取。

这与 v0.1/v0.2 不同 —— H.264 的 side data 与 HEVC 的 C API 都是
一次调用拿全部，成本固定。AV1 是首个「取数成本与需求量相关」的标准。

### 4.2 对 BlockDataProvider 协议的影响

v0.1 定的协议是 `get_blocks(es, frame_number) -> BlockInfoSet`，
没有「要哪些层」的参数。三个选择：

1. **协议不变，adapter 内部按叠加层缓存**
   —— 首次调用抓常用层（bs/mode/dq/mv），够覆盖五种叠加层
2. 协议加可选参数 `layers: set[str] | None`
   —— 破坏 SC-206 的「协议未改」成绩
3. 每次全量 —— UHD 超时，不可接受

**倾向 1**：常用四层（`-bs -m -dq -mv -r`）在 UHD 下实测约 170ms，
仍在预算内，且协议零改动。若后续需要冷门层（palette、cfl 等）
再按需追加抓取并合并缓存。

---

## 5. 对 plan 的修订

1. **P0 完成**，可进 P1（构建集成与 inspect adapter）
2. 新增实现约束：**OBU → IVF 封装**（§2）与**按需选层**（§4）
3. `-A` 只用于诊断与测试，不进交互路径
4. 新增依赖：`vendor/libaom/inspect`（由 `scripts/build_libaom.sh` 产出）。
   按章程 IV.2，缺失时 AV1 的语法层与工具识别仍须可用
