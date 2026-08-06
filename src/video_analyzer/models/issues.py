"""结构化问题上报。

任何层产生的问题都归一到 ``AnalysisIssue``：语法解析失败、容器不连续、
解码错误、外部工具缺失。**每个 issue 必须能定位**（帧号/NAL 序号/比特偏移
至少有一项），否则用户无法据此排查（FR-011）。
"""

from __future__ import annotations

from pydantic import BaseModel, Field, model_validator

from video_analyzer.models.enums import Severity, SourceKind


class AnalysisIssue(BaseModel):
    """一条结构化问题。"""

    model_config = {"frozen": True}

    severity: Severity
    code: str = Field(pattern=r"^[A-Z0-9_]+$", description="稳定错误码，如 NAL_TRUNCATED")
    message_zh: str = Field(min_length=1)

    frame_number: int | None = None
    nal_index: int | None = None
    bit_offset: int | None = None
    byte_offset: int | None = None

    source: SourceKind = SourceKind.INTERNAL

    @model_validator(mode="after")
    def _require_locator(self) -> "AnalysisIssue":
        """至少要有一个定位信息。

        例外：工具缺失类问题（TOOL_ 前缀）本质上不属于码流某处。
        """
        if self.code.startswith("TOOL_") or self.code.startswith("INPUT_"):
            return self
        if all(
            v is None
            for v in (self.frame_number, self.nal_index, self.bit_offset, self.byte_offset)
        ):
            raise ValueError(
                f"issue {self.code} 缺少定位信息："
                "frame_number/nal_index/bit_offset/byte_offset 至少填一项"
            )
        return self

    @property
    def is_blocking(self) -> bool:
        return self.severity in (Severity.ERROR, Severity.CRITICAL)

    def location_zh(self) -> str:
        """人读的位置描述，供 CLI 表格与 UI 列表使用。"""
        parts = []
        if self.frame_number is not None:
            parts.append(f"帧 {self.frame_number}")
        if self.nal_index is not None:
            parts.append(f"NAL #{self.nal_index}")
        if self.byte_offset is not None:
            parts.append(f"字节 {self.byte_offset}")
        elif self.bit_offset is not None:
            parts.append(f"比特 {self.bit_offset}")
        return " / ".join(parts) if parts else "-"


def count_by_severity(issues: list[AnalysisIssue]) -> dict[str, int]:
    counts = {s.value: 0 for s in Severity}
    for issue in issues:
        counts[issue.severity.value] += 1
    return counts


def max_severity(issues: list[AnalysisIssue]) -> Severity | None:
    order = [Severity.INFO, Severity.WARNING, Severity.ERROR, Severity.CRITICAL]
    present = [i.severity for i in issues]
    for sev in reversed(order):
        if sev in present:
            return sev
    return None
