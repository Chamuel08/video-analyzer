# Video Analyzer 版本路线图

**产品定位**: 对标 Elecard StreamEye / ViCueSoft VQ Analyzer 的桌面码流可视化分析工具。
输入 MP4/TS/MKV/裸流，抽取 ES，展示编码工具使用情况与逐帧解码图及逐块叠加分析。

**技术形态**: PySide6 桌面应用 + Python 分析库 + CLI。解析后端为分层架构：
自研语法层解析 + FFmpeg 像素解码 + 参考软件（HM/VTM/libaom）逐块 trace。

---

## 版本划分

| 版本 | Feature 目录 | 范围 | 状态 |
|---|---|---|---|
| v0.1 | [`001-avc-core-mvp`](001-avc-core-mvp/) | 核心框架 + H.264/AVC 全链路（语法树/逐帧解码图/逐块叠加/统计/导出） | ✅ 116/118（[两项缺口](001-avc-core-mvp/tasks.md#完成状态2026-08-17-结账)） |
| v0.2 | [`002-hevc-analysis`](002-hevc-analysis/) | HEVC/H.265：CTU 四叉树、SAO、参数集三级；libde265 逐块 | **已完成** |
| v0.3 | [`003-av1-analysis`](003-av1-analysis/) | AV1：OBU 语法、superblock、CDEF/LR/Film Grain；libaom inspect 逐块 | **P0–P6 全部完成** |
| v0.4 | [`004-vvc-analysis`](004-vvc-analysis/) | VVC/H.266：QTMT 划分、ALF/LMCS/MIP/Affine；VTM VTMBMS 逐块 | ✅ P0–P8 完成 |
| v0.5 | [`005-large-stream-memory`](005-large-stream-memory/) | 大流内存治理：逐块缓存有界化、上限按分辨率自适应、判据改为持有量 | ✅ 已完成 |
| v0.6 | [`006-block-array-storage`](006-block-array-storage/) | 逐块数据改 numpy 结构化数组（404→18MB）；修 PyAV 引用环与 _scan 的 O(n²) | ✅ 已完成 |

### v0.5 范围：大流内存治理

四标准覆盖已完成，v0.5 不加标准，**补一处四个 adapter 共有的缺陷**。

**问题**：`AnalysisSession` 的逐块 LRU 上限是 96 帧
（`config.cache.max_block_sets`），但**四个 adapter 各自还持有无界的
`dict[int, BlockInfoSet]`** —— session 淘汰后 provider 仍握着全部帧，
LRU 形同虚设。VTM 的 provider 更有三个这样的字典
（亮度 / 色度 / 几何）。

**实测**（1080p，逐块浏览；修复前）：

| 帧数 | RSS |
|---|---|
| 50 | 1409 MB |
| 150 | 2570 MB |
| 300 | 2570 MB（96 项塞满后不再涨，但已超标） |

修复后同场景降到 891 MB。UHD 浏览 200 帧从 8683 MB 降到 3220 MB。

⚠️ 排查中观察到 RSS 与 Python 持有量严重脱节（浏览 240 帧
RSS 3155MB、持有量仅 214MB），当时归因为「macOS libmalloc 不归还
小块」并据此把判据改为持有量。

**该归因在 v0.6 被证伪** —— 真因是 PyAV 15.1.0 的
frame ↔ side_data 引用环，已修（RSS 降到 393MB）。
判据改为持有量这个**决定仍保留**（更精确、且能挡上游 bug），
但 RSS 已恢复为并行判据。详见 v0.6 的 SC-605。

详见 [v0.5 spec](005-large-stream-memory/spec.md)。已完成：

1. ✅ `_block_cache` 补字节上限 + `block_set_sizeof`（真正的缺陷）
2. ✅ 四个 adapter 的无界 dict 换成有界 LRU
3. ✅ 判据改为持有量，新增 SC-501 逐块内存测试
4. ✅ 上限按分辨率自适应（`scale_for_resolution`）——
   固定上限对 UHD 不成立，且带 `MIN_CACHED_FRAMES` 兜底防缓存失能

### v0.6 范围：数组式存储与 PyAV 引用环

1. ✅ `BlockInfoSet` 内部改 numpy 结构化数组，`BlockInfo` 变按需视图：
   1080p 20 帧持有量 **404MB → 18MB**（每块 2595B → 116B）。
   消费方零改动（`BlockSequence` 实现 `Sequence` 协议）
2. ✅ **查明 PyAV 15.1.0 的 frame ↔ side_data 引用环**：
   访问 `frame.side_data` 会把该帧整幅像素缓冲留到下次 GC
   （240 帧 ≈ 712MB 原始像素，与实测 744MB 吻合）。
   修法是每 8 帧一次 `gc.collect()` —— RSS 2897 → 393MB，**零耗时代价**
3. ✅ `extra` 按项名分列进数组：**VVC 每块 18260B → 770B**（24 倍）。
   H.264 没有 extra 故第一步就够，VVC 不搬它等于没优化
4. ⏹ GPM / affine / partitions **决定不搬**：前两者只 5.5% 的块有
   且结构复杂，后者四个 adapter 都不产出

5. ✅ **修掉 `_scan` 的 O(n²)**（v0.4 就有的性质）：解码器改为跨调用常驻，
   顺序浏览从 O(N²) 变 O(N)。实测每 60 帧由 11/25/40s 变成恒定 5.7s，
   全套测试 245s → 193s
6. ✅ **SC-601 达标**：一度 25MB 超阈值，查明差额不在数组而在
   provider 的原始 side data 缓存 —— 它与上层数组存了同一份数据两遍。
   压到 8 项后 **18.1MB / 每块 116B**（22 倍），且零时间代价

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

## v0.1 结账（2026-08-17）

v0.1 的 118 个任务此前一个 checkbox 未勾、状态挂在 Draft，
而 v0.2–v0.6 都已交付 —— 记账滞后而非功能缺失。
逐项核对代码与测试后：**116 / 118 完成**。

### 两项确实未完成

| 任务 | 内容 | 处置 |
|---|---|---|
| T029 | `demux/base.py` 的 `Demuxer` 协议 | **不追补** |
| T117 | 手工验证 CSV 能在 YUView 加载 | **部分完成**（见下） |

T029 不追补的理由：四种容器已覆盖完，此刻抽协议是为零个新增调用方
服务。`adapters/` 有协议而 `demux/` 没有确实不对称，但 v0.3 加 IVF、
v0.4 加 VVC 时直接改函数都没出问题 —— 若将来要加第五种容器形态，
届时再抽。

T117 的影响：**SC-008 仍未完整达成**，但风险面已大幅收窄。

2026-08-17 做了能自动化的部分：把 YUView v2.14 的
`StatisticsFileCSV.cpp` 的硬规则提成
`tests/contract/test_yuview_csv_parser_rules.py`（5 项全过）——
**依据从「我们自己写的文档」换成了「真实解析器源码」**。
最危险的一条是「列数决定语义」（7=标量、8=向量、10=线段），
9 列会让解析器越界；已注入该缺陷验证测试真的会失败。

**仍未完成的是人眼确认那步** —— YUView 是 GUI 应用，
「叠加显示正确且与本工具一致」无法自动化。
且它不在 Homebrew、官方 macOS 包只有 x86_64（v2.14，2023-09），
本机 arm64 需经 Rosetta。

故剩余风险从「格式可能整个不兼容」缩到「语义可能不符」——
具体是 POC 用显示序还是解码序、`scaleFactor` 与我们的 1/4 像素约定
是否一致这两处。在人眼比对前不声称 SC-008 达成。

### 六项曾疑似缺失，实为文件名不一致

tasks.md 点名的六个测试文件名与实际不符（如 T038 写
`test_multi_track.py`，实际在 `test_demux.py`）。逐一确认覆盖后勾选，
对应关系记在 [tasks.md](001-avc-core-mvp/tasks.md#完成状态2026-08-17-结账)。

## v0.2 架构验收实测结果

v0.2 是对 v0.1 抽象的第一次真实检验。实测数据：

| 指标 | 上限 | 实测 |
|---|---|---|
| `gui/` 改动 | — | **0 行** |
| `core/` 改动 | 200 行（SC-204） | **68 行** |
| `adapters/base` 改动 | 0 行（SC-206） | **0 行** |
| HEVC 新增代码 | — | 约 3000 行（全在 `syntax/hevc/` 与 `adapters/libde265/`） |

`gui/` 零改动的原因：GUI 完全通过 `session` 与 `models` 工作，
不知道自己在显示哪个标准。这条已固化为测试
（`test_gui_contains_no_codec_specific_logic`）。

`core/` 那 68 行主要是把硬编码的 `syntax.h264.*` 改为走
`syntax/registry` 分派。新增标准现在只需在 registry 加一条注册。

抽出的跨标准共用层：
* `syntax/registry.py` —— codec 分派（parse/tools/poc）
* `syntax/tools_common.py` —— 工具识别的 varies 判定与 evidence 构造
  （FR-016 只有一处实现，H.264 与 HEVC 共用）
* `nal_scanner` 加 `codec` 参数支持两字节 NAL 头，既有逻辑未改

## v0.3 交付结果（2026-08-07）

plan 的六个阶段全部完成，共 61 项 AV1 测试：

| 阶段 | 内容 | 状态 |
|---|---|---|
| P0 research | 五项实测 | ✅ 见 [research.md](003-av1-analysis/research.md) |
| P1 构建与容器 | libaom 构建 + registry + demux | ✅ `demux/ivf.py` 实现读方向（写方向在 `adapters/libaom/ivf.py`），五种容器帧数一致 |
| P2 语法层 | `syntax/av1/` 全套 | ✅ 约 2262 行，33 项测试 |
| P3 工具识别 | `syntax/av1/tools.py` | ✅ 24 项工具，6 组对照验证 |
| P4 逐块接入 | `adapters/libaom/` | ✅ 12 项测试，与 inspect 原始输出对账 |
| P5 显示顺序 | `show_existing_frame` | ✅ 44 个时间单元（30 解码 + 14 重显），显示顺序恒等映射 |
| P6 架构验收 | 改动行数统计 | ✅ 见下 |

### AV1 的 show_existing_frame（P5 的实质）

这条 fixture 流有 **44 个时间单元**：30 个 Frame OBU（解码帧，与
ffprobe 的 `nb_read_frames` 一致）+ 14 个 `show_existing_frame=1` 的
Frame Header（重显已解码的参考帧，各自引用槽位 0–7）。

AV1 没有 POC —— 参考帧重排序由 `show_existing_frame` 显式表达，
故**显示顺序就是时间单元顺序**。这不是退化实现，对 AV1 是正确答案。
实现方式：registry 的 AV1 `compute_poc` 发递增序号，
`assign_display_order` 排序后得恒等映射，`core/` 无需知道这个差异。

### 已验证的部分（实测，非估计）

| 项 | 结果 |
|---|---|
| OBU 切分 | 与 `ffmpeg -bsf trace_headers` 逐项一致（type2/payload0、type1/11、type6/3742） |
| 序列头 | 320x240、profile 0、10bit 位深均正确 |
| 跨容器一致 | obu / ivf / mp4 / webm / mkv 五种输入均解出 44 个时间单元 |
| 显示顺序 | 恒等映射，无 None；关键帧正确标为 IRAP（第 0、22 帧） |
| 逐块 QP | 与 inspect 原始 JSON 对账：`baseQIndex 66 + delta_q 50 = 116` |
| 逐块网格 | 80x60，由 inspect 的 `config.MI_SIZE=4` 决定（未硬编码） |
| 运动矢量 | 关键帧 0 个、帧间帧 70/59/101 个，值域合理 |
| 工具区分 | 六组：CDEF / loop_restoration / film_grain / superres / 位深 / 分辨率切换(varies) |
| IVF 往返 | `obu → ivf → obu` 真实码流字节一致（读写方向分属 demux 与 adapters） |
| 缺 inspect | 降级为 `UNAVAILABLE_TOOL_MISSING`，语法层照常可用（章程 IV.2） |

### 对照流的一个实测教训

SVT-AV1 **会忽略许多 `enable-*` 参数**。实测 `enable-intra-edge-filter`、
`enable-warped-motion`、`enable-order-hint`、`enable-ref-frame-mvs`、
`enable-interintra-comp` 在 preset 8/4/2 下均不改变序列头标志位 ——
用它们造的「对照流」两侧序列头完全相同，测不出工具识别的真伪。

故六组对照只用实测有效的维度。`superres` 也要注意：
`superres-mode=1` 无效，需 `mode=2` + 固定分母才写进序列头。

### 架构改动量（P6）

| 指标 | 上限 | 实测 |
|---|---|---|
| `gui/` 因 AV1 的改动 | — | **0 行** |
| `core/` 改动 | 200 行 | **31 行**（`session.py` 的 provider 选择 21 行 + `index_builder` 的 IRAP 判定改走 registry） |
| `adapters/base` 改动 | 0 行 | **0 行** |
| AV1 新增代码 | — | 约 2262 行（`syntax/av1/`、`adapters/libaom/`、`demux/ivf.py`） |

`index_builder` 那处改动是**净化**而非增加：原先硬编码
「H.264 看 nal_type==5、HEVC 看 16–23」的两处 codec 分支，
已收进 `syntax/registry` 的 `is_irap`，core 不再认识具体标准。
这正是 v0.3 检验出的抽象缺口 —— AV1 的 `nal_type` 返回 OBU_FRAME(6)，
那套判定直接失效（实测 `is_idr` 全为 False，跳转逻辑无可用入口点）。

`gui/` 零改动的结论仍然成立 —— 该目录本次确有 62 行改动，但全部是
`TaskRunner` 忙闲判定的竞态修复（见下），与 AV1 无关。

### 修复的既有缺陷

接入过程中发现并修掉的、与 AV1 无关的问题：

1. **`TaskRunner.busy` 竞态导致 GUI 测试无限挂起** ——
   `busy` 原读 `QThreadPool.activeThreadCount()`，不计已排队未启动的任务。
   而 `_on_frame_decoded` 会链式提交预取 worker，两者之间存在
   `busy` 恒不为假的缝，24 处 `waitUntil(not busy)` 会永久等待。
   改为自行记账，销账时机置于主线程处理完信号之后。
   顺带修 `cancel_current()` 只能取消最后一个 worker（池有 2 线程）。
2. **无 pytest-timeout** —— 挂起时整轮吊住且无任何测试被判失败。
   已加 300s 进程级超时兜底。
3. **性能测试的度量方式** —— 内存测试量绝对 RSS，受同进程其他测试残留
   干扰（单独跑 622MB vs 全套 2.67GB），改为量增量；跳转延迟测试的挂钟
   在满载下涨一个量级（0.47s → 7.4s），标记为 `serial` 默认 skip，
   阈值不放宽。

### AV1 暴露的真缺陷（已修）

1. **mp4/WebM 只解出 1 帧**（应 44）。帧原先只在遇到 temporal delimiter
   时结算，而 TD 在 AV1 里是**可选的** —— mp4/WebM 封装通常剥离它
   （容器的样本边界已划分时间单元）。无 TD 时 30 个 Frame OBU 反复
   覆盖同一个 `pending_frame`，最终只剩 1 帧。
   现以 Frame/Frame Header OBU 本身为边界，五种容器结果一致。
2. **`show_existing_frame` 被误报为关键帧**。原实现硬编码
   `frame_type_raw=KEY_FRAME`，使重显帧被判为 IRAP —— 跳转逻辑会把
   一个不含新数据的时间单元当作可独立解码的入口点。
   现如实标记 `show_existing_frame` 与 `frame_to_show_map_idx`，
   帧类型报 UNKNOWN（真实类型取决于被引用那一帧，本单元内不可得）。
3. **`core/index_builder` 的 IRAP 判定对 AV1 失效** —— 见上节。
4. **`ElementaryStream.format` 对 AV1 报 `annexb`**。AV1 的 ES 是 OBU 流，
   契约（`stream-analysis.v1.schema.json`）v0.1 已预留 `obu` 取值，
   但 `extract_es` 硬编码了 `annexb`。
5. `parse_stream` 收到 IVF 容器会静默返回「0 帧 0 序列头 **0 问题**」，
   并把 32 字节 IVF 文件头当 OBU 头解析。静默的空结果会被读成「空流」。
   现明确拒收并指向 `demux.ivf`（容器处理是 demux 的职责，章程 III）。
6. 工具项 `sequence_header_count`（「序列头数量」）的展示值是 `320x240` ——
   名字说数量、内容是尺寸。已改名 `sequence_frame_size`。

## 各版本的架构检验点

v0.2–v0.4 除交付各自标准的分析能力外，各自检验 v0.1 的一处抽象。
这些检验点写在各 feature 的 plan 风险表里，是有意设计的：

| 版本 | 检验什么 | 验收指标 |
|---|---|---|
| v0.2 HEVC | **adapter 协议能否容纳非子进程形态**（HEVC 走 `ctypes` 绑定 C API 拿数组） | SC-206：`adapters/base` 无需修改 |
| v0.3 AV1 | **`NalUnit` 抽象能否容纳 OBU**（无起始码、有显式 size、帧类型体系不同） | Complexity Tracking 必须记录泛化决策 → ✅ [已记录](003-av1-analysis/plan.md#complexity-tracking)：选择复用 `NalUnit` 而非泛化，代价已列明 |
| v0.4 VVC | **图元抽象与参数集版本管理**（GPM 多边形、Affine 控制点、APS 三元组关联） | SC-403/404 → ✅ 全部通过；v0.1 预留的 `LineSegment`/`FilledPolygon`/`ControlPoints` 三个图元刚好够用，渲染层零改动 |

三个版本共同度量 `gui/` + `core/` 的改动行数（v0.2 的 SC-204 定为 ≤ 200 行）。
改动量超标意味着 v0.1 抽象有缺陷，应回溯修正而非继续堆砌分支。

实测结果：

| 版本 | `core/`+`gui/` 新增行 | `gui/` codec 字面量 |
|---|---|---|
| v0.2 HEVC | 0 | 0 |
| v0.3 AV1 | 0 | 0 |
| **v0.4 VVC** | **219（超 19 行）** | 0 |

⚠️ **v0.4 略超这条指标**，如实记录而非调整口径 ——
归因与决定见 [plan 的 Complexity Tracking](004-vvc-analysis/plan.md#complexity-tracking)。三点要点：

1. **记账先修正**：初次统计 325 行，其中 `tools_panel` 的 106 行是
   「分类折叠 + 搜索」这一**通用能力**（对 H.264 的 20 项同样生效，
   是补 v0.1 的欠账），算进「VVC 导致的改动」属记账错误。剔除后 219 行。
2. **219 行里没有一行是 `if codec == "vvc"`** —— `gui/` 的 codec
   字面量四版恒为 0，新能力用 `hasattr` 分发。超预算的原因是
   VVC 引入了前三个标准没有的**图元类型与树结构**（GPM/Affine/双树），
   而 v0.1 预留的三个图元刚好够用、渲染层零改动 ——
   **抽象通过了 ROADMAP 给 v0.4 定的那项检验**。
3. **不做插件式重构，理由是扩展轴已封闭**：本表下方「明确不做」
   列明四标准覆盖是终点，没有第五个标准。插件式注册的唯一收益
   （`overlay_builder` 不随标准增长）已无对象。

真正该守的是 codec 字面量不增长，已由
`test_core_dispatches_new_capabilities_by_hasattr_not_codec` 用 AST 锁住。
行数只是该指标的代理 —— 200 行阈值基于「新标准只增 adapter 与 syntax」
的假设，对 HEVC/AV1 成立、对引入新图元类型的 VVC 不成立。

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
