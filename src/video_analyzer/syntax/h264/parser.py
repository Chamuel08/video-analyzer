"""H.264 语法层总装（T045/T047）。

把 NAL 扫描、参数集激活、各结构解析串起来，并**保证单个 NAL 失败不影响其它**
（章程 II.1、FR-011）。这是「坏流也能分析」的落点。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from video_analyzer.models.enums import ParseState, SliceType
from video_analyzer.models.issues import AnalysisIssue
from video_analyzer.models.syntax import NalUnit
from video_analyzer.syntax import errors as err
from video_analyzer.syntax.bitreader import BitstreamError
from video_analyzer.syntax.h264.activation import ParameterSetStore
from video_analyzer.syntax.h264.pps import parse_pps
from video_analyzer.syntax.h264.sei import parse_sei
from video_analyzer.syntax.h264.slice_header import SliceHeader, parse_slice_header
from video_analyzer.syntax.h264.sps import parse_sps
from video_analyzer.syntax.nal_scanner import RawNal, assign_access_units, scan


@dataclass
class ParsedSlice:
    """一个 slice 的解析结果与其参数集引用。"""

    nal_index: int
    header: SliceHeader
    sps_key: tuple[int, int]
    pps_key: tuple[int, int]
    nal_type: int
    byte_offset: int
    size_bytes: int


@dataclass(frozen=True)
class LightSlice:
    """轻量索引模式下的 slice 信息（章程 VI.1）。

    只含 slice header 前三个 ue(v) 能给出的字段 —— 足够建帧索引
    （帧类型、AU 边界、大小、偏移），不足以做工具识别或 QP 计算。
    """

    nal_index: int
    first_mb_in_slice: int
    slice_type_raw: int
    pps_id: int
    nal_type: int
    byte_offset: int
    size_bytes: int

    @property
    def frame_type(self) -> FrameType:
        try:
            return SliceType(self.slice_type_raw).frame_type
        except ValueError:
            return FrameType.UNKNOWN


@dataclass
class ParseResult:
    """全流语法层解析结果。"""

    nals: list[NalUnit] = field(default_factory=list)
    raw_nals: list[RawNal] = field(default_factory=list)
    store: ParameterSetStore = field(default_factory=ParameterSetStore)
    slices: list[ParsedSlice] = field(default_factory=list)
    light_slices: list[LightSlice] = field(default_factory=list)
    """轻量模式产出；与 slices 二者其一非空。"""
    issues: list[AnalysisIssue] = field(default_factory=list)

    @property
    def is_light(self) -> bool:
        return bool(self.light_slices) and not self.slices

    @property
    def au_count(self) -> int:
        return len({n.au_index for n in self.nals if n.au_index >= 0})

    def slices_by_au(self) -> dict[int, list[ParsedSlice]]:
        au_of_nal = {n.index: n.au_index for n in self.nals}
        out: dict[int, list[ParsedSlice]] = {}
        for s in self.slices:
            au = au_of_nal.get(s.nal_index, -1)
            out.setdefault(au, []).append(s)
        return out

    def light_slices_by_au(self) -> dict[int, list[LightSlice]]:
        au_of_nal = {n.index: n.au_index for n in self.nals}
        out: dict[int, list[LightSlice]] = {}
        for s in self.light_slices:
            au = au_of_nal.get(s.nal_index, -1)
            out.setdefault(au, []).append(s)
        return out


def parse_stream(
    data: bytes,
    *,
    parse_slices: bool = True,
    slice_headers: bool = True,
) -> ParseResult:
    """解析整条 ES 的语法层。

    两遍扫描：第一遍解析参数集与 slice header（拿到 first_mb_in_slice），
    第二遍据此切分访问单元 —— AU 边界判定需要 first_mb_in_slice
    （见 nal_scanner.assign_access_units）。

    :param slice_headers: False 时只预读 slice 的前三个 ue(v)
        （first_mb_in_slice / slice_type / pps_id），**不做完整 slice header 解析**。
        这是章程 VI.1 的轻量索引模式 —— 实测在 UHD/3000 帧上把
        索引耗时从 21s 降到 1s 量级，因为完整 slice header 解析
        （参考列表重排、MMCO、加权预测表）占了绝大部分成本。
    """
    result = ParseResult()
    raw = scan(data)
    first_mb_zero: dict[int, bool] = {}

    for rn in raw:
        nal = _parse_one(
            data,
            rn,
            result,
            first_mb_zero,
            parse_slices=parse_slices,
            slice_headers=slice_headers,
        )
        result.nals.append(nal)

    # 有了 first_mb_in_slice 才能正确切 AU
    result.raw_nals = assign_access_units(raw, first_mb_zero)
    au_by_index = {r.index: r.au_index for r in result.raw_nals}
    for nal in result.nals:
        nal.au_index = au_by_index.get(nal.index, -1)

    return result


def _parse_one(
    data: bytes,
    rn: RawNal,
    result: ParseResult,
    first_mb_zero: dict[int, bool],
    *,
    parse_slices: bool,
    slice_headers: bool = True,
) -> NalUnit:
    """解析单个 NAL。**任何异常都转成 issue，不向上抛**（章程 II.1）。"""
    nal = NalUnit(
        index=rn.index,
        nal_type=rn.nal_type,
        nal_ref_idc=rn.nal_ref_idc,
        forbidden_zero_bit=rn.forbidden_zero_bit,
        byte_offset=rn.start_code_offset,
        payload_offset=rn.payload_offset,
        length_bytes=rn.payload_length,
    )

    if rn.forbidden_zero_bit:
        issue = err.issue_forbidden_bit(rn.index, rn.payload_offset)
        nal.issues.append(issue)
        result.issues.append(issue)
        nal.parse_state = ParseState.FAILED
        return nal

    if rn.truncated:
        issue = err.issue_truncated(rn.index, rn.payload_offset)
        nal.issues.append(issue)
        result.issues.append(issue)

    body = rn.rbsp_body(data)
    base_bit = (rn.payload_offset + 1) * 8

    try:
        if rn.nal_type == 7:
            sps = parse_sps(body, base_bit)
            result.store.add_sps(sps, rn.index)
            nal.syntax_root = sps.root
            nal.parse_state = ParseState.PARSED
        elif rn.nal_type == 8:
            pps = parse_pps(body, base_bit)
            result.store.add_pps(pps, rn.index)
            nal.syntax_root = pps.root
            nal.parse_state = ParseState.PARSED
        elif rn.nal_type == 6:
            nal.syntax_root = parse_sei(body, base_bit)
            nal.parse_state = ParseState.PARSED
        elif rn.nal_type in (1, 5) and parse_slices:
            _parse_slice_nal(
                data,
                rn,
                nal,
                result,
                first_mb_zero,
                base_bit,
                body,
                full_header=slice_headers,
            )
        elif rn.nal_type == 9:
            nal.syntax_root = _parse_aud(body, base_bit)
            nal.parse_state = ParseState.PARSED
        else:
            nal.parse_state = ParseState.SKIPPED_UNKNOWN
    except BitstreamError as exc:
        issue = err.issue_from_bitstream_error(
            exc,
            nal_index=rn.index,
            base_bit_offset=base_bit,
            context_zh=f"NAL 类型 {rn.nal_type}",
        )
        nal.issues.append(issue)
        result.issues.append(issue)
        nal.parse_state = ParseState.PARTIAL if nal.syntax_root else ParseState.FAILED
    except err.SyntaxParseError as exc:
        issue = err.issue_from_parse_error(
            exc, nal_index=rn.index, base_bit_offset=base_bit
        )
        nal.issues.append(issue)
        result.issues.append(issue)
        nal.parse_state = ParseState.FAILED
    except Exception as exc:  # noqa: BLE001 — 兜底，绝不让解析崩溃
        issue = err.issue_unexpected(
            exc, nal_index=rn.index, byte_offset=rn.payload_offset
        )
        nal.issues.append(issue)
        result.issues.append(issue)
        nal.parse_state = ParseState.FAILED

    return nal


def _parse_slice_nal(
    data: bytes,
    rn: RawNal,
    nal: NalUnit,
    result: ParseResult,
    first_mb_zero: dict[int, bool],
    base_bit: int,
    body: bytes,
    *,
    full_header: bool = True,
) -> None:
    """解析 slice NAL，需先解析出 pic_parameter_set_id 才能取参数集。"""
    from video_analyzer.syntax.bitreader import BitReader, extract_rbsp

    # 预读 first_mb_in_slice / slice_type / pps_id（都是 ue(v)，无需上下文）
    peek = BitReader(extract_rbsp(body).data)
    first_mb = peek.ue()
    slice_type_raw = peek.ue()
    pps_id = peek.ue()
    first_mb_zero[rn.index] = first_mb == 0

    if not full_header:
        # 轻量模式：只记录索引所需的最小信息（章程 VI.1）
        result.light_slices.append(
            LightSlice(
                nal_index=rn.index,
                first_mb_in_slice=first_mb,
                slice_type_raw=slice_type_raw,
                pps_id=pps_id,
                nal_type=rn.nal_type,
                byte_offset=rn.start_code_offset,
                size_bytes=rn.total_length,
            )
        )
        nal.parse_state = ParseState.PARTIAL
        return

    resolved = result.store.resolve_for_slice(pps_id)
    if resolved is None:
        kind = "pps" if result.store.active_pps(pps_id) is None else "sps"
        issue = err.issue_missing_parameter_set(
            kind, pps_id, nal_index=rn.index, byte_offset=rn.payload_offset
        )
        nal.issues.append(issue)
        result.issues.append(issue)
        nal.parse_state = ParseState.FAILED
        return

    pps_key, pps, sps_key, sps = resolved
    header = parse_slice_header(
        body,
        base_bit,
        sps=sps,
        pps=pps,
        nal_type=rn.nal_type,
        nal_ref_idc=rn.nal_ref_idc,
    )
    nal.syntax_root = header.root
    nal.parse_state = ParseState.PARSED
    result.slices.append(
        ParsedSlice(
            nal_index=rn.index,
            header=header,
            sps_key=sps_key,
            pps_key=pps_key,
            nal_type=rn.nal_type,
            byte_offset=rn.start_code_offset,
            size_bytes=rn.total_length,
        )
    )


def _parse_aud(body: bytes, base_bit: int):
    from video_analyzer.syntax.bitreader import BitReader, extract_rbsp
    from video_analyzer.syntax.tree import TreeBuilder

    rbsp = extract_rbsp(body)
    reader = BitReader(rbsp.data)
    tb = TreeBuilder(reader, rbsp, base_bit)
    with tb.structure("access_unit_delimiter_rbsp"):
        tb.u("primary_pic_type", 3)
        tb.rbsp_trailing_bits()
    return tb.root()
