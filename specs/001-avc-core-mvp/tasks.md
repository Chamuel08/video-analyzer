# Tasks: v0.1 核心框架 + H.264/AVC 分析

**Input**: Design documents from `specs/001-avc-core-mvp/`
**Prerequisites**: spec.md, plan.md, research.md, data-model.md, contracts/, quickstart.md

**Organization**: 任务按 plan.md 的 10 个阶段分组，用户故事顺序 US1→US7。
`[P]` 标记可并行执行（无文件级依赖）。`[USn]` 标记所属用户故事。

**Format**: `[ID] [P?] [Story] 描述`

**最小可演示切片**: P1–P4 完成后即为可用的语法层分析器（CLI + JSON 导出，无 GUI）。

---

## Phase 1: 基建 (Setup)

**目的**: 项目骨架、依赖、外部工具探测、测试素材生成

- [x] T001 创建包目录树 `src/video_analyzer/{models,demux,syntax,adapters,core,export,cli,gui}` 及各级 `__init__.py`，按 plan.md 的 Source Code 结构
- [x] T002 创建 `pyproject.toml`：依赖 PySide6、numpy、pyqtgraph、pydantic>=2；dev 依赖 pytest、pytest-qt、jsonschema、psutil；定义 `va` 命令入口指向 `video_analyzer.cli.main:main`
- [x] T003 [P] 创建根入口 `analyze.py`，调用 `video_analyzer.gui.app:main`，支持可选的文件路径参数
- [x] T004 [P] 创建 `tests/conftest.py`：fixture 路径、schema 路径、`ffmpeg_available` 跳过标记、`large` 标记注册
- [x] T005 [P] 创建 `.gitignore`（`.venv`、`__pycache__`、`tests/fixtures/*`、`*.egg-info`、会话临时目录）
- [x] T006 实现 `adapters/registry.py`：探测 ffmpeg/ffprobe 路径与版本，产出 `CapabilityStatus` 映射（语法层/解封装/像素解码/逐块 MV/逐块 QP），工具缺失时不抛异常（章程 IV.2/IV.3）
- [x] T007 实现 `adapters/ffmpeg/runner.py`：子进程封装，支持超时、取消、stderr 捕获、非零退出码转结构化异常
- [x] T008 实现 `scripts/gen_fixtures.py` 基础流部分：`basic.h264`/`basic.mp4`/`basic.ts`/`basic.mkv`/`multi_stream.ts`（quickstart §2）
- [x] T009 [P] 扩展 `gen_fixtures.py` 工具对照流：6 组共 12 个文件，每组仅一个 x264 开关不同（quickstart §2，供 SC-005）
- [x] T010 [P] 扩展 `gen_fixtures.py` 边界与坏流：10 个文件，坏流构造用固定随机种子保证可复现（quickstart §2，供 SC-006）
- [x] T011 [P] 扩展 `gen_fixtures.py` 大流：`--large` 开关生成 `large_1080p.h264`、`large_uhd.h264`（供 SC-002/009）
- [x] T012 实现 `cli/main.py` 的 `va doctor` 子命令，消费 T006 的 registry（FR-044、SC-011，cli-contract.md）
- [x] T013 [P] 编写 `tests/unit/test_registry.py`：mock PATH 隔离场景，断言工具缺失时 registry 正常返回且标注 unavailable

**Phase 1 完成判据**: `pytest tests/unit/test_registry.py` 通过；`python scripts/gen_fixtures.py --out tests/fixtures/` 产出全部素材；`va doctor` 输出正确。

---

## Phase 2: 基础层 (Foundational)

**目的**: 数据模型、比特流读取、NAL 扫描、契约 schema。**必须在所有用户故事前完成**

**⚠️ 阻塞**: 本阶段未完成前不得开始 Phase 3+

- [x] T014 [P] 实现 `models/enums.py`：`SourceKind`、`AvailabilityState`、`NalType`（含中文名）、`FrameType`、`MbType`、`OverlayKind`、`Severity`、`ToolState`、`ParseState`（data-model.md 枚举节）
- [x] T015 [P] 实现 `models/stream.py`：`MediaSource`、`TrackInfo`、`ElementaryStream`、`StreamTimestamps`（data-model.md 容器与流层）
- [x] T016 [P] 实现 `models/syntax.py`：`NalUnit`、`SyntaxNode`、`ParameterSet`
- [x] T017 [P] 实现 `models/tools.py`：`CodingToolReport`、`ToolEvidence`、`ToolVariation`
- [x] T018 [P] 实现 `models/frame.py`：`FrameIndexEntry`、`DecodedFrame`
- [x] T019 [P] 实现 `models/blocks.py`：`BlockInfo`（含 `extra: dict[str, ExtraStat]`）、`ExtraStat`、`MotionVector`、`BlockOverlay`、`OverlayLegend`，以及 `OverlayPrimitive` 的**六个**变体——v0.1 用到的 `FilledRect`/`BorderPath`/`Arrow`，加上为后续标准占位的 `LineSegment`/`FilledPolygon`/`ControlPoints`（理由见 data-model.md：VTMBMS 八种类型已证明五类图元都会用到，且后续三个工具都能动态发现统计项，现在定义比后期返工便宜）
- [x] T020 [P] 实现 `models/stats.py`：`StreamStatistics`、`GopSummary`
- [x] T021 [P] 实现 `models/issues.py`：`AnalysisIssue`
- [x] T022 实现 `syntax/bitreader.py`：RBSP 提取（去除 emulation prevention 的 `00 00 03`）、`u(n)`/`ue(v)`/`se(v)`/`f(n)` 读取、**每次读取返回值与比特偏移**（FR-009 的基础）、越界时抛结构化异常
- [x] T023 实现 `syntax/nal_scanner.py`：起始码扫描（正确处理 3 字节与 4 字节起始码及起始码竞争）、产出 `NalUnit` 的偏移与长度、AU 边界判定（`first_mb_in_slice == 0` 或 AUD/参数集边界）
- [x] T024 实现 `syntax/errors.py`：解析错误类型与 `AnalysisIssue` 转换，错误码常量（`NAL_TRUNCATED`、`INVALID_UE`、`MISSING_SPS` 等）
- [x] T025 [P] 编写 `tests/unit/test_bitreader.py`：`ue`/`se` 已知值表、emulation prevention 去除、越界行为、比特偏移正确性
- [x] T026 [P] 编写 `tests/unit/test_nal_scanner.py`：起始码竞争样本、3/4 字节起始码混用、截断流、AU 边界判定
- [x] T027 [P] 编写 `tests/contract/test_schemas_valid.py`：三个 JSON Schema 自身符合 draft 2020-12 元模式，且 `$ref` 可解析
- [x] T028 [P] 编写 `tests/integration/test_import_boundaries.py`：AST 扫描断言 `syntax/` 不 import `adapters/`、`gui/` 不被 `core/`|`cli/`|`export/` import、FFmpeg 调用只出现在 `adapters/ffmpeg/`（章程 II/IV/V）；并断言 `adapters/base.py` 的协议签名中不含 `cmd`/`args`/`timeout`/`tmpdir` 之类子进程概念（plan 的前瞻性约束第 1 条）

**Phase 2 完成判据**: 所有 models 可实例化并序列化；bitreader 与 nal_scanner 单测通过；import 边界测试通过。

---

## Phase 3: US1 — 容器解封装与 ES 抽取 (Priority: P1)

**目标**: 四种输入均可抽取 ES 并导出（SC-001）

- [ ] T029 [US1] 实现 `demux/base.py`：`Demuxer` 协议（`probe()` → `MediaSource`，`extract()` → `ElementaryStream`）
- [x] T029b 实现 `adapters/base.py`：`BlockDataProvider` 协议——签名 `get_blocks(es, frame_number) -> BlockInfoSet`，**协议层不得出现子进程相关参数**（命令行、超时、临时目录）。理由见 plan.md「逐块 adapter 接口的前瞻性约束」：v0.2 的 HEVC adapter 是 `ctypes` 绑定 C API 而非子进程，协议若泄漏进程假设则需重构（v0.2 SC-206 度量此项）
- [x] T030 [US1] 实现 `adapters/ffmpeg/probe.py`：`ffprobe -of json` 解析为 `MediaSource` + `TrackInfo[]`，容器类型与编码格式映射（FR-002）
- [x] T031 [US1] 实现 `demux/annexb.py`：裸流直读；AVCC→Annex-B 转换（长度前缀转起始码，extradata 中 SPS/PPS 前置）（FR-003）
- [x] T032 [US1] 实现 `demux/ffmpeg_demux.py`：MP4/TS/MKV 经 `ffmpeg -c copy -bsf h264_mp4toannexb` 抽 ES，提取逐帧 PTS/DTS（FR-005）
- [x] T033 [US1] 实现 `demux/ts_continuity.py`：TS `continuity_counter` 检查，产出 `AnalysisIssue`（FR-006）
- [x] T034 [US1] 实现 `demux/probe.py`：输入格式自动判定（容器探测 + 裸流回退），不支持格式返回可读中文错误（US1 场景 5）
- [x] T035 [US1] 实现 `cli/main.py` 的 `va probe` 与 `va extract` 子命令（cli-contract.md）
- [x] T036 [P] [US1] 编写 `tests/integration/test_demux.py`：四种输入抽 ES，导出物经 ffprobe 校验帧数一致（SC-001）
- [x] T037 [P] [US1] 编写 `tests/unit/test_annexb.py`：AVCC 转换的已知字节样本、起始码插入正确性
- [x] T038 [P] [US1] 编写 `tests/integration/test_multi_track.py`：`multi_stream.ts` 轨道枚举与选择（FR-002）
- [x] T039 [P] [US1] 编写 `tests/integration/test_bare_stream_timestamps.py`：裸流的 `timestamps.availability` 为 unavailable 而非填 0（章程 I.1、FR-005）

**Phase 3 完成判据**: SC-001 通过；`va probe`/`va extract` 符合 cli-contract。

---

## Phase 4: US2 — 语法解析与语法树 (Priority: P1)

**目标**: 与 `trace_headers` 逐元素零差异（SC-004）；坏流不崩溃（SC-006）

- [x] T040 [US2] 实现 `syntax/h264/sps.py`：SPS 全部语法元素，含 `scaling_list`、VUI、HRD（FR-008）
- [x] T041 [US2] 实现 `syntax/h264/scaling_list.py`：缩放矩阵解析（被 SPS 与 PPS 共用）
- [x] T042 [US2] 实现 `syntax/h264/pps.py`：PPS 全部语法元素，含 `pic_scaling_matrix`、slice group 映射
- [x] T043 [US2] 实现 `syntax/h264/slice_header.py`：slice header 全部元素，含参考列表重排、`dec_ref_pic_marking`（MMCO）、加权预测表
- [x] T044 [US2] 实现 `syntax/h264/sei.py`：已知 SEI 类型解析；未知类型保留原始字节而非报错（Edge Case）
- [x] T045 [US2] 实现 `syntax/tree.py`：`SyntaxNode` 树构建；结构节点的 `bit_length` 为子节点跨度；节点名中文注释表关联
- [x] T046 [US2] 实现参数集版本管理：同 `ps_id` 重定义时 `version` 递增，维护激活状态使每帧可关联到实际引用的 `(ps_id, version)`（FR-012、Edge Case）
- [x] T047 [US2] 实现解析错误恢复：单个 NAL 解析失败时记录 `AnalysisIssue`（含 NAL 索引与比特偏移）并继续后续 NAL（FR-011、章程 II.1）
- [x] T048 [US2] 实现十六进制上下文提取：给定 `bit_offset` 返回其所在字节的上下文（FR-013）
- [x] T049 [US2] 编写 `tests/integration/test_trace_headers_parity.py`：解析 `trace_headers` 输出为 (元素名, 值, 比特偏移) 三元组序列，与本工具语法树逐项比对，差异数必须为 0（SC-004，**CI 门禁**）
- [x] T050 [P] [US2] 编写 `tests/unit/test_sps.py` 与 `tests/unit/test_pps.py`：已知答案断言（profile/level/分辨率/`frame_mbs_only_flag` 等硬编码期望值）（章程 VII.3）
- [x] T051 [P] [US2] 编写 `tests/integration/test_corrupt_streams.py`：4 个坏流不崩溃、issue 含定位信息、语法层部分结果仍可用（SC-006、章程 VII.4）
- [x] T052 [P] [US2] 编写 `tests/unit/test_parameter_set_versioning.py`：`edge_multi_sps.h264` 的 id 复用场景，断言帧关联到正确版本（FR-012）

**Phase 4 完成判据**: SC-004 零差异；SC-006 通过。**此时已可交付最小可用产物**（CLI 语法分析器）。

---

## Phase 5: US3 — 编码工具识别 (Priority: P1)

**目标**: 6 组对照码流正确区分（SC-005）

- [x] T053 [US3] 实现 `syntax/h264/tools.py`：从参数集与 slice header 推导 FR-014 列出的 13 类工具，每项产出 `CodingToolReport` + `ToolEvidence`（含元素名、取值、所在结构、比特偏移）
- [x] T054 [US3] 实现工具变化检测：跨参数集/跨帧取值不一致时 `state = varies` 并填充 `variations`（含受影响帧数）（FR-016、US3 场景 4）
- [x] T055 [US3] 实现 `cli/main.py` 的 `va tools` 子命令：人读表格 + `--json`（cli-contract.md）
- [x] T056 [US3] 编写 `tests/integration/test_tool_discrimination.py`：6 组对照流断言目标工具项不同且其余相同（SC-005）
- [x] T057 [P] [US3] 编写 `tests/contract/test_coding_tools_schema.py`：`va tools --json` 输出通过 `coding-tools.v1.schema.json`，含 `state=varies` 时 `variations` 至少 2 项的约束
- [x] T058 [P] [US3] 编写 `tests/unit/test_tool_evidence.py`：每个工具项的 `evidence` 非空且 `element_name` 为真实语法元素名（FR-015、章程 I）

**Phase 5 完成判据**: SC-005 通过；工具清单 JSON 过 schema。

---

## Phase 6: 索引与会话 (Foundational for GUI)

**目标**: 性能达标（SC-002/003/009）

- [x] T059 实现 `core/index_builder.py`：两阶段索引——扫 NAL 边界 + 解析 slice header（不解码像素），产出 `FrameIndexEntry[]`；生成器形式 yield 进度；支持取消令牌（FR-041、章程 VI.1）
- [x] T060 实现 POC 计算与显示顺序推导：三种 `pic_order_cnt_type` 的 POC 计算，据此填充 `display_order`（FR-022）
- [x] T061 实现 `core/cache.py`：泛型 `LruCache`，容量上限来自配置，记录命中率供诊断（FR-043、章程 VI.3）
- [x] T062 实现 `core/frame_locator.py`：目标帧 → 最近 IDR 回溯 → 解码区间计算；按 GOP 粒度批量解码以摊薄进程启动开销（FR-019、plan 风险表）
- [x] T063 实现 `adapters/ffmpeg/decode.py`：解码指定区间为 `DecodedFrame`（numpy 平面），解码失败时填 `error` 字段而非抛异常（FR-018、FR-025）
- [x] T064 实现 `core/session.py`：`AnalysisSession` 状态中枢——持有 `ElementaryStream`、语法树、索引、缓存；提供 `get_frame(n)`/`get_blocks(n)`/`get_syntax(nal)` 的按需接口
- [x] T065 实现配置加载 `core/config.py`：`~/.config/video_analyzer/config.toml`，含缓存上限与外部工具路径覆盖
- [x] T066 实现 `cli/main.py` 的 `va frames` 子命令
- [x] T067 [P] 编写 `tests/unit/test_cache.py`：容量上限、LRU 淘汰顺序
- [x] T068 [P] 编写 `tests/unit/test_poc.py`：三种 `pic_order_cnt_type` 的 POC 与显示顺序，含 B 帧重排样本
- [x] T069 [P] 编写 `tests/integration/test_performance.py`：首帧时间（SC-002）、跳转延迟（SC-003）、内存有界（SC-009，用 psutil 测 RSS），标记为 `large`
- [x] T070 [P] 编写 `tests/integration/test_index_cancel.py`：索引中途取消，断言及时响应且无资源泄漏

**Phase 6 完成判据**: SC-002/003/009 通过；索引可中断。

---

## Phase 7: GUI 骨架 + US4 — 逐帧解码图 (Priority: P1)

**目标**: 桌面应用可用，逐帧浏览流畅（SC-010）

- [x] T071 实现 `gui/i18n/labels.py`：中文文案表 + H.264 语法元素中文注释表 + `MB_TYPE_COLORS` 配色（与 yuview-stats-csv.md 一致，单一配色源）（FR-045、章程 VIII）
- [x] T072 实现 `gui/workers.py`：`QRunnable` 封装 + 信号（进度/完成/错误/取消），供索引、解码、逐块提取复用（FR-042、章程 V.2）
- [x] T073 实现 `gui/app.py`：`QApplication` 启动；启动期调用 registry 检查，工具缺失时以非阻塞提示告知受影响能力（FR-044、SC-011）
- [x] T074 实现 `gui/main_window.py`：`QMainWindow` + `QDockWidget` 五面板布局（缩略图/主视图/语法树/工具面板/统计），菜单栏与状态栏（quickstart §4 布局图）
- [x] T075 实现 `gui/state.py`：可序列化视图状态（当前帧、叠加层组合、缩放位置、面板布局）（章程 V.3）
- [x] T076 [US4] 实现 `gui/views/picture_view.py`：`QGraphicsView` 显示 `DecodedFrame`；缩放至少 8 倍且放大用最近邻插值；平移；像素坐标 → Y/U/V 取值（FR-018、FR-023、FR-024）
- [x] T077 [US4] 实现 `gui/views/thumbnail_bar.py`：缩略图条，按帧类型着色，异步生成 + 降采样，点击跳转（FR-021、US4 场景 2）
- [x] T078 [US4] 实现帧信息状态栏：帧号、POC、类型、IDR、字节大小、slice QP（FR-020）
- [x] T079 [US4] 实现显示/解码顺序切换，当前顺序在 UI 明确标注（FR-022、US4 场景 4）
- [x] T080 [US2] 实现 `gui/views/syntax_tree.py`：`QAbstractItemModel` 懒加载语法树，显示元素名/中文注释/值/比特偏移；选中节点显示十六进制上下文（FR-010、FR-013、章程 VI.1）
- [x] T081 [US3] 实现 `gui/views/tools_panel.py`：工具清单表格，含依据列；`varies` 项可展开查看 `variations`（FR-016）
- [x] T082 [US2] 实现 `gui/views/issues_panel.py`：`AnalysisIssue` 列表，点击跳转到对应帧/NAL
- [x] T083 [US4] 实现解码失败帧的显示：占位图 + 错误标注，语法树与工具面板仍完整（FR-025、US4 场景 5、章程 II.2）
- [x] T084 [P] [US4] 编写 `tests/gui/test_smoke.py`：pytest-qt 启动主窗口、打开 fixture、逐帧前进后退、跳转
- [x] T085 [P] 编写 `tests/gui/test_responsiveness.py`：长任务进行中事件循环响应延迟 ≤ 200ms 且可取消（SC-010）
- [x] T086 [P] 编写 `tests/gui/test_no_ffmpeg_startup.py`：PATH 隔离下 GUI 启动成功且语法层可用（SC-011）

**Phase 7 完成判据**: GUI 可打开文件并逐帧浏览；SC-010/SC-011 通过。

---

## Phase 8: US5 — 逐块叠加分析 (Priority: P2)

**目标**: 逐块数值与来源一致（SC-007）

- [x] T087 [US5] **Spike**：验证 `venc_params` side data 的逐块 QP 字节布局（plan 风险表、checklist 待确认项）。不可用时降级为 slice QP 并置 `qp_granularity = "slice"`，**不得伪装为块级**（章程 I）
- [x] T088 [US5] 实现 `adapters/ffmpeg/blockdata.py`：`-flags2 +export_mvs -export_side_data +venc_params` 提取，解析为 `BlockInfo[]`（MV 保持 1/4 像素整数）；不可用字段置 `None`（FR-026、章程 I.1）。**接口须满足 plan.md「逐块 adapter 接口的前瞻性约束」四条**：单帧粒度签名、返回本仓库模型、图元不设上限、版本断言走 registry 三元组
- [x] T089 [US5] 实现 `core/overlay_builder.py`：`BlockInfo[]` → `BlockOverlay`（通用图元：着色块/边界线/矢量箭头 + 图例）。**与标准解耦**，为后续标准复用（跨版本不变量 4）
- [x] T090 [US5] 实现五个叠加层的图元生成：宏块类型着色、宏块/分区划分边界、MV 箭头（前后向异色，起点为分区中心，长度按实际像素位移）、QP 热力图（含色标）、slice 边界（FR-027、FR-029）
- [x] T091 [US5] 实现 `gui/views/overlay_layer.py`：**整层预渲染为单个 QImage**（numpy 直接写像素）而非逐块 QGraphicsItem，UHD 下可用（plan 风险表）；多层叠加与逐层透明度（FR-028）
- [x] T092 [US5] 实现宏块命中测试：点击坐标反算宏块索引（非 item 命中测试），触发 `block_detail`（FR-030）
- [x] T093 [US5] 实现 `gui/views/block_detail.py`：宏块属性明细面板（类型、分区、各分区 MV 与参考索引、QP、CBP）；`qp_granularity` 为 slice 时明确标注（FR-030、章程 I）
- [x] T094 [US5] 实现逐块数据不可用的 UI 提示：明确中文说明，不绘制任何图元（FR-031、US5 场景 7）
- [x] T095 [US5] 实现 `cli/main.py` 的 `va blocks` 子命令（cli-contract.md）
- [x] T096 [US5] 编写 `tests/integration/test_block_fidelity.py`：100 个抽样宏块的 MV/QP/参考索引与 FFmpeg side data 原始值零差异（SC-007）
- [x] T097 [P] [US5] 编写 `tests/contract/test_block_info_schema.py`：`va blocks --json` 过 `block-info.v1.schema.json`；不可用时 `blocks` 为空数组且退出码 0
- [x] T098 [P] [US5] 编写 `tests/unit/test_overlay_builder.py`：MV 箭头几何（1/4 像素换算）、QP 色标映射、图例完整性
- [x] T099 [P] [US5] 编写 `tests/gui/test_overlay_perf.py`：UHD 帧的叠加层渲染耗时（断言整层预渲染路径生效，非逐块 item）

**Phase 8 完成判据**: SC-007 通过；UHD 叠加渲染不卡顿。

---

## Phase 9: US6 — 统计视图 (Priority: P2)

- [x] T100 [US6] 实现 `core/statistics.py`：由 `FrameIndexEntry[]` 聚合 `StreamStatistics`——帧大小序列、QP 序列、帧类型占比、GOP 长度分布、平均/峰值码率（1 秒滑窗）（FR-034）
- [x] T101 [US6] 实现 `gui/views/stats_view.py` 帧大小柱状图：pyqtgraph，按帧类型着色，横轴帧号（FR-032）
- [x] T102 [US6] 实现 QP 曲线视图（FR-033）
- [x] T103 [US6] 实现 GOP 结构摘要面板（FR-034）
- [x] T104 [US6] 实现视图联动：统计图点击 → 主视图 + 语法树 + 缩略图同步跳转（FR-035）
- [x] T105 [US6] 实现横轴缩放；万帧流采用降采样绘制但导出数据保持完整（FR-036、US6 场景 5）
- [x] T106 [P] [US6] 编写 `tests/unit/test_statistics.py`：GOP 长度分布、峰值码率滑窗、帧类型占比的已知答案断言
- [x] T107 [P] [US6] 编写 `tests/gui/test_stats_linkage.py`：点击柱状图触发主视图跳转

**Phase 9 完成判据**: 统计视图可用且联动正确。

---

## Phase 10: US7 — 导出与 CLI 收尾 (Priority: P3)

- [x] T108 [US7] 实现 `export/json_export.py`：产出符合 `stream-analysis.v1.schema.json` 的报告，含 `capabilities` 节；原子写出（临时文件 + rename）（FR-037）
- [x] T109 [US7] 实现 `export/yuview_csv.py`：7 个统计类型的头部与数据行；**严格保证同 (POC, typeID) 行连续**；`POC` 列用 `display_order`；QP 仅块级可得时才写（yuview-stats-csv.md、FR-038）
- [x] T110 [US7] 实现 `export/png_export.py`：当前帧含叠加层导出为 PNG（FR-039）
- [x] T111 [US7] 实现 `cli/main.py` 的 `va analyze` 子命令：`--frames`/`--no-blocks`/`--with-es`/`--fail-on`；进度走 stderr；`--json` 时 stdout 纯净（cli-contract.md、FR-040）
- [x] T112 [US7] 实现全部退出码语义（cli-contract.md 退出码表）与 SIGINT 处理（中断时已写文件保持有效）
- [x] T113 [US7] 实现 GUI 导出菜单：调用 `export/` 同一实现（章程 V.1，不得在 GUI 侧重复逻辑）
- [x] T114 [US7] 编写 `tests/contract/test_yuview_csv_ordering.py`：读回导出 CSV，断言任意 `(POC, typeID)` 的行号集合为连续区间（yuview-stats-csv.md 契约级要求）
- [x] T115 [P] [US7] 编写 `tests/contract/test_stream_analysis_schema.py`：`va analyze` 产出的 JSON 过 schema（SC-008）
- [x] T116 [P] [US7] 编写 `tests/integration/test_cli_contract.py`：每个子命令的 `--json` 过 schema、每个退出码至少一个触发场景、`--json` 模式 stdout 为合法 JSON（cli-contract.md 测试要求）
- [ ] T117 [P] [US7] 手工验证：导出的 CSV 在 YUView 中加载并显示 MBType/QP/MV 叠加（SC-008 的人工确认部分，记录结论到 quickstart）

**Phase 10 完成判据**: SC-008 通过；CLI 契约全覆盖。

---

## 依赖关系

```
Phase 1 (基建)
   └─► Phase 2 (基础层) ──► 阻塞所有后续
          ├─► Phase 3 (US1 解封装)
          │      └─► Phase 4 (US2 语法) ──► Phase 5 (US3 工具)
          │             │                       │
          │             └─► Phase 6 (索引会话) ◄─┘
          │                    └─► Phase 7 (GUI + US4)
          │                           ├─► Phase 8 (US5 叠加)
          │                           └─► Phase 9 (US6 统计)
          └──────────────────────────────► Phase 10 (US7 导出)
                                            (依赖 P4/P5/P6/P8/P9 的数据产出)
```

**关键路径**: P1 → P2 → P3 → P4 → P6 → P7 → P8

**可并行的块**:
- Phase 2 内 T014–T021（models）全部可并行
- Phase 5 与 Phase 6 可并行（工具识别与索引互不依赖）
- Phase 8 与 Phase 9 可并行（叠加与统计互不依赖）
- 各阶段内标 `[P]` 的测试任务可并行

## 完成状态（2026-08-17 结账）

**116 / 118 完成。** 此前 118 个 checkbox 一个未勾、状态挂在 Draft，
而 v0.2–v0.6 都已交付 —— 那是记账滞后，不是功能缺失。
本次逐项核对代码与测试后补勾。

### 两项确实未完成（如实留空，不勾）

| 任务 | 内容 | 状态 |
|---|---|---|
| **T029** | `demux/base.py` 的 `Demuxer` 协议 | ❌ 从未建立 |
| **T117** | 手工验证导出的 CSV 能在 YUView 中加载并显示叠加 | ❌ 无法验证 |

**T029**：`adapters/base.py` 有 `BlockDataProvider` / `FrameDecoder`
两个协议，而 demux 层只有裸函数（`extract_es` / `open_and_select`）。
v0.3 加 IVF、v0.4 加 VVC 时都直接改函数，没出问题 ——
但那条协议是 spec 要求的，且 `adapters/` 有协议而 `demux/` 没有
是不对称的。**不追补**：四种容器已覆盖完，此刻加协议是为零个新增
调用方服务；若将来要加第五种容器形态，届时再抽。

**T117**：2026-08-17 做了能自动化的部分，**人眼确认那步仍未完成**。

### 已完成：按 YUView 的真实解析器源码校验

原先的 `test_yuview_csv_ordering.py` 是照
[yuview-stats-csv.md](contracts/yuview-stats-csv.md)（**我们自己写的
文档**）推导的。本次改为直接读 YUView v2.14 的
`YUViewLib/src/statistics/StatisticsFileCSV.cpp`，把它的硬规则
提成 `tests/contract/test_yuview_csv_parser_rules.py`（5 项，全过）：

| 规则 | 源码行 | 我们的 CSV |
|---|---|---|
| 列布局 poc/x/y/w/h/typeID/值 | :275-306 | ✅ 一致 |
| **列数决定语义**：7=标量、8=向量、10=线段 | :292-303 | ✅ 标量 7 列、MV 8 列，无 9 列 |
| `seq-specs` 至少 7 列（读 `f[6]` 取帧率） | :480-491 | ✅ 7 列 |
| `(poc, typeID)` 必须连续 | :124-128 | ✅ 0 处断裂 |
| 前六列走 `toInt()` | :275-306 | ✅ 全整数 |

**9 列是最危险的形态** —— 它会让 `rowItemList[9]` 越界。已注入该缺陷
验证测试确实会失败，不是装饰性断言。

顺带查清两个「声明了但零行」的类型是**数据真的不可得**而非导出漏了：
`RefIdxL0` 因 FFmpeg 的 side data 不含 ref_idx（实测 2297 个 MV 全为
None），`SliceIdx` 因 `basic.h264` 是单 slice。
在 `edge_multi_slice.h264` 上 SliceIdx 有 9000 行 —— 已固化为测试。

### 未完成：GUI 里人眼确认叠加显示

**这步无法自动化，故本项不勾。** YUView 是 GUI 应用，
「叠加显示正确且与本工具一致」只能人看。

环境情况：它不在 Homebrew（formula 与 cask 都没有），
官方最新版 v2.14（2023-09）的 macOS 包只有 **x86_64**
（`YUView-Mac12-Monterey.zip`，实测 `file` 确认），
本机 arm64 需经 Rosetta（已装）。包已能解开、二进制可执行，
但无头环境下起不了窗口。

补验步骤（约十分钟）：

1. `gh release download v2.14 --repo IENT/YUView --pattern "YUView-Mac12-Monterey.zip"`
   解压后 `xattr -dr com.apple.quarantine YUView.app`
2. `va analyze tests/fixtures/basic.h264 --out /tmp/t117`
   → `basic_stats.csv`；再
   `ffmpeg -i tests/fixtures/basic.h264 -pix_fmt yuv420p /tmp/t117/basic.yuv`
3. YUView 打开该 YUV（640x480、yuv420p、25fps），
   *Add Statistics File* 选同目录的 CSV
4. 确认 MBType / QP / MVL0 三种叠加都显示，且与 `va` 的 GUI 画面一致
5. 结论记回 [quickstart.md](quickstart.md)，勾掉本项

**风险面已比原先小很多**：格式层面的不符（会被解析器拒绝或读错列）
已由上述测试排除；剩下的风险是**语义**层面 ——
比如 POC 该用显示序还是解码序、`scaleFactor` 与我们的 1/4 像素约定
是否一致。那两处只有人眼比对才能确认。

### 六项曾疑似缺失，核对后确认已完成

tasks.md 里点名的测试文件名与实际文件名不一致，逐一确认覆盖后勾选：

| 任务 | tasks.md 写的文件 | 实际位置 |
|---|---|---|
| T038 多轨枚举 | `test_multi_track.py` | `test_demux.py::test_multi_track_enumeration` |
| T039 裸流时间戳 | `test_bare_stream_timestamps.py` | `test_demux.py::test_bare_stream_timestamps_unavailable_not_zero` |
| T050 PPS | `test_pps.py` | `test_sps_pps.py` |
| T058 ToolEvidence | `test_tool_evidence.py` | `test_coding_tools_schema.py::test_every_tool_has_nonempty_evidence` |
| T070 索引取消 | `test_index_cancel.py` | `test_performance.py::test_index_cancel_midway` |
| T086 无 ffmpeg 启动 | `test_no_ffmpeg_startup.py` | `test_responsiveness.py`（SC-011 节） |

## 任务统计

| 阶段 | 任务数 | 用户故事 |
|---|---|---|
| P1 基建 | 13 | — |
| P2 基础层 | 15 | — |
| P3 | 12 | US1 |
| P4 | 13 | US2 |
| P5 | 6 | US3 |
| P6 | 12 | — |
| P7 | 16 | US4 (+US2/US3 视图) |
| P8 | 13 | US5 |
| P9 | 8 | US6 |
| P10 | 10 | US7 |
| **合计** | **118** | |

## 实施提示

- **T049（trace_headers 比对）是最重要的单个任务**。它是章程 I 在自研解析器上的唯一客观保证。建议在 T040 之后立即搭起该测试的框架，边实现语法解析边跑比对，而非等 Phase 4 全部完成。
- **T087 是 Phase 8 的前置 spike**，结论会影响 T088/T093 的实现与 UI 呈现。先做它。
- **T028（import 边界测试）尽早生效**，它把章程 II/IV/V 的隔离要求变成自动化门禁，越早越省返工。
- 每个 Phase 完成后跑一次全量 `pytest`，避免后期集成时才发现回归。
