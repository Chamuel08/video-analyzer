# Implementation Plan: v0.2 HEVC/H.265 分析

**Branch**: `002-hevc-analysis` | **Date**: 2026-08-03 | **Spec**: [spec.md](./spec.md)

**Input**: Feature specification from `specs/002-hevc-analysis/spec.md`
**Status**: Planned —— 待 v0.1 交付后细化为任务级

## Summary

接入 HEVC/H.265。本 feature 的价值有两层：交付 HEVC 分析能力，
以及**第一次真实检验 v0.1 的扩展模型**——新增标准是否真能做到
"新增 `syntax/` 子包 + 新增 adapter，不动 `core/` 与 `gui/`"。

增量结构：

```
新增          syntax/hevc/           VPS/SPS/PPS/SliceSegmentHeader/SEI + tools.py
新增          adapters/libde265/     ctypes 绑定 de265_internals API  ← 形态与 v0.1 不同
新增(可选)    adapters/libhm/        ctypes 绑定 libHMDecoder（交叉验证用）
扩展          models/enums.py        CuPredMode / HevcToolId / OverlayKind 新增项
扩展          demux/                 codec 取值加 hevc；hevc_mp4toannexb
不改          core/ gui/ export/     ← 若必须改，说明 v0.1 抽象有缺陷（SC-204/206 度量）
```

逐块数据来源已核实到接口级（[v0.1 research §4.3](../001-avc-core-mvp/research.md)）：
首选 libde265 `internal` 分支的 `de265_internals` 数组式 C API，
libHMDecoder 作正确性比对基准。**两条路都是现成 C API，无需打补丁。**

## Technical Context

**Language/Version**: 同 v0.1（Python 3.11+）

**新增依赖**:

| 依赖 | 用途 | 备注 |
|---|---|---|
| libde265 (`internal` 分支) | HEVC 逐块数据 | **需自行编译**；仓库固定 commit；LGPL |
| libHM (`libHMDecoder`) | 逐块交叉验证基准 | 可选依赖，缺失时 SC-205 跳过而非失败 |
| `cffi` 或 `ctypes`（标准库） | C API 绑定 | 倾向 `ctypes`（零依赖），若类型复杂再换 `cffi` |

**沿用 v0.1**: PySide6、numpy、pyqtgraph、pydantic、FFmpeg CLI（容器解封装 + 像素解码）

**Storage**: 同 v0.1。新增会话临时目录下的 libde265 中间产物（若有）

**Testing**: pytest。测试码流由 `scripts/gen_fixtures.py` 扩展 x265 分支生成

**Performance Goals**: 与 v0.1 同档（SC-002/003/009/010 的阈值沿用）。
libde265 速度接近 FFmpeg 量级，不预期性能退化；若 libHM 参与则仅用于离线校验，不进交互路径

**Constraints**:
- libde265/libHM 缺失时 HEVC 的语法层与统计功能必须完整可用（章程 IV.2）
- 逐块数据仍按需单帧提取（章程 VI.2）

## Constitution Check

*GATE: 需在 research 阶段结束后复查。*

| 条款 | 本 feature 的落点 | 结论 |
|---|---|---|
| **I. 解析真实性** | 新增 `SourceKind.libde265` / `libhm`；双源冲突时按 I.4 同时展示并标注（SC-205）；libde265 无直接 QP 数组时不得从别处推算冒充块级 QP（见下方风险表） | 待复查 |
| **II. 语法/像素分离** | `syntax/hevc/` 不 import `adapters/`；HEVC 坏流的语法层结果须完整 | 待复查 |
| **III. 容器/ES 解耦** | `ElementaryStream.codec` 仅扩展取值，契约不变 | 待复查 |
| **IV. adapter 隔离** | libde265 调用只在 `adapters/libde265/`；registry 增加该工具的可用性与版本探测（用 libde265 版本宏 / `libHMDec_get_version()`） | 待复查 |
| **V. 薄 GUI** | HEVC 能力先在 CLI 可用（`va tools`/`va blocks` 支持 hevc）再接 GUI | 待复查 |
| **VI. 大流可承受** | 索引逻辑复用 v0.1；CTU 尺寸可变（16/32/64）导致网格几何非固定，缓存键需含网格参数 | 待复查 |
| **VII. 测试与契约** | `contracts/` 复用 v0.1 三个 schema，`block-info` 需扩展 CU/PU/TU 层级表达 | 待复查 |
| **VIII. 中文优先** | HEVC 语法元素中文注释表扩充 | 待复查 |

## Phase 0: Research（本 feature 的首要工作）

v0.1 已完成接口级调研，但以下四项**必须在写代码前实测确认**：

| 待验证项 | 方法 | 影响 |
|---|---|---|
| **libde265 `internal` 分支在 macOS arm64 的可构建性** | 固定 commit 后本机编译，跑通 `dec265` | 若不可构建则整条路线作废，退到 libHMDecoder 或 FFmpeg 补丁 |
| **CU 级 QP 从哪取** | 读 `de265_internals_get_CB_info` 的实现，确认返回的 `uint16_t` 位域是否含 QP | 若不含，QP 须改用 libHMDecoder 取，或标注为 slice 级（章程 I，禁止伪装粒度） |
| **`CB_info` / `TUInfo_info` 的位域编码含义** | 读 libde265 实现源码，与 YUView `decoderLibde265.cpp` 的解码逻辑对照 | 决定 `BlockInfo` 字段映射；错误映射会产出看似合理实则错误的数据（最危险的失败模式） |
| **libHM 能否只解码到指定帧** | 实测 `libHMDec_push_nal_unit` + `libHMDec_get_picture` 的增量行为 | 若必须全流解码，libHM 只能用于离线校验（这也是当前的定位，风险可接受） |

Phase 0 产出 `research.md`，含上述四项的实测结论与最终方案选择。

**若第 1 项或第 3 项失败**，本 feature 需回到 spec 阶段重新评估逐块方案，
而非硬着头皮实现——错误的位域映射会违反章程 I。

## Project Structure

### Documentation

```text
specs/002-hevc-analysis/
├── spec.md          # 已完成（范围与 SC 草案）
├── plan.md          # 本文件
├── research.md      # Phase 0 产出：四项实测结论
├── data-model.md    # HEVC 特有实体（CU/PU/TU 树、SAO 参数）
├── quickstart.md    # 构建 libde265 的步骤 + SC 验收手册
├── contracts/
│   └── block-info.v2.schema.json   # 扩展为支持 CU/PU/TU 层级
└── tasks.md         # Phase 2 产出
```

### Source Code（增量）

```text
src/video_analyzer/
├── syntax/hevc/                    # 新增
│   ├── vps.py                      # VPS（HEVC 特有的第三级参数集）
│   ├── sps.py                      # SPS + VUI + PTL + 短期/长期参考图像集
│   ├── pps.py                      # PPS + tile 配置 + PPS 级 SAO/去块参数
│   ├── slice_segment_header.py     # slice segment（含 dependent_slice_segment_flag）
│   ├── sei.py                      # HEVC SEI（复用 v0.1 的未知类型保留策略）
│   ├── ptl.py                      # profile_tier_level（被 VPS/SPS 共用）
│   ├── st_rps.py                   # short_term_ref_pic_set
│   ├── scaling_list.py             # HEVC 缩放列表（与 H.264 不同，独立实现）
│   └── tools.py                    # 参数集 → CodingToolReport（HEVC 工具集）
├── adapters/
│   ├── libde265/                   # 新增：ctypes 绑定
│   │   ├── bindings.py             # 函数签名声明 + 库加载（QLibrary 式路径探测）
│   │   ├── layout.py               # *_Layout 查询 → 网格几何
│   │   └── blockdata.py            # 数组填充 → BlockInfo[]（np.frombuffer）
│   └── libhm/                      # 新增（可选）：交叉验证基准
│       ├── bindings.py
│       └── blockdata.py            # libHMDEC_get_internal_info → BlockInfo[]
└── (core/ gui/ export/ 不新增文件)
```

**Structure Decision**: `syntax/hevc/` 与 `syntax/h264/` 对称；
`bitreader.py`、`nal_scanner.py`、`tree.py` 是 v0.1 已建好的共用部分，
本 feature **不应修改它们**——HEVC 的 NAL 语法（两字节头、`nuh_layer_id`、
`temporal_id`）差异由 `nal_scanner` 的 codec 参数处理，
若需改动其内部逻辑说明 v0.1 的抽象不够（记入 Complexity Tracking）。

`adapters/libde265/` 拆成三个文件而非一个，是因为 ctypes 绑定声明
（易随库版本变化）与语义映射（BlockInfo 构造）的变更频率不同，
分开便于版本适配时局部修改。

## 实施阶段

| 阶段 | 内容 | 完成判据 |
|---|---|---|
| **P0 research** | 上表四项实测 | `research.md` 完成，方案确定 |
| **P1 构建与绑定** | libde265 固定 commit + 构建脚本 + registry 探测 + ctypes 绑定 | `va doctor` 正确报告 libde265 可用性与版本；缺失时 HEVC 语法层仍可用 |
| **P2 语法层** | `syntax/hevc/` 全套 + 语法树 | 与 `ffmpeg -bsf trace_headers` 零差异（SC-201）；HEVC 坏流不崩溃 |
| **P3 工具识别** | `syntax/hevc/tools.py` | 6 组 x265 对照码流正确区分（SC-202） |
| **P4 逐块接入** | `adapters/libde265/` → `BlockInfo[]` | CTU 四叉树叠加与来源一致（SC-203） |
| **P5 交叉验证** | `adapters/libhm/` + 双源比对测试 | 100 个 CU/PU 双源零差异（SC-205） |
| **P6 架构验收** | 统计 v0.1 文件改动行数 | `gui/`+`core/` 改动 ≤ 200 行（SC-204）；`adapters/base` 未改（SC-206） |

**最小可演示切片**：P0→P3 即交付 HEVC 语法与工具分析（无逐块），
与 v0.1 的分层收益一致——语法层不依赖外部库。

## 关键风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| **位域映射错误** —— `CB_info`/`TUInfo_info` 的 `uint16_t`/`uint8_t` 位域含义猜错 | **最危险的失败模式**：产出看似合理实则错误的数据，违反章程 I 且难以察觉 | P0 必须读 libde265 实现源码确认，不靠推测；P5 的 libHM 双源比对是兜底防线（这是 SC-205 存在的主要理由） |
| **libde265 拿不到 CU 级 QP** | QP 热力图退化 | 改用 libHMDecoder 取 QP，或按章程 I 标注为 slice 级（`qp_granularity="slice"`，v0.1 已有该字段） |
| **CTU 尺寸可变（16/32/64）** | 缓存与叠加网格几何非固定，v0.1 的 16x16 假设失效 | 缓存键含网格参数；`BlockInfo.width/height` 在 v0.1 已是字段而非常量（此处验证了该设计） |
| **libde265 是个人 fork 的非默认分支** | 上游可能消失或漂移 | 仓库固定 commit hash；提供 vendored 构建脚本；用自描述 API 检测接口漂移 |
| **dependent slice segment** | slice 边界叠加与 QP 归属语义复杂 | 语法层完整解析 `dependent_slice_segment_flag`；叠加层按 independent slice 聚合 |
| **RExt / SCC 工具** | 工具清单是否覆盖 | v0.2 明确不做 SCC；RExt 仅在 profile 适用时显示（见 spec 待明确项） |

## Complexity Tracking

Phase 0 完成后填写。若 `core/`/`gui/`/`adapters/base.py` 发生修改，
每一处都必须在此记录：违反的不变量、为何必需、被否决的更简替代方案。

