"""全流统计。由 FrameIndexEntry 序列聚合而成（FR-032–034）。"""

from __future__ import annotations

from fractions import Fraction

from pydantic import BaseModel, Field

from video_analyzer.models.enums import FrameType, SourceKind


class GopSummary(BaseModel):
    """GOP 结构摘要。"""

    model_config = {"frozen": True}

    gop_count: int = Field(ge=0)
    gop_lengths: tuple[int, ...] = ()
    min_gop_length: int | None = None
    max_gop_length: int | None = None
    avg_gop_length: float | None = None
    is_closed_gop: bool | None = None
    max_consecutive_b: int | None = None


class StreamStatistics(BaseModel):
    """全流统计指标。

    ``peak_bitrate_bps`` 在帧率不可得时为 None —— 无帧率就无法定义
    「每秒」，不猜（章程 I.1）。
    """

    model_config = {"frozen": True}

    frame_count: int = Field(ge=0)
    frame_type_counts: dict[str, int] = Field(default_factory=dict)
    frame_sizes: tuple[int, ...] = ()
    qp_series: tuple[float | None, ...] = ()

    avg_bitrate_bps: float | None = None
    peak_bitrate_bps: float | None = None
    avg_frame_size_bytes: float | None = None
    max_frame_size_bytes: int | None = None

    avg_qp: float | None = None
    min_qp: int | None = None
    max_qp: int | None = None

    frame_rate: Fraction | None = None
    gop_summary: GopSummary = Field(default_factory=lambda: GopSummary(gop_count=0))
    source: SourceKind = SourceKind.DERIVED

    def type_ratio(self) -> dict[str, float]:
        if not self.frame_count:
            return {}
        return {k: v / self.frame_count for k, v in self.frame_type_counts.items()}

    def largest_frames(self, n: int = 5) -> list[tuple[int, int]]:
        """最大的 n 帧 (解码序号, 字节数) —— 定位问题帧的入口。"""
        pairs = list(enumerate(self.frame_sizes))
        pairs.sort(key=lambda p: p[1], reverse=True)
        return pairs[:n]


def frame_type_key(ft: FrameType) -> str:
    return ft.value
