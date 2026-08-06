# Video Analyzer 版本路线图

**产品定位**: 对标 Elecard StreamEye / ViCueSoft VQ Analyzer 的桌面码流可视化分析工具。
输入 MP4/TS/MKV/裸流，抽取 ES，展示编码工具使用情况与逐帧解码图及逐块叠加分析。

**技术形态**: PySide6 桌面应用 + Python 分析库 + CLI。解析后端为分层架构：
自研语法层解析 + FFmpeg 像素解码 + 参考软件（HM/VTM/libaom）逐块 trace。

---

## 版本划分

| 版本 | Feature 目录 | 范围 | 状态 |
|---|---|---|---|
| v0.1 | [`001-avc-core-mvp`](001-avc-core-mvp/) | 核心框架 + H.264/AVC 全链路（语法树/逐帧解码图/逐块叠加/统计/导出） | Draft |
| v0.2 | [`002-hevc-analysis`](002-hevc-analysis/) | HEVC/H.265：CTU 四叉树、SAO、参数集三级；libde265 逐块 | Planned |
| v0.3 | [`003-av1-analysis`](003-av1-analysis/) | AV1：OBU 语法、superblock、CDEF/LR/Film Grain；libaom inspect 逐块 | Planned |
| v0.4 | [`004-vvc-analysis`](004-vvc-analysis/) | VVC/H.266：QTMT 划分、ALF/LMCS/MIP/Affine；VTM VTMBMS 逐块 | Planned |

## 逐块数据来源（决定各版本工程量）

**H.264 由 FFmpeg 完全支持，其余标准从开源软件获取。**
下表为源码级核对结论，依据见
[v0.1 research.md §3–4](001-avc-core-mvp/research.md)：

| 标准 | 语法层 | 像素解码 | 逐块数据来源 | 集成方式 | 状态 |
|---|---|---|---|---|---|
| H.264 | 自研解析器 | FFmpeg | FFmpeg side data（`export_mvs` + `venc_params`） | 子进程 | ✅ 本机实测可用 |
| HEVC | 自研解析器 | FFmpeg | libde265 `internal` 分支 `de265_internals` API<br>（libHMDecoder 作交叉验证） | **C API 绑定** | ✅ API 已核实 |
| AV1 | 自研解析器 | FFmpeg (libdav1d) | libaom `examples/inspect.c` → JSON | 子进程 | ✅ 源码已确认 |
| VVC | 自研解析器 | FFmpeg | VTM `D_BLOCK_STATISTICS_*` → VTMBMS 文本 | 子进程 | ✅ 源码已确认 |

四标准的**语法层**都可用 `ffmpeg -bsf trace_headers` 做比对基准
（FFmpeg CBS 含 h264/h265/h266/av1 语法模板，已在本机确认）。
差异全在逐块层：H.264 有现成 side data，其余三个都要引入外部工具，
但**四条路都已核实到接口级，无需自己打补丁**。

两条对架构的关键约束：

1. **adapter 不能假定"子进程 + 解析输出"这一种形态**——HEVC 走 `ctypes` 绑定
   C API 直接拿数组，与其余三个完全不同。`adapters/` 基类协议只能约定
   "输入帧号 → 输出 `BlockInfo[]`"，不得泄漏进程调用假设
2. **除 H.264 外三个工具都提供运行期自描述类型元信息**
   （libHM 的 `libHMDEC_get_internal_type_*`、libaom 的 `<name>Map`、
   VTM 的 `# Block Statistic Type:` 声明），统计项名称/范围/矢量缩放因子
   可查询而非硬编码，利于章程 IV.3 的版本适应

---

## 各版本的架构检验点

v0.2–v0.4 除交付各自标准的分析能力外，各自检验 v0.1 的一处抽象。
这些检验点写在各 feature 的 plan 风险表里，是有意设计的：

| 版本 | 检验什么 | 验收指标 |
|---|---|---|
| v0.2 HEVC | **adapter 协议能否容纳非子进程形态**（HEVC 走 `ctypes` 绑定 C API 拿数组） | SC-206：`adapters/base` 无需修改 |
| v0.3 AV1 | **`NalUnit` 抽象能否容纳 OBU**（无起始码、有显式 size、帧类型体系不同） | Complexity Tracking 必须记录泛化决策 |
| v0.4 VVC | **图元抽象与参数集版本管理**（GPM 多边形、Affine 控制点、APS 三元组关联） | SC-403/404 |

三个版本共同度量 `gui/` + `core/` 的改动行数（v0.2 的 SC-204 定为 ≤ 200 行）。
改动量超标意味着 v0.1 抽象有缺陷，应回溯修正而非继续堆砌分支。

## 跨版本不变量

以下能力在 v0.1 建立，后续版本只做扩展而非重写：

1. **`ElementaryStream` 契约** — 容器解封装的统一产物（章程 III）
2. **三层数据模型** — 语法层 / 像素层 / 逐块层各自独立（章程 II）
3. **Adapter 接口** — 新标准 = 新 adapter，不改 UI 与核心（章程 IV）
4. **叠加层渲染框架** — 逐块数据统一为 `BlockOverlay` 后渲染，与标准无关
5. **导出格式** — JSON（语法/统计）+ YUView 兼容 CSV（逐块统计）

---

## 明确不做 (Out of Scope, 全版本)

- 编码器：本工具只做分析，不做编码/转码
- 客观质量指标（PSNR/SSIM/VMAF）计算 — 属独立工具范畴，v1.0 后评估
- 传输流合规性校验（PCR/PTS 抖动、TR 101 290）— 独立 feature，未排期
- 网络流实时抓取分析 — 仅支持本地文件
- MPEG-2 / VP9 / AVS3 / APV 等其它标准
