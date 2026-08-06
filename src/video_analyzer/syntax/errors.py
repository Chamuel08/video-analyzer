"""解析错误 → AnalysisIssue（T024、FR-011）。

原则：**单个 NAL 解析失败不影响其它 NAL**（章程 II.1）。
解析器把异常转成带定位信息的 issue，调用方继续处理下一个 NAL。
"""

from __future__ import annotations

from video_analyzer.models.enums import Severity
from video_analyzer.models.issues import AnalysisIssue
from video_analyzer.syntax.bitreader import BitstreamError

# 稳定错误码
NAL_TRUNCATED = "NAL_TRUNCATED"
INVALID_UE = "INVALID_UE"
UNEXPECTED_END = "UNEXPECTED_END"
BAD_TRAILING_BITS = "BAD_TRAILING_BITS"
MISSING_SPS = "MISSING_SPS"
MISSING_PPS = "MISSING_PPS"
UNKNOWN_NAL_TYPE = "UNKNOWN_NAL_TYPE"
FORBIDDEN_BIT_SET = "FORBIDDEN_BIT_SET"
UNSUPPORTED_FEATURE = "UNSUPPORTED_FEATURE"
PARSE_FAILED = "PARSE_FAILED"
VALUE_OUT_OF_RANGE = "VALUE_OUT_OF_RANGE"


class SyntaxParseError(Exception):
    """语法解析失败。总是可转为 AnalysisIssue。"""

    def __init__(
        self,
        message_zh: str,
        *,
        code: str = PARSE_FAILED,
        bit_offset: int | None = None,
        severity: Severity = Severity.ERROR,
    ) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh
        self.code = code
        self.bit_offset = bit_offset
        self.severity = severity


def issue_from_bitstream_error(
    exc: BitstreamError,
    *,
    nal_index: int,
    base_bit_offset: int = 0,
    context_zh: str = "",
) -> AnalysisIssue:
    """BitstreamError → AnalysisIssue，比特偏移换算到 ES 绝对坐标。"""
    prefix = f"{context_zh}：" if context_zh else ""
    return AnalysisIssue(
        severity=Severity.ERROR,
        code=exc.code,
        message_zh=f"{prefix}{exc.message_zh}",
        nal_index=nal_index,
        bit_offset=base_bit_offset + exc.bit_offset,
        byte_offset=(base_bit_offset + exc.bit_offset) // 8,
    )


def issue_from_parse_error(
    exc: SyntaxParseError,
    *,
    nal_index: int,
    base_bit_offset: int = 0,
) -> AnalysisIssue:
    bit = None if exc.bit_offset is None else base_bit_offset + exc.bit_offset
    return AnalysisIssue(
        severity=exc.severity,
        code=exc.code,
        message_zh=exc.message_zh,
        nal_index=nal_index,
        bit_offset=bit,
        byte_offset=None if bit is None else bit // 8,
    )


def issue_unexpected(
    exc: Exception,
    *,
    nal_index: int,
    byte_offset: int,
) -> AnalysisIssue:
    """兜底：任何未预期的异常也要变成 issue 而非让程序崩溃（章程 II.1）。"""
    return AnalysisIssue(
        severity=Severity.ERROR,
        code=PARSE_FAILED,
        message_zh=f"解析异常（{type(exc).__name__}）：{exc}",
        nal_index=nal_index,
        byte_offset=byte_offset,
    )


def issue_truncated(nal_index: int, byte_offset: int) -> AnalysisIssue:
    return AnalysisIssue(
        severity=Severity.WARNING,
        code=NAL_TRUNCATED,
        message_zh="NAL 单元疑似被截断（末字节为 0x00，缺少 RBSP 停止位）",
        nal_index=nal_index,
        byte_offset=byte_offset,
    )


def issue_forbidden_bit(nal_index: int, byte_offset: int) -> AnalysisIssue:
    return AnalysisIssue(
        severity=Severity.ERROR,
        code=FORBIDDEN_BIT_SET,
        message_zh="forbidden_zero_bit 为 1，该 NAL 头无效",
        nal_index=nal_index,
        byte_offset=byte_offset,
    )


def issue_missing_parameter_set(
    kind: str, ps_id: int, *, nal_index: int, byte_offset: int
) -> AnalysisIssue:
    code = MISSING_SPS if kind == "sps" else MISSING_PPS
    return AnalysisIssue(
        severity=Severity.ERROR,
        code=code,
        message_zh=f"引用了不存在的 {kind.upper()} id={ps_id}",
        nal_index=nal_index,
        byte_offset=byte_offset,
    )
