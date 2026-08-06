"""全流统计（T100、FR-032–034）。

纯粹由 FrameIndexEntry 序列聚合 —— 不需要解码，故索引一完成就可用。
"""

from __future__ import annotations

from fractions import Fraction

from video_analyzer.core.index_builder import StreamIndex
from video_analyzer.models.enums import FrameType, SourceKind
from video_analyzer.models.stats import GopSummary, StreamStatistics


def compute_statistics(
    index: StreamIndex, *, frame_rate: Fraction | None = None
) -> StreamStatistics:
    """聚合全流统计指标。

    :param frame_rate: 帧率。**不可得时码率类指标为 None** ——
        没有帧率就无法定义「每秒」，不猜（章程 I.1）。
    """
    entries = index.entries
    if not entries:
        return StreamStatistics(frame_count=0, gop_summary=GopSummary(gop_count=0))

    sizes = tuple(e.size_bytes for e in entries)
    qps = tuple(e.slice_qp for e in entries)
    valid_qps = [q for q in qps if q is not None]

    type_counts: dict[str, int] = {}
    for e in entries:
        key = e.frame_type.value
        type_counts[key] = type_counts.get(key, 0) + 1

    avg_bitrate = peak_bitrate = None
    if frame_rate and frame_rate > 0:
        fps = float(frame_rate)
        duration = len(entries) / fps
        if duration > 0:
            avg_bitrate = sum(sizes) * 8 / duration
        peak_bitrate = _peak_bitrate(sizes, fps)

    return StreamStatistics(
        frame_count=len(entries),
        frame_type_counts=type_counts,
        frame_sizes=sizes,
        qp_series=qps,
        avg_bitrate_bps=avg_bitrate,
        peak_bitrate_bps=peak_bitrate,
        avg_frame_size_bytes=sum(sizes) / len(sizes),
        max_frame_size_bytes=max(sizes),
        avg_qp=sum(valid_qps) / len(valid_qps) if valid_qps else None,
        min_qp=int(min(valid_qps)) if valid_qps else None,
        max_qp=int(max(valid_qps)) if valid_qps else None,
        frame_rate=frame_rate,
        gop_summary=_gop_summary(index),
        source=SourceKind.DERIVED,
    )


def _peak_bitrate(sizes: tuple[int, ...], fps: float) -> float | None:
    """1 秒滑窗峰值码率。"""
    window = max(1, int(round(fps)))
    if len(sizes) < window:
        return sum(sizes) * 8 / (len(sizes) / fps) if sizes else None
    best = 0
    running = sum(sizes[:window])
    best = running
    for i in range(window, len(sizes)):
        running += sizes[i] - sizes[i - window]
        best = max(best, running)
    return best * 8.0


def _gop_summary(index: StreamIndex) -> GopSummary:
    """GOP 结构摘要（FR-034）。"""
    entries = index.entries
    idrs = list(index.idr_positions)
    if not idrs:
        # 无 IDR：整条流算一个 GOP
        return GopSummary(
            gop_count=1 if entries else 0,
            gop_lengths=(len(entries),) if entries else (),
            min_gop_length=len(entries) or None,
            max_gop_length=len(entries) or None,
            avg_gop_length=float(len(entries)) if entries else None,
            is_closed_gop=None,
            max_consecutive_b=_max_consecutive_b(entries),
        )

    bounds = idrs + [len(entries)]
    lengths = tuple(bounds[i + 1] - bounds[i] for i in range(len(idrs)))

    return GopSummary(
        gop_count=len(lengths),
        gop_lengths=lengths,
        min_gop_length=min(lengths),
        max_gop_length=max(lengths),
        avg_gop_length=sum(lengths) / len(lengths),
        is_closed_gop=_is_closed_gop(index),
        max_consecutive_b=_max_consecutive_b(entries),
    )


def _max_consecutive_b(entries) -> int | None:
    if not entries:
        return None
    best = run = 0
    for e in entries:
        if e.frame_type is FrameType.B:
            run += 1
            best = max(best, run)
        else:
            run = 0
    return best


def _is_closed_gop(index: StreamIndex) -> bool | None:
    """闭合 GOP 判定：每个 GOP 内的帧显示顺序不跨越 GOP 边界。

    近似判据 —— 严格判定需要检查 B 帧的实际参考关系，
    v0.1 用「显示顺序是否落在本 GOP 区间内」代替。
    返回 None 表示信息不足（显示顺序缺失）。
    """
    entries = index.entries
    if any(e.display_order is None for e in entries):
        return None
    idrs = list(index.idr_positions)
    if not idrs:
        return None
    bounds = idrs + [len(entries)]
    for i in range(len(idrs)):
        start, end = bounds[i], bounds[i + 1]
        segment = entries[start:end]
        displays = [e.display_order for e in segment]
        if min(displays) < start or max(displays) >= end:
            return False
    return True
