# Feature Specification: v0.1 核心框架 + H.264/AVC 分析

**Feature Branch**: `001-avc-core-mvp`
**Created**: 2026-07-31
**Status**: Draft
**Input**: 基于 spec-kit 范式，开发对标 Elecard StreamEye 的码流可视化分析工具。输入 MP4/TS
等容器或裸流，抽取 ES，展示所用编码算法工具与逐帧解码图。v0.1 交付 PySide6 桌面应用框架
与 H.264/AVC 全链路分析能力。技术设计以本目录 `plan.md`、`data-model.md`、`contracts/` 为准。

## User Scenarios & Testing *(mandatory)*

### User Story 1 - 打开容器文件并抽取 ES (Priority: P1)

编码工程师拿到一个 MP4 或 TS 文件，想确认里面的视频 ES 到底是什么编码参数，
并把 ES 存盘用其它工具交叉验证。

**Why this priority**: 这是所有分析的入口。没有 ES 抽取，后续语法/像素/逐块分析都无从谈起。
也是"输入可能是 mp4 或 ts"这一核心需求的直接落点。

**Independent Test**: 打开一个 H.264 的 MP4 与一个 H.264 的 TS，二者都能列出视频轨道
基本信息（分辨率/profile/level/帧数），并能"导出 ES"得到可被 ffprobe 正确识别的 Annex-B 文件。

**Acceptance Scenarios**:

1. **Given** 一个含 H.264 视频轨的 MP4，**When** 用户在应用中打开该文件，
   **Then** 轨道列表显示该视频轨的编码格式、分辨率、帧率、profile/level 与总帧数
2. **Given** 一个含 H.264 视频的 MPEG-2 TS（含多个 PID），**When** 打开该文件，
   **Then** 列出所有视频基本流并允许用户选择要分析的一路
3. **Given** 已打开的 MP4（AVCC 格式 extradata），**When** 用户执行"导出 ES",
   **Then** 产出的 `.h264` 为 Annex-B 起始码格式，SPS/PPS 已前置，可被 `ffprobe` 正确解析
4. **Given** 一个裸 Annex-B `.h264` 文件，**When** 直接打开，
   **Then** 无需容器解析即可进入分析（时间戳标记为不可用而非伪造）
5. **Given** 一个非视频文件或不支持的容器，**When** 打开，
   **Then** 显示可读中文错误信息，应用不崩溃

---

### User Story 2 - 浏览语法结构树与比特定位 (Priority: P1)

工程师需要检查参数集里每个语法元素的实际取值，确认编码器是否按预期配置，
并定位到该元素在码流中的比特位置。

**Why this priority**: 这是"展示里面使用的编码算法工具"的语法层基础，且不依赖解码成功，
对坏流分析尤其关键（章程 II）。

**Independent Test**: 打开一条 H.264 流，在语法树中展开 SPS，能看到
`profile_idc`/`chroma_format_idc`/`frame_mbs_only_flag` 等元素的值与比特偏移。

**Acceptance Scenarios**:

1. **Given** 已打开的 H.264 流，**When** 查看语法树，**Then** 按访问单元组织显示
   NAL 单元列表，每个 NAL 显示 `nal_unit_type`（含中文名称）、字节偏移与长度
2. **Given** 语法树中的一个 SPS 节点，**When** 展开，**Then** 逐语法元素显示名称、值、
   比特偏移与比特长度，且值与 `ffmpeg -bsf trace_headers` 输出一致
3. **Given** 选中任一语法元素，**When** 查看详情，**Then** 显示该元素在 ES 中的
   十六进制原始字节上下文
4. **Given** 一条被截断的流，**When** 打开，**Then** 已完整的 NAL 正常解析并展示，
   截断处标记为错误节点，应用不崩溃

---

### User Story 3 - 查看编码工具使用情况汇总 (Priority: P1)

工程师想快速回答"这条流用了哪些编码工具"——熵编码是 CABAC 还是 CAVLC、
是否开了 8x8 变换、是否用了加权预测、去块滤波参数如何、B 帧是否作参考。

**Why this priority**: 这是用户需求中"展示出里面使用的编码算法工具"的直接交付物，
也是本工具区别于普通播放器的核心价值。

**Independent Test**: 用 x264 以两组不同参数（`--no-cabac` vs 默认、开/关 8x8dct）编码，
工具的工具汇总面板必须正确区分这两条流。

**Acceptance Scenarios**:

1. **Given** 一条 High profile H.264 流，**When** 查看"编码工具"面板，**Then** 显示工具清单，
   每项含：工具名（中文+标准原名）、启用状态、判定依据的语法元素名与其值、来源标识
2. **Given** 一条 `--no-cabac` 编码的流，**When** 查看工具面板，
   **Then** 熵编码显示为 CAVLC，依据为 `entropy_coding_mode_flag = 0`
3. **Given** 一条开启 8x8 变换的 High profile 流，**When** 查看，
   **Then** `transform_8x8_mode_flag` 对应工具显示为启用
4. **Given** 一条流的工具开关在不同 PPS 间不一致，**When** 查看，
   **Then** 显示为"随 PPS 变化"并可展开查看各 PPS 的取值，不得只显示其中一个
5. **Given** 工具面板内容，**When** 用户导出，**Then** 产出 JSON 含全部工具项及其判定依据

---

### User Story 4 - 逐帧解码图浏览与帧导航 (Priority: P1)

工程师需要逐帧查看解码后的画面，定位某一帧的视觉问题，并了解该帧的类型与大小。

**Why this priority**: "逐帧的解码图"是用户明确要求的核心能力，也是逐块叠加的画布底图。

**Independent Test**: 打开一条含 I/P/B 帧的流，能逐帧前进/后退，画面正确，
帧类型标注与 `ffprobe -show_frames` 一致。

**Acceptance Scenarios**:

1. **Given** 已打开的流，**When** 用户点击下一帧/上一帧，**Then** 主视图显示对应帧的解码画面，
   并显示帧号、POC、帧类型（I/P/B）、是否 IDR、帧字节大小、slice QP
2. **Given** 已打开的流，**When** 用户在缩略图条中点击任意帧，
   **Then** 主视图跳转到该帧（通过回溯最近 IDR 并前向解码实现）
3. **Given** 主视图中的画面，**When** 用户缩放与平移，**Then** 支持 1:1 至至少 8 倍放大，
   放大时使用最近邻插值以便观察像素级细节
4. **Given** 显示顺序与解码顺序不同的流（含 B 帧），**When** 浏览，
   **Then** 用户可切换按显示顺序或解码顺序排列，且当前顺序明确标注
5. **Given** 一条含损坏帧的流，**When** 浏览到该帧，
   **Then** 显示可解码部分或占位图并标注解码错误，语法层信息仍完整可见
6. **Given** 一个 3840x2160 的长流，**When** 打开，**Then** 索引阶段显示进度且可中断，
   首帧可见时间不超过 SC-002 规定上限

---

### User Story 5 - 逐块叠加分析（宏块类型/MV/QP） (Priority: P2)

工程师需要在解码图上叠加宏块级信息，判断编码器的模式决策与码率分配是否合理：
哪些宏块是 skip、帧内预测方向、运动矢量指向、QP 空间分布。

**Why this priority**: 这是对标 Elecard StreamEye 的关键差异化能力，
但依赖 US4 的解码图作为底图，故排在 P2。

**Independent Test**: 打开一条 P 帧较多的流，开启 MV 叠加，
运动区域的 MV 箭头方向与画面运动方向一致；开启 QP 热力图，能看到 QP 空间差异。

**Acceptance Scenarios**:

1. **Given** 当前显示的 P 帧，**When** 开启"宏块类型"叠加，**Then** 每个 16x16 宏块按类型着色
   （Intra / Inter / Skip 等），并提供图例说明配色
2. **Given** 当前显示的 P 帧，**When** 开启"运动矢量"叠加，**Then** 以箭头绘制每个分区的 MV，
   起点为分区中心，长度按实际像素位移（含 1/4 像素精度），前后向参考用不同颜色区分
3. **Given** 当前帧，**When** 开启"QP 热力图"叠加，**Then** 按宏块 QP 值着色并显示色标与数值范围
4. **Given** 当前帧，**When** 开启"宏块划分"叠加，**Then** 绘制宏块与子宏块分区边界
5. **Given** 任一叠加层开启，**When** 用户点击某个宏块，
   **Then** 显示该宏块的详细属性（类型、分区、各分区 MV 与参考索引、QP、CBP）
6. **Given** 多个叠加层，**When** 用户同时开启，**Then** 可叠加显示且各层透明度可调
7. **Given** 逐块数据不可用的帧（如解码失败），**When** 开启叠加层，
   **Then** 明确提示该帧逐块数据不可用，不得绘制虚构数据

---

### User Story 6 - 码率与 QP 曲线统计视图 (Priority: P2)

工程师需要从全流视角看码率分配：哪些帧特别大、GOP 结构是否规整、QP 是否剧烈波动。

**Why this priority**: 提供全流概览，是定位问题帧的入口。依赖 US1 的索引数据。

**Independent Test**: 打开一条固定 GOP 的流，帧大小柱状图能明显看出 I 帧峰值与 GOP 周期。

**Acceptance Scenarios**:

1. **Given** 已完成索引的流，**When** 查看统计视图，**Then** 显示帧大小柱状图，
   按帧类型着色，横轴为帧号
2. **Given** 统计视图，**When** 查看 QP 曲线，**Then** 显示每帧平均 QP 随帧号变化的折线
3. **Given** 统计视图中的某一柱/点，**When** 用户点击，**Then** 主视图与语法树同步跳转到该帧
4. **Given** 已索引的流，**When** 查看 GOP 结构摘要，
   **Then** 显示 GOP 长度分布、各帧类型占比、平均码率、峰值码率
5. **Given** 一条 10000 帧以上的流，**When** 查看统计视图，
   **Then** 图表可缩放并保持交互流畅（降采样绘制允许，但导出数据必须完整）

---

### User Story 7 - 分析结果导出 (Priority: P3)

工程师需要把分析结果交给同事或接入自动化流程，需要机器可读的导出。

**Why this priority**: 自动化价值高，但可在交互能力完成后交付。

**Independent Test**: 对一条流执行导出，产出的 JSON 通过 `contracts/` 下 schema 校验；
逐块 CSV 能被 YUView 加载显示。

**Acceptance Scenarios**:

1. **Given** 已分析的流，**When** 导出流摘要，**Then** 产出 JSON 含容器信息、参数集、
   工具清单、逐帧索引，且通过 `stream-analysis.v1.schema.json` 校验
2. **Given** 已分析的流，**When** 导出逐块统计，**Then** 产出 YUView Statistics 兼容 CSV
   （`%;type;...` 头 + `POC;x;y;w;h;typeID;value` 数据行），可被 YUView 正确加载
3. **Given** 当前视图，**When** 用户导出当前帧截图，**Then** 产出含叠加层的 PNG
4. **Given** CLI，**When** 执行 `va analyze <input> --out <dir>`，
   **Then** 无需启动 GUI 即可产出上述 JSON 与 CSV（章程 V）

---

### Edge Cases

- **多 SPS/PPS 且 id 复用**：同一 id 的参数集在流中被重定义时，语法树须保留各版本历史，
  逐帧解析须使用该帧实际引用的版本
- **场编码/交织流**（`frame_mbs_only_flag = 0`）：MBAFF/PAFF 流的宏块几何与帧编码不同 →
  v0.1 是否支持见 Assumptions
- **多 slice 帧**：一帧含多个 slice 时，slice 边界须可见，各 slice 的 QP 可能不同
- **长期参考帧与 MMCO**：参考列表重排会影响 MV 参考索引的语义展示
- **SEI 未知类型**：未识别的 SEI payload 须显示为原始字节而非报错
- **分辨率中途变化**：新 SPS 改变分辨率时，缩略图与主视图须正确处理尺寸切换
- **TS 流丢包/不连续**：`continuity_counter` 跳变须上报，ES 拼接须在断点处标记
- **零帧或单帧流**：统计视图与导航须正常工作
- **超大 NAL**（单 NAL 超 100MB）：须有上限保护而非耗尽内存
- **10-bit / 4:2:2 内容**：High 10 / High 4:2:2 profile 的显示与像素值读取
- **外部工具缺失**：FFmpeg 不在 PATH 时，应用须启动并明确告知像素层能力不可用（章程 IV）

## Requirements *(mandatory)*

### 容器与 ES 抽取

- **FR-001**: 系统 MUST 支持打开以下输入：MP4/MOV、MPEG-2 TS、MKV、裸 Annex-B ES
- **FR-002**: 系统 MUST 列出输入中所有视频基本流，并允许用户选择分析目标
- **FR-003**: 系统 MUST 将 AVCC（长度前缀）格式转换为 Annex-B，且 SPS/PPS 从 extradata 前置
- **FR-004**: 系统 MUST 支持将抽取的 ES 导出为独立文件
- **FR-005**: 系统 MUST 为每帧记录容器层时间戳（PTS/DTS）；裸流场景 MUST 标记为不可用而非填 0
- **FR-006**: 系统 MUST 在 TS 输入中上报 `continuity_counter` 不连续事件

### 语法层解析

- **FR-007**: 系统 MUST 切分 NAL 单元并记录每个 NAL 的字节偏移、长度、`nal_unit_type`、
  `nal_ref_idc`
- **FR-008**: 系统 MUST 完整解析 SPS（含 VUI）、PPS、slice header、AUD、SEI 的语法元素
- **FR-009**: 系统 MUST 为每个语法元素记录名称、值、比特偏移、比特长度
- **FR-010**: 系统 MUST 按访问单元层级组织语法树（AU → NAL → 语法结构 → 元素）
- **FR-011**: 系统 MUST 在解析失败时产出结构化错误（含 NAL 索引、比特偏移、错误描述）
  且继续解析后续 NAL
- **FR-012**: 系统 MUST 维护参数集激活状态，使每帧能关联到其实际引用的 SPS/PPS 版本
- **FR-013**: 系统 MUST 支持显示语法元素对应的原始十六进制字节

### 编码工具识别

- **FR-014**: 系统 MUST 从参数集与 slice header 推导并展示 H.264 编码工具启用状态，
  至少覆盖：profile/level、熵编码模式（CABAC/CAVLC）、8x8 变换、场编码模式
  （frame/MBAFF/PAFF）、加权预测（显式/隐式）、去块滤波（含 disable_idc 与偏移）、
  自定义缩放矩阵、约束帧内预测、直接预测模式（空域/时域）、多参考帧数、
  长期参考帧、CABAC 初始化 idc、色度 QP 偏移、单色/色度格式、位深
- **FR-015**: 每个工具项 MUST 附带判定依据（语法元素名 + 取值 + 所在结构）
- **FR-016**: 当工具开关在流中随参数集或帧变化时，系统 MUST 显示为"变化"并可展开各取值
- **FR-017**: 系统 MUST 为每项工具数据标注来源标识（章程 I）

### 像素层解码

- **FR-018**: 系统 MUST 解码任意指定帧并显示解码后画面
- **FR-019**: 系统 MUST 支持随机访问跳转（回溯最近 IDR 后前向解码）
- **FR-020**: 系统 MUST 显示每帧的帧号、POC、帧类型、IDR 标志、字节大小、slice QP
- **FR-021**: 系统 MUST 提供缩略图导航条，按帧类型着色
- **FR-022**: 系统 MUST 支持显示顺序与解码顺序切换，并明确标注当前顺序
- **FR-023**: 系统 MUST 支持画面缩放（至少 8 倍）与平移，放大时使用最近邻插值
- **FR-024**: 系统 MUST 支持读取指定像素坐标的 Y/U/V 分量值
- **FR-025**: 解码失败时系统 MUST 标注错误并保持语法层功能可用（章程 II）

### 逐块分析与叠加

- **FR-026**: 系统 MUST 提取逐宏块信息：宏块类型、分区方式、各分区 MV
  （含分数像素精度）、参考索引、QP、CBP
- **FR-027**: 系统 MUST 提供以下叠加层：宏块类型着色、宏块/分区划分边界、
  运动矢量箭头、QP 热力图、slice 边界
- **FR-028**: 系统 MUST 允许多个叠加层同时开启，且各层可独立调整透明度
- **FR-029**: 系统 MUST 为每个叠加层提供图例（配色/色标含义）
- **FR-030**: 系统 MUST 支持点击宏块查看其完整属性明细
- **FR-031**: 逐块数据不可用时系统 MUST 明确提示，禁止绘制推测数据（章程 I）

### 统计视图

- **FR-032**: 系统 MUST 提供帧大小柱状图（按帧类型着色）
- **FR-033**: 系统 MUST 提供逐帧平均 QP 曲线
- **FR-034**: 系统 MUST 提供 GOP 结构摘要（GOP 长度分布、帧类型占比、平均/峰值码率）
- **FR-035**: 统计图表 MUST 支持点击跳转，并与主视图、语法树保持选中帧同步
- **FR-036**: 统计图表 MUST 支持横轴缩放

### 导出与 CLI

- **FR-037**: 系统 MUST 支持导出流分析 JSON，且符合 `contracts/stream-analysis.v1.schema.json`
- **FR-038**: 系统 MUST 支持导出 YUView Statistics 兼容 CSV 的逐块数据
- **FR-039**: 系统 MUST 支持导出当前帧（含叠加层）为 PNG
- **FR-040**: 系统 MUST 提供 CLI，无 GUI 环境下可完成 FR-037/FR-038 的导出（章程 V）

### 非功能性要求

- **FR-041**: 打开文件后 MUST 先完成轻量索引，索引过程 MUST 显示进度且可中断（章程 VI）
- **FR-042**: 解析/解码 MUST 在非 UI 线程执行，UI MUST 保持可响应且操作可取消（章程 V）
- **FR-043**: 帧缓存与逐块缓存 MUST 有显式容量上限与淘汰策略（章程 VI）
- **FR-044**: 外部工具（FFmpeg）缺失或版本不符时，系统 MUST 启动成功并告知受影响能力（章程 IV）
- **FR-045**: 所有用户可见文本 MUST 为中文，语法元素名保留标准原文（章程 VIII）

### Key Entities

- **MediaSource** — 用户打开的输入文件，含容器类型、时长、轨道列表
- **ElementaryStream** — 抽取出的视频基本流：编码格式、Annex-B 字节数据、
  逐帧时间戳、来源轨道标识。跨标准的统一契约（章程 III）
- **NalUnit** — 一个 NAL：类型、字节偏移、长度、所属 AU、解析状态
- **SyntaxNode** — 语法树节点：名称、值、比特偏移、比特长度、子节点、来源标识
- **ParameterSet** — SPS/PPS 实例：id、版本序号、生效范围、解析后的语法结构
- **CodingToolReport** — 工具清单：工具名、启用状态、判定依据、是否随流变化、来源
- **FrameIndexEntry** — 逐帧索引项：解码序号、显示序号、POC、帧类型、IDR 标志、
  字节偏移与大小、slice QP、引用的参数集
- **DecodedFrame** — 解码结果：像素平面数据、色彩格式、位深、尺寸、解码错误标记
- **BlockInfo** — 逐宏块信息：坐标、尺寸、类型、分区、MV 列表、参考索引、QP、CBP
- **BlockOverlay** — 渲染层抽象：叠加层类型、图元列表（着色块/边界线/矢量箭头）、
  图例定义。与具体标准解耦（跨版本不变量）
- **StreamStatistics** — 全流统计：帧大小序列、QP 序列、GOP 摘要、码率指标
- **AnalysisIssue** — 结构化问题项：严重级别、位置（帧号/NAL/比特偏移）、中文描述

## Success Criteria *(mandatory)*

- **SC-001**: 对 H.264 的 MP4、TS、MKV、裸流四种输入，ES 抽取成功率 100%（测试集内），
  导出的 ES 均可被 `ffprobe` 正确识别且帧数与原文件一致
- **SC-002**: 打开一个 1080p / 3000 帧的 H.264 文件，从打开到首帧可见 ≤ 5 秒；
  3840x2160 / 3000 帧 ≤ 15 秒
- **SC-003**: 已索引流内任意帧跳转，画面呈现 ≤ 2 秒（同 GOP 内 ≤ 0.5 秒）
- **SC-004**: SPS/PPS/slice header 全部语法元素的解析值与 `ffmpeg -bsf trace_headers`
  输出逐项一致（自动化比对测试，差异数为 0）
- **SC-005**: 工具识别面板能正确区分至少 6 组仅单一工具开关不同的对照码流
  （CABAC/CAVLC、8x8dct 开关、加权预测开关、去块滤波开关、多参考帧数、直接预测模式）
- **SC-006**: 对 4 类坏流（截断、比特翻转、缺失参数集、缺失 IDR）均不崩溃，
  且产出定位到 NAL 与比特偏移的结构化错误
- **SC-007**: 逐块 MV 叠加的数值与来源数据完全一致（抽样 100 个宏块，差异数为 0）
- **SC-008**: 导出的 JSON 100% 通过 schema 校验；导出的 CSV 能被 YUView 加载并显示叠加
- **SC-009**: 连续浏览 500 帧后进程常驻内存不超过 2GB 且无单调增长趋势
- **SC-010**: 任一耗时操作进行中，UI 交互响应延迟 ≤ 200ms，且操作可取消
- **SC-011**: FFmpeg 不可用时应用正常启动，语法层与统计功能完整可用

## Assumptions

- **目标用户**：视频编码工程师、质检与技术支持人员，具备编码标准基础知识，
  能理解 `frame_mbs_only_flag` 这类标准术语
- **运行环境**：本地桌面单机离线运行，主力平台 macOS（darwin/arm64），
  代码不引入平台特定 API 以便后续支持 Linux/Windows
- **外部工具**：假定 FFmpeg 8.x 可用（已验证本机 8.0.1）。v0.1 的像素解码与逐块数据
  经 FFmpeg 获取；已验证 H.264 的 `+export_mvs`（MV）与 `venc_params`（逐块 QP）可用，
  HEVC/AV1/VVC 不可用，故 v0.1 限定 H.264 并在后续版本引入参考软件 adapter
- **v0.1 范围限定**：
  - 仅 H.264/AVC；其它标准见 [`../ROADMAP.md`](../ROADMAP.md)
  - 仅逐帧解码图（单帧步进/跳转），**不做**实时播放
  - 仅 8-bit 4:2:0 与 4:2:2、10-bit 的显示；不保证 4:4:4 与 12-bit 以上
  - **不支持** MBAFF/PAFF 的逐块叠加（语法层仍完整解析并显示场编码工具状态），
    理由：场编码宏块几何与帧编码差异大，叠加渲染需专门处理，收益低于成本
  - **不做** SVC/MVC 多层流
  - **不做** 客观质量指标、两流对比、传输流合规校验（见 ROADMAP 的 Out of Scope）
- **测试素材**：由仓库内脚本用 ffmpeg + x264 生成，不依赖外网下载（章程 VII）
- **界面语言**：仅中文，不做 i18n 框架
