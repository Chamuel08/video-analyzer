"""VVC 全流语法层解析。

签名与 h264/hevc/av1 的 parse_stream 一致（syntax/registry 要求）。

**APS 是 VVC 特有的一层**：ALF/LMCS/缩放矩阵的系数在 APS 里，
引用它的图像只给一个 id。本模块维护 APS 仓库，
并把每帧引用的 APS 解析结果关联上去（SC-404）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from video_analyzer.models.enums import FrameType, ParseState
from video_analyzer.models.issues import AnalysisIssue
from video_analyzer.models.syntax import NalUnit
from video_analyzer.syntax import errors as err
from video_analyzer.syntax.bitreader import BitstreamError
from video_analyzer.syntax.nal_scanner import assign_access_units, scan
from video_analyzer.syntax.vvc.aps import Aps, parse_aps
from video_analyzer.syntax.vvc.pps import Pps, parse_pps
from video_analyzer.syntax.vvc.slice_header import SliceHeader, parse_slice_header
from video_analyzer.syntax.vvc.sps import Sps, parse_sps

# NAL 类型（§7.4.2.2）
SPS_NUT = 15
PPS_NUT = 16
APS_PREFIX_NUT = 17
APS_SUFFIX_NUT = 18
PH_NUT = 19


@dataclass
class ParsedSlice:
    """一个切片的解析结果（对齐 h264/hevc 的 ParsedSlice 鸭子接口）。"""

    nal_index: int
    header: SliceHeader
    byte_offset: int
    size_bytes: int
    sps_key: tuple[int, int]
    pps_key: tuple[int, int] | None
    nal_type: int
    aps_used: tuple[Aps, ...] = ()
    """本切片实际引用到的 APS（已关联，SC-404）。"""

    @property
    def frame_type(self) -> FrameType:
        return self.header.frame_type


@dataclass
class _Store:
    """参数集仓库（对齐 h264/hevc 的 store 鸭子接口）。"""

    sps_versions: dict[tuple[int, int], Sps] = field(default_factory=dict)
    pps_versions: dict[tuple[int, int], Pps] = field(default_factory=dict)
    aps_versions: dict[tuple[int, int], Aps] = field(default_factory=dict)
    """键是 (aps_params_type, aps_id) —— 三种类型的 id 空间独立。"""


@dataclass
class ParseResult:
    """VVC 全流语法层解析结果。"""

    nals: list[NalUnit] = field(default_factory=list)
    sps_list: list[Sps] = field(default_factory=list)
    pps_list: list[Pps] = field(default_factory=list)
    aps_list: list[Aps] = field(default_factory=list)
    slices: list[ParsedSlice] = field(default_factory=list)
    issues: list[AnalysisIssue] = field(default_factory=list)
    raw_nals: list = field(default_factory=list)
    """扫描出的 RawNal（已填 au_index）—— index_builder 用它算 AU 大小。"""
    _store: _Store = field(default_factory=_Store)

    @property
    def store(self):
        return self._store

    def slices_by_au(self) -> dict[int, list[ParsedSlice]]:
        au_of_nal = {n.index: n.au_index for n in self.nals}
        out: dict[int, list[ParsedSlice]] = {}
        for s in self.slices:
            out.setdefault(au_of_nal.get(s.nal_index, -1), []).append(s)
        return out

    def light_slices_by_au(self) -> dict[int, list[ParsedSlice]]:
        """VVC 无独立的轻量模式。

        slice header 里 APS 引用与 QP 都在前段，解析成本已经很低 ——
        不像 HEVC 的 slice header 占索引 90% 耗时。
        """
        return self.slices_by_au()


def parse_stream(
    data: bytes, *, parse_slices: bool = True, slice_headers: bool = True
) -> ParseResult:
    """解析整条 VVC 流的语法层。"""
    result = ParseResult()
    nals = assign_access_units(scan(data, codec="vvc"), {}, codec="vvc")
    result.raw_nals = nals

    for raw in nals:
        nal = NalUnit(
            index=raw.index,
            au_index=raw.au_index,
            nal_type=raw.nal_type,
            nal_ref_idc=0,
            forbidden_zero_bit=raw.forbidden_zero_bit,
            byte_offset=raw.start_code_offset,
            payload_offset=raw.payload_offset,
            length_bytes=raw.total_length,
            parse_state=ParseState.SKIPPED_UNKNOWN,
            temporal_id=raw.temporal_id,
            nuh_layer_id=raw.nuh_layer_id,
            has_size_field=False,
            truncated=raw.truncated,
        )
        result.nals.append(nal)

        if raw.truncated:
            issue = err.issue_truncated(raw.index, raw.payload_offset)
            nal.issues.append(issue)
            result.issues.append(issue)
            nal.parse_state = ParseState.FAILED
            continue

        try:
            _parse_one(raw, data, result, nal, parse_slices=parse_slices)
        except NotImplementedError as exc:
            # 未支持的语法形式：如实报告而非静默跳过（章程 I.1）
            issue = AnalysisIssue(
                severity=err.Severity.WARNING,
                code=err.UNSUPPORTED_FEATURE,
                message_zh=str(exc),
                nal_index=raw.index,
                byte_offset=raw.payload_offset,
            )
            nal.issues.append(issue)
            result.issues.append(issue)
            nal.parse_state = ParseState.FAILED
        except BitstreamError as exc:
            issue = err.issue_from_bitstream_error(
                exc, nal_index=raw.index,
                base_bit_offset=raw.rbsp_bit_base,
                context_zh=f"nal_unit_type={raw.nal_type}",
            )
            nal.issues.append(issue)
            result.issues.append(issue)
            nal.parse_state = ParseState.FAILED
        except Exception as exc:  # noqa: BLE001 — 坏流不得崩溃
            issue = err.issue_unexpected(
                exc, nal_index=raw.index, byte_offset=raw.payload_offset
            )
            nal.issues.append(issue)
            result.issues.append(issue)
            nal.parse_state = ParseState.FAILED

    return result


def _parse_one(raw, data: bytes, result: ParseResult, nal, *, parse_slices: bool):
    """按 NAL 类型分派解析。"""
    body = raw.rbsp_body(data)
    base = raw.rbsp_bit_base

    if raw.nal_type == SPS_NUT:
        sps = parse_sps(body, base)
        result.sps_list.append(sps)
        result.store.sps_versions[sps.key] = sps
        nal.syntax_root = sps.root
        nal.parse_state = ParseState.PARSED

    elif raw.nal_type == PPS_NUT:
        pps = parse_pps(body, base)
        result.pps_list.append(pps)
        result.store.pps_versions[pps.key] = pps
        nal.syntax_root = pps.root
        nal.parse_state = ParseState.PARSED

    elif raw.nal_type in (APS_PREFIX_NUT, APS_SUFFIX_NUT):
        aps = parse_aps(body, base)
        result.aps_list.append(aps)
        # 同键的 APS 可被后续覆盖 —— 后者生效（规范的激活语义）
        result.store.aps_versions[aps.key] = aps
        nal.syntax_root = aps.root
        nal.parse_state = ParseState.PARSED

    elif raw.nal_type == PH_NUT:
        # 独立的 PH NAL。vvenc 默认把 PH 内嵌在 SH 里，故此路径少见。
        raise NotImplementedError(
            "独立的图像头 NAL（PH_NUT）尚未解析 —— "
            "当前只支持内嵌在 slice header 中的形式"
        )

    elif raw.is_vcl and parse_slices:
        _parse_vcl(raw, body, base, result, nal)


def _parse_vcl(raw, body: bytes, base: int, result: ParseResult, nal) -> None:
    """解析 VCL NAL 的 slice header，并关联它引用的 APS。"""
    if not result.sps_list:
        issue = err.issue_missing_parameter_set(
            "sps", 0, nal_index=raw.index, byte_offset=raw.payload_offset
        )
        nal.issues.append(issue)
        result.issues.append(issue)
        nal.parse_state = ParseState.FAILED
        return
    if not result.pps_list:
        issue = err.issue_missing_parameter_set(
            "pps", 0, nal_index=raw.index, byte_offset=raw.payload_offset
        )
        nal.issues.append(issue)
        result.issues.append(issue)
        nal.parse_state = ParseState.FAILED
        return

    sps = result.sps_list[-1]
    pps = result.pps_list[-1]
    header = parse_slice_header(
        body, base, nal_type=raw.nal_type, sps=sps, pps=pps
    )

    # ---- SC-404：把引用的 APS id 解析成实际的 APS 对象
    used: list[Aps] = []
    for key in header.aps_refs.keys():
        aps = result.store.aps_versions.get(key)
        if aps is None:
            # 引用了不存在的 APS —— 明确报告，不静默忽略（章程 I.1）
            issue = AnalysisIssue(
                severity=err.Severity.ERROR,
                code=err.MISSING_SPS,
                message_zh=(
                    f"切片引用了不存在的 APS（类型 {key[0]}，id {key[1]}）"
                ),
                nal_index=raw.index,
                byte_offset=raw.payload_offset,
            )
            nal.issues.append(issue)
            result.issues.append(issue)
        else:
            used.append(aps)

    result.slices.append(
        ParsedSlice(
            nal_index=raw.index,
            header=header,
            byte_offset=raw.start_code_offset,
            size_bytes=raw.total_length,
            sps_key=sps.key,
            pps_key=pps.key,
            nal_type=raw.nal_type,
            aps_used=tuple(used),
        )
    )
    nal.syntax_root = header.root
    nal.parse_state = ParseState.PARSED
