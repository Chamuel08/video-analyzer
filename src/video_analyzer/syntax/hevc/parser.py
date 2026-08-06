"""HEVC 语法层总装。

结构与 v0.1 的 `h264/parser.py` 对称 —— 同样保证「单个 NAL 失败
不影响其它」（章程 II.1）。差异：多一级 VPS，slice 需要
SPS/PPS 双上下文，NAL 头两字节。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from video_analyzer.models.enums import FrameType, ParseState
from video_analyzer.models.issues import AnalysisIssue
from video_analyzer.models.syntax import NalUnit
from video_analyzer.syntax import errors as err
from video_analyzer.syntax.bitreader import BitstreamError
from video_analyzer.syntax.hevc.activation import HevcParameterSetStore
from video_analyzer.syntax.hevc.pps import parse_pps
from video_analyzer.syntax.hevc.slice_header import SliceHeader, parse_slice_header
from video_analyzer.syntax.hevc.sps import parse_sps
from video_analyzer.syntax.hevc.vps import parse_vps
from video_analyzer.syntax.nal_scanner import RawNal, assign_access_units, scan

# NAL 类型（§7.4.2.2）
NAL_VPS, NAL_SPS, NAL_PPS = 32, 33, 34
NAL_AUD, NAL_EOS, NAL_EOB, NAL_FD = 35, 36, 37, 38
NAL_PREFIX_SEI, NAL_SUFFIX_SEI = 39, 40


@dataclass
class ParsedSlice:
    """一个 slice segment 及其参数集引用。"""

    nal_index: int
    header: SliceHeader
    sps_key: tuple[int, int]
    pps_key: tuple[int, int]
    nal_type: int
    byte_offset: int
    size_bytes: int


@dataclass
class LightSlice:
    """轻量索引模式下的 slice 信息（章程 VI.1）。

    HEVC 的 slice_type 位置不固定（IRAP 多一个
    no_output_of_prior_pics_flag，且 num_extra_slice_header_bits
    可变），故轻量模式只能拿 first_slice 标志与 pps_id ——
    帧类型需完整解析才知道，此时报 UNKNOWN 而非猜（章程 I.1）。
    """

    nal_index: int
    first_slice_segment_in_pic_flag: int
    pps_id: int
    nal_type: int
    byte_offset: int
    size_bytes: int

    @property
    def frame_type(self) -> FrameType:
        return FrameType.UNKNOWN


@dataclass
class ParseResult:
    """HEVC 全流语法层解析结果。"""

    nals: list[NalUnit] = field(default_factory=list)
    raw_nals: list[RawNal] = field(default_factory=list)
    store: HevcParameterSetStore = field(default_factory=HevcParameterSetStore)
    slices: list[ParsedSlice] = field(default_factory=list)
    light_slices: list[LightSlice] = field(default_factory=list)
    issues: list[AnalysisIssue] = field(default_factory=list)

    @property
    def is_light(self) -> bool:
        return bool(self.light_slices) and not self.slices

    @property
    def au_count(self) -> int:
        return len({n.au_index for n in self.nals if n.au_index >= 0})

    def slices_by_au(self) -> dict[int, list[ParsedSlice]]:
        au_of = {n.index: n.au_index for n in self.nals}
        out: dict[int, list[ParsedSlice]] = {}
        for s in self.slices:
            out.setdefault(au_of.get(s.nal_index, -1), []).append(s)
        return out

    def light_slices_by_au(self) -> dict[int, list[LightSlice]]:
        au_of = {n.index: n.au_index for n in self.nals}
        out: dict[int, list[LightSlice]] = {}
        for s in self.light_slices:
            out.setdefault(au_of.get(s.nal_index, -1), []).append(s)
        return out


def parse_stream(
    data: bytes, *, parse_slices: bool = True, slice_headers: bool = True
) -> ParseResult:
    """解析整条 HEVC ES 的语法层。"""
    result = ParseResult()
    raw = scan(data, codec="hevc")
    first_slice_flags: dict[int, bool] = {}

    for rn in raw:
        nal = _parse_one(
            data, rn, result, first_slice_flags,
            parse_slices=parse_slices, slice_headers=slice_headers,
        )
        result.nals.append(nal)

    result.raw_nals = assign_access_units(raw, first_slice_flags, codec="hevc")
    au_by_index = {r.index: r.au_index for r in result.raw_nals}
    for nal in result.nals:
        nal.au_index = au_by_index.get(nal.index, -1)
    return result


def _parse_one(
    data: bytes,
    rn: RawNal,
    result: ParseResult,
    first_slice_flags: dict[int, bool],
    *,
    parse_slices: bool,
    slice_headers: bool,
) -> NalUnit:
    """解析单个 NAL。**任何异常都转成 issue**（章程 II.1）。"""
    nal = NalUnit(
        index=rn.index,
        nal_type=rn.nal_type,
        nal_ref_idc=0,  # HEVC 无此字段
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
    base_bit = rn.rbsp_bit_base

    try:
        if rn.nal_type == NAL_VPS:
            vps = parse_vps(body, base_bit)
            result.store.add_vps(vps, rn.index)
            nal.syntax_root = vps.root
            nal.parse_state = ParseState.PARSED
        elif rn.nal_type == NAL_SPS:
            sps = parse_sps(body, base_bit)
            result.store.add_sps(sps, rn.index)
            nal.syntax_root = sps.root
            nal.parse_state = ParseState.PARSED
        elif rn.nal_type == NAL_PPS:
            pps = parse_pps(body, base_bit)
            result.store.add_pps(pps, rn.index)
            nal.syntax_root = pps.root
            nal.parse_state = ParseState.PARSED
        elif rn.is_vcl and parse_slices:
            _parse_slice_nal(
                rn, nal, result, first_slice_flags, base_bit, body,
                full_header=slice_headers,
            )
        else:
            # SEI/AUD/填充等 —— v0.2 不解析其内容（spec 未要求），
            # 标为 skipped 而非 failed（它们不是错误）
            nal.parse_state = ParseState.SKIPPED_UNKNOWN
    except BitstreamError as exc:
        issue = err.issue_from_bitstream_error(
            exc, nal_index=rn.index, base_bit_offset=base_bit,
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
    rn: RawNal,
    nal: NalUnit,
    result: ParseResult,
    first_slice_flags: dict[int, bool],
    base_bit: int,
    body: bytes,
    *,
    full_header: bool,
) -> None:
    """解析 slice segment header，需先取 pps_id 才能拿参数集。"""
    from video_analyzer.syntax.bitreader import BitReader, extract_rbsp
    from video_analyzer.syntax.hevc.slice_header import IRAP_TYPES

    # 预读：first_slice_segment_in_pic_flag(1) [+ no_output(1)] + pps_id(ue)
    peek = BitReader(extract_rbsp(body).data)
    first_slice = peek.u(1)
    if rn.nal_type in IRAP_TYPES:
        peek.u(1)  # no_output_of_prior_pics_flag
    pps_id = peek.ue()
    first_slice_flags[rn.index] = bool(first_slice)

    if not full_header:
        result.light_slices.append(
            LightSlice(
                nal_index=rn.index,
                first_slice_segment_in_pic_flag=first_slice,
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
        body, base_bit, sps=sps, pps=pps, nal_type=rn.nal_type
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
