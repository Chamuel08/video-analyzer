"""AV1 语法层总装。

与 H.264/HEVC 的 parser 对称，但结构差异显著：

* 码流单元是 OBU 而非 NAL（无起始码、无 EPB）
* 「参数集」只有序列头一级（H.264 两级、HEVC 三级）
* 帧类型在 frame header 里，不是 OBU 类型决定的
  —— 故 `RawObu.is_irap` 恒 False，真正的判定要解 frame header

同样保证「单个 OBU 失败不影响其它」（章程 II.1）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from video_analyzer.models.enums import FrameType, ParseState
from video_analyzer.models.issues import AnalysisIssue
from video_analyzer.models.syntax import NalUnit
from video_analyzer.syntax import errors as err
from video_analyzer.syntax.av1.bitreader import Av1BitstreamError
from video_analyzer.syntax.av1.obu_scanner import (
    OBU_FRAME,
    OBU_FRAME_HEADER,
    OBU_SEQUENCE_HEADER,
    OBU_TEMPORAL_DELIMITER,
    OBU_TILE_GROUP,
    RawObu,
    obu_type_label_zh,
    scan_obus,
)
from video_analyzer.syntax.av1.sequence_header import (
    SequenceHeader,
    parse_sequence_header,
)

# frame_type（§6.8.2）
KEY_FRAME = 0
INTER_FRAME = 1
INTRA_ONLY_FRAME = 2
SWITCH_FRAME = 3

FRAME_TYPE_NAMES_ZH = {
    KEY_FRAME: "关键帧 (KEY)",
    INTER_FRAME: "帧间 (INTER)",
    INTRA_ONLY_FRAME: "仅帧内 (INTRA_ONLY)",
    SWITCH_FRAME: "切换帧 (SWITCH)",
    -1: "重显参考帧 (show_existing_frame)",
}


SHOW_EXISTING = -1
"""伪帧类型：本时间单元只重显参考帧，真实类型不可得（见 _parse_frame_obu）。"""


def frame_type_to_model(av1_type: int) -> FrameType:
    """AV1 帧类型 → 本仓库 FrameType。

    **AV1 的帧类型体系与 H.26x 不对应** —— 没有 B 帧概念
    （双向预测由复合模式表达，不是帧级属性）。映射按语义：
    KEY/INTRA_ONLY → I，INTER → P，SWITCH → P。

    真实的 AV1 类型保留在 `ParsedFrame.frame_type_raw`，不丢信息。
    `SHOW_EXISTING` 映射为 UNKNOWN —— 重显帧的类型取决于被引用那一帧，
    在本时间单元内不可得，不猜（章程 I.1）。
    """
    if av1_type in (KEY_FRAME, INTRA_ONLY_FRAME):
        return FrameType.I
    if av1_type in (INTER_FRAME, SWITCH_FRAME):
        return FrameType.P
    return FrameType.UNKNOWN


@dataclass
class ParsedFrame:
    """一帧（时间单元）的解析结果。"""

    obu_index: int
    frame_type_raw: int
    show_frame: int
    byte_offset: int
    size_bytes: int
    sequence_header_index: int
    show_existing_frame: bool = False
    """本时间单元只重显已解码的参考帧，不解码新帧（AV1 §6.8.2）。"""
    frame_to_show_map_idx: int | None = None
    """show_existing_frame 时引用的参考槽位（0–7）；否则 None。"""

    @property
    def frame_type(self) -> FrameType:
        return frame_type_to_model(self.frame_type_raw)

    @property
    def is_key(self) -> bool:
        """重显帧不是关键帧 —— 它不解码新内容，只是再显示一次旧帧。

        不加这条判断的话，show_existing_frame 会被误报为 IRAP，
        使跳转逻辑把它当作可独立解码的入口点。
        """
        if self.show_existing_frame:
            return False
        return self.frame_type_raw == KEY_FRAME

    @property
    def type_label_zh(self) -> str:
        return FRAME_TYPE_NAMES_ZH.get(
            self.frame_type_raw, f"未知 ({self.frame_type_raw})"
        )

    # ---------------- 与 h264/hevc ParsedSlice 对齐的鸭子接口 ----------------
    #
    # index_builder 通过 .header/.sps_key/.nal_index 访问 slice。
    # 在此适配而非改 index_builder —— 守住 SC-204 的 core/ 零改动。

    @property
    def header(self):
        """AV1 无 slice header —— 返回自身，其上有 frame_type 等字段。"""
        return self

    @property
    def nal_index(self) -> int:
        return self.obu_index

    @property
    def sps_key(self) -> tuple[int, int]:
        return (0, self.sequence_header_index + 1)

    @property
    def pps_key(self) -> tuple[int, int] | None:
        return None

    @property
    def nal_type(self) -> int:
        return OBU_FRAME

    def slice_qp(self, pps) -> float | None:
        """AV1 的量化在 frame header 的 base_q_idx（0–255，非 0–51 的 QP）。

        v0.3 只解到 frame_type，未取 base_q_idx —— 如实返回 None
        而非猜（章程 I.1）。逐块 QP 由 libaom inspect 提供。
        """
        return None


@dataclass
class ParseResult:
    """AV1 全流语法层解析结果。"""

    nals: list[NalUnit] = field(default_factory=list)
    """沿用 nals 命名以便上层统一处理 —— 实际装的是 OBU。

    命名保留是刻意的：core/ 与 gui/ 通过 session.nals 访问语法树，
    改名会波及那两层（SC-204 要守住零改动）。docstring 说明真相。
    """

    raw_obus: list[RawObu] = field(default_factory=list)
    sequence_headers: list[SequenceHeader] = field(default_factory=list)
    frames: list[ParsedFrame] = field(default_factory=list)
    issues: list[AnalysisIssue] = field(default_factory=list)

    @property
    def is_light(self) -> bool:
        return False

    @property
    def au_count(self) -> int:
        return len(self.frames)

    @property
    def raw_nals(self) -> list[RawObu]:
        """别名 —— index_builder 用 raw_nals 算 AU 大小。

        AV1 的 OBU 已在 parse_stream 里按时间分隔符归入帧，
        au_index 由 _assign_obu_au 填充。
        """
        return self.raw_obus

    # 与 h264/hevc 的 ParseResult 对齐的鸭子接口
    @property
    def store(self):
        """AV1 没有多级参数集仓库 —— 返回轻量适配对象。"""
        return _SequenceStore(self.sequence_headers)

    def slices_by_au(self) -> dict[int, list]:
        """AV1 无 slice 概念（tile group 最接近）。

        为兼容 index_builder 的接口，把每帧当作单 slice。
        """
        return {i: [f] for i, f in enumerate(self.frames)}

    def light_slices_by_au(self) -> dict[int, list]:
        return self.slices_by_au()


@dataclass
class _SequenceStore:
    """把序列头列表包装成类似参数集仓库的接口。"""

    headers: list[SequenceHeader]

    @property
    def sps_versions(self) -> dict[tuple[int, int], SequenceHeader]:
        return {(0, i + 1): h for i, h in enumerate(self.headers)}

    @property
    def pps_versions(self) -> dict:
        return {}

    @property
    def sps_count(self) -> int:
        return len(self.headers)

    @property
    def pps_count(self) -> int:
        return 0

    def has_redefinition(self) -> bool:
        return len(self.headers) > 1


def parse_stream(
    data: bytes, *, parse_slices: bool = True, slice_headers: bool = True
) -> ParseResult:
    """解析整条 AV1 流的语法层。

    签名与 h264/hevc 的 parse_stream 一致（syntax/registry 要求），
    但 `slice_headers` 对 AV1 无意义 —— frame header 很短，
    没有「轻量模式」的必要（对比 HEVC 的 slice header 占索引 90% 耗时）。
    """
    result = ParseResult()

    # IVF 是容器，不是 ES。不拦的话会把 32 字节文件头当 OBU 头解，
    # 产出 0 帧 0 序列头 **0 问题** —— 静默的空结果会被读成「空流」。
    #
    # 此处只**识别并拒收**，不解封装 —— 容器处理是 demux 的职责
    # （章程 III），syntax/ 不依赖 demux/。解封装用
    # `demux.ivf.extract_obu_stream`，正常路径由 `AnalysisSession.open`
    # 经 `extract_es` 完成。
    if _looks_like_ivf(data):
        result.issues.append(
            AnalysisIssue(
                severity=err.Severity.ERROR,
                code=err.UNSUPPORTED_FEATURE,
                message_zh=(
                    "输入是 IVF 容器而非裸 OBU 流，语法层不解容器；"
                    "请先经 demux 解封装（demux.ivf.extract_obu_stream）"
                ),
                nal_index=0,
                byte_offset=0,
            )
        )
        return result

    obus = scan_obus(data)
    result.raw_obus = obus

    frame_start = 0
    frame_bytes = 0
    pending_frame: ParsedFrame | None = None

    for obu in obus:
        nal = _make_nal_unit(obu)
        result.nals.append(nal)

        if obu.truncated:
            issue = AnalysisIssue(
                severity=err.Severity.ERROR,
                code=err.NAL_TRUNCATED,
                message_zh=f"OBU #{obu.index} 截断（{obu.label_zh}）",
                nal_index=obu.index,
                byte_offset=obu.offset,
            )
            nal.issues.append(issue)
            result.issues.append(issue)
            nal.parse_state = ParseState.FAILED
            continue

        try:
            if obu.obu_type == OBU_SEQUENCE_HEADER:
                sh = parse_sequence_header(obu.payload(data), obu.rbsp_bit_base)
                result.sequence_headers.append(sh)
                nal.syntax_root = sh.root
                nal.parse_state = ParseState.PARSED
            elif obu.obu_type == OBU_TEMPORAL_DELIMITER:
                # 时间单元边界 —— 结算上一帧
                if pending_frame is not None:
                    pending_frame.size_bytes = frame_bytes
                    result.frames.append(pending_frame)
                    pending_frame = None
                frame_start = obu.offset
                frame_bytes = 0
                nal.parse_state = ParseState.PARSED
            elif obu.obu_type in (OBU_FRAME, OBU_FRAME_HEADER) and parse_slices:
                # Frame OBU 本身也是帧边界。**不能只靠时间分隔符结算** ——
                # TD 在 AV1 里是可选的，mp4/WebM 封装通常剥离它
                # （容器的样本边界已划分时间单元）。只认 TD 的话，
                # 无 TD 的流里每个新帧都会覆盖 pending_frame，
                # 30 帧最终只剩 1 帧（实测 av1_basic.mp4 正是如此）。
                if pending_frame is not None:
                    pending_frame.size_bytes = frame_bytes
                    result.frames.append(pending_frame)
                    frame_start = obu.offset
                    frame_bytes = 0
                pending_frame = _parse_frame_obu(
                    obu, data, result, frame_start, nal
                )
        except Av1BitstreamError as exc:
            issue = err.issue_from_bitstream_error(
                exc, nal_index=obu.index,
                base_bit_offset=obu.rbsp_bit_base,
                context_zh=obu.label_zh,
            )
            nal.issues.append(issue)
            result.issues.append(issue)
            nal.parse_state = ParseState.FAILED
        except Exception as exc:  # noqa: BLE001
            issue = err.issue_unexpected(
                exc, nal_index=obu.index, byte_offset=obu.offset
            )
            nal.issues.append(issue)
            result.issues.append(issue)
            nal.parse_state = ParseState.FAILED

        frame_bytes += obu.total_size

    if pending_frame is not None:
        pending_frame.size_bytes = frame_bytes
        result.frames.append(pending_frame)

    result.raw_obus = _assign_obu_au(obus)
    return result


def _looks_like_ivf(data: bytes) -> bool:
    """IVF 文件头签名（"DKIF"）。

    自己判而不复用 `adapters/libaom/ivf.is_ivf` —— syntax/ 不得依赖
    adapters/（章程 II.1）。判据只有 4 字节，重复无实质代价。
    """
    return data[:4] == b"DKIF"


def _assign_obu_au(obus: list[RawObu]) -> list[RawObu]:
    """按时间单元给 OBU 编 AU 号（对应 nal_scanner.assign_access_units）。

    边界有两种：时间分隔符，以及**新的 Frame/Frame Header OBU**。
    后者必需 —— TD 在 AV1 里可选，mp4/WebM 封装通常剥离，
    只认 TD 会把整条流并成一个 AU。

    冗余帧头（OBU_REDUNDANT_FRAME_HEADER）不算边界：
    它重复的是当前帧的头，按规范属于同一时间单元。
    """
    import dataclasses

    out: list[RawObu] = []
    au = -1
    seen_frame_in_au = False
    for obu in obus:
        if obu.obu_type == OBU_TEMPORAL_DELIMITER or au < 0:
            au += 1
            seen_frame_in_au = False
        elif obu.obu_type in (OBU_FRAME, OBU_FRAME_HEADER):
            if seen_frame_in_au:
                au += 1
            seen_frame_in_au = True
        out.append(dataclasses.replace(obu, au_index=au))
    return out


def _make_nal_unit(obu: RawObu) -> NalUnit:
    """OBU → NalUnit（语法树的展示容器）。

    复用 NalUnit 而非新建 ObuUnit：gui/ 的语法树视图消费的是 NalUnit，
    新建类型会波及 gui/（SC-204 要守零改动）。字段语义在此对齐：
    nal_type ← obu_type，label_zh 用 AV1 的名称。
    """
    return NalUnit(
        index=obu.index,
        nal_type=obu.obu_type,
        nal_ref_idc=0,
        byte_offset=obu.offset,
        payload_offset=obu.payload_offset,
        length_bytes=obu.total_size,
        parse_state=ParseState.SKIPPED_UNKNOWN,
        label_override=obu_type_label_zh(obu.obu_type),
    )


def _parse_frame_obu(
    obu: RawObu, data: bytes, result: ParseResult, frame_start: int, nal
) -> ParsedFrame | None:
    """解析 frame header 的前若干字段以取帧类型。

    **只解到 frame_type 与 show_frame** —— 完整的 frame header 极长
    （含参考帧管理、CDEF/LR 参数、量化器矩阵等），而索引只需帧类型。
    完整解析留给后续版本（若 UI 要展示 frame header 全部字段）。

    这是刻意的范围限定，不是遗漏 —— docstring 说明清楚。
    """
    from video_analyzer.syntax.av1.bitreader import Av1BitReader
    from video_analyzer.syntax.av1.tree import Av1TreeBuilder

    if not result.sequence_headers:
        issue = err.issue_missing_parameter_set(
            "sps", 0, nal_index=obu.index, byte_offset=obu.offset
        )
        nal.issues.append(issue)
        result.issues.append(issue)
        nal.parse_state = ParseState.FAILED
        return None

    sh = result.sequence_headers[-1]
    reader = Av1BitReader(obu.payload(data))
    tb = Av1TreeBuilder(reader, obu.rbsp_bit_base)

    with tb.structure("frame_header_obu"):
        if sh.reduced_still_picture_header:
            frame_type = KEY_FRAME
            show = 1
            tb.note("frame_type", KEY_FRAME)
        else:
            show_existing = tb.flag("show_existing_frame")
            if show_existing:
                # 重显已解码的参考帧：本单元不含新的帧数据。
                # **不能填 KEY_FRAME** —— 那会让它被误判为 IRAP 跳转入口。
                # 真实帧类型取决于被引用的那一帧，此处不可得，
                # 故如实标为 UNKNOWN 并记下槽位（章程 I.1：不猜）。
                map_idx = tb.f("frame_to_show_map_idx", 3)
                nal.syntax_root = tb.root()
                nal.parse_state = ParseState.PARSED
                return ParsedFrame(
                    obu_index=obu.index,
                    frame_type_raw=-1,
                    show_frame=1,
                    byte_offset=frame_start,
                    size_bytes=0,
                    sequence_header_index=len(result.sequence_headers) - 1,
                    show_existing_frame=True,
                    frame_to_show_map_idx=map_idx,
                )
            frame_type = tb.f("frame_type", 2)
            show = tb.flag("show_frame")

        tb.note("FrameTypeLabel", frame_type)

    nal.syntax_root = tb.root()
    nal.parse_state = ParseState.PARTIAL
    return ParsedFrame(
        obu_index=obu.index,
        frame_type_raw=frame_type,
        show_frame=show,
        byte_offset=frame_start,
        size_bytes=0,
        sequence_header_index=len(result.sequence_headers) - 1,
    )
