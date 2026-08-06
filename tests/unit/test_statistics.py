"""全流统计（T106、FR-032–034）。

已知答案断言 —— 手算的期望值，实现改错了测试才会失败。
"""

from __future__ import annotations

from fractions import Fraction

import pytest

from video_analyzer.core.index_builder import StreamIndex
from video_analyzer.core.statistics import compute_statistics
from video_analyzer.models.enums import FrameType
from video_analyzer.models.frame import FrameIndexEntry


def _entry(i: int, ft: FrameType, size: int, *, idr=False, qp=None, disp=None):
    return FrameIndexEntry(
        decode_order=i,
        display_order=i if disp is None else disp,
        poc=i * 2,
        frame_type=ft,
        is_idr=idr,
        byte_offset=i * 1000,
        size_bytes=size,
        slice_qp=qp,
    )


def _index(entries) -> StreamIndex:
    return StreamIndex(entries=tuple(entries))


# ------------------------------------------------------------ 基本聚合


def test_empty_index():
    stats = compute_statistics(_index([]))
    assert stats.frame_count == 0
    assert stats.gop_summary.gop_count == 0
    assert stats.avg_bitrate_bps is None


def test_frame_type_counts():
    entries = [
        _entry(0, FrameType.I, 9000, idr=True),
        _entry(1, FrameType.P, 3000),
        _entry(2, FrameType.B, 1000),
        _entry(3, FrameType.B, 1000),
    ]
    stats = compute_statistics(_index(entries))
    assert stats.frame_type_counts == {"I": 1, "P": 1, "B": 2}
    assert stats.type_ratio() == {"I": 0.25, "P": 0.25, "B": 0.5}


def test_frame_size_aggregates():
    entries = [_entry(i, FrameType.P, s) for i, s in enumerate([100, 200, 300])]
    stats = compute_statistics(_index(entries))
    assert stats.avg_frame_size_bytes == pytest.approx(200.0)
    assert stats.max_frame_size_bytes == 300
    assert stats.frame_sizes == (100, 200, 300)


def test_qp_aggregates():
    entries = [
        _entry(0, FrameType.I, 100, qp=20.0),
        _entry(1, FrameType.P, 100, qp=30.0),
        _entry(2, FrameType.B, 100, qp=40.0),
    ]
    stats = compute_statistics(_index(entries))
    assert stats.avg_qp == pytest.approx(30.0)
    assert stats.min_qp == 20
    assert stats.max_qp == 40


def test_qp_none_when_all_missing():
    """轻量索引下 QP 全缺 —— 统计值必须为 None 而非 0（章程 I.1）。"""
    entries = [_entry(i, FrameType.P, 100) for i in range(3)]
    stats = compute_statistics(_index(entries))
    assert stats.avg_qp is None
    assert stats.min_qp is None
    assert stats.max_qp is None


def test_partial_qp_uses_available_only():
    entries = [
        _entry(0, FrameType.I, 100, qp=24.0),
        _entry(1, FrameType.P, 100),
        _entry(2, FrameType.B, 100, qp=26.0),
    ]
    stats = compute_statistics(_index(entries))
    assert stats.avg_qp == pytest.approx(25.0)


# ------------------------------------------------------------ 码率


def test_bitrate_none_without_frame_rate():
    """无帧率无法定义「每秒」—— 不猜（章程 I.1）。"""
    entries = [_entry(i, FrameType.P, 1000) for i in range(25)]
    stats = compute_statistics(_index(entries), frame_rate=None)
    assert stats.avg_bitrate_bps is None
    assert stats.peak_bitrate_bps is None


def test_avg_bitrate_known_value():
    """25 帧 × 1000 B，25fps → 1 秒 → 25000 B = 200000 bps。"""
    entries = [_entry(i, FrameType.P, 1000) for i in range(25)]
    stats = compute_statistics(_index(entries), frame_rate=Fraction(25, 1))
    assert stats.avg_bitrate_bps == pytest.approx(200_000.0)


def test_peak_bitrate_uses_one_second_window():
    """峰值取 1 秒滑窗最大值。

    50 帧 25fps：前 25 帧各 1000 B，后 25 帧各 2000 B。
    峰值窗口应是后 25 帧 → 50000 B × 8 = 400000 bps。
    """
    entries = [_entry(i, FrameType.P, 1000) for i in range(25)]
    entries += [_entry(25 + i, FrameType.P, 2000) for i in range(25)]
    stats = compute_statistics(_index(entries), frame_rate=Fraction(25, 1))
    assert stats.peak_bitrate_bps == pytest.approx(400_000.0)
    assert stats.peak_bitrate_bps > stats.avg_bitrate_bps


def test_peak_bitrate_shorter_than_window():
    """帧数少于一秒 —— 仍应给出估算而非 None。"""
    entries = [_entry(i, FrameType.P, 1000) for i in range(5)]
    stats = compute_statistics(_index(entries), frame_rate=Fraction(25, 1))
    assert stats.peak_bitrate_bps is not None


# ------------------------------------------------------------ GOP


def test_gop_summary_uniform():
    entries = []
    for gop in range(4):
        entries.append(_entry(gop * 15, FrameType.I, 9000, idr=True))
        for i in range(1, 15):
            entries.append(_entry(gop * 15 + i, FrameType.P, 3000))
    stats = compute_statistics(_index(entries))
    g = stats.gop_summary
    assert g.gop_count == 4
    assert g.gop_lengths == (15, 15, 15, 15)
    assert g.min_gop_length == 15
    assert g.max_gop_length == 15
    assert g.avg_gop_length == pytest.approx(15.0)


def test_gop_summary_varying_lengths():
    entries = [
        _entry(0, FrameType.I, 9000, idr=True),
        _entry(1, FrameType.P, 100),
        _entry(2, FrameType.I, 9000, idr=True),
        _entry(3, FrameType.P, 100),
        _entry(4, FrameType.P, 100),
        _entry(5, FrameType.P, 100),
    ]
    g = compute_statistics(_index(entries)).gop_summary
    assert g.gop_lengths == (2, 4)
    assert g.min_gop_length == 2
    assert g.max_gop_length == 4
    assert g.avg_gop_length == pytest.approx(3.0)


def test_no_idr_treated_as_single_gop():
    entries = [_entry(i, FrameType.P, 100) for i in range(5)]
    g = compute_statistics(_index(entries)).gop_summary
    assert g.gop_count == 1
    assert g.gop_lengths == (5,)


def test_max_consecutive_b():
    entries = [
        _entry(0, FrameType.I, 100, idr=True),
        _entry(1, FrameType.B, 100),
        _entry(2, FrameType.B, 100),
        _entry(3, FrameType.B, 100),
        _entry(4, FrameType.P, 100),
        _entry(5, FrameType.B, 100),
    ]
    assert compute_statistics(_index(entries)).gop_summary.max_consecutive_b == 3


def test_closed_gop_detection():
    """闭合 GOP：每段的显示顺序不跨越段边界。"""
    entries = [
        _entry(0, FrameType.I, 100, idr=True, disp=0),
        _entry(1, FrameType.P, 100, disp=1),
        _entry(2, FrameType.I, 100, idr=True, disp=2),
        _entry(3, FrameType.P, 100, disp=3),
    ]
    assert compute_statistics(_index(entries)).gop_summary.is_closed_gop is True


def test_open_gop_detection():
    """第二段的某帧显示在第一段范围内 → 开放 GOP。"""
    entries = [
        _entry(0, FrameType.I, 100, idr=True, disp=0),
        _entry(1, FrameType.P, 100, disp=2),
        _entry(2, FrameType.I, 100, idr=True, disp=3),
        _entry(3, FrameType.B, 100, disp=1),
    ]
    assert compute_statistics(_index(entries)).gop_summary.is_closed_gop is False


def test_closed_gop_none_when_display_order_missing():
    entries = [
        _entry(0, FrameType.I, 100, idr=True, disp=None),
        _entry(1, FrameType.P, 100, disp=None),
    ]
    entries = [e.model_copy(update={"display_order": None}) for e in entries]
    assert compute_statistics(_index(entries)).gop_summary.is_closed_gop is None


def test_largest_frames():
    entries = [_entry(i, FrameType.P, s) for i, s in enumerate([100, 900, 300, 500])]
    stats = compute_statistics(_index(entries))
    assert stats.largest_frames(2) == [(1, 900), (3, 500)]


# --------------------------------------------------- 真实码流


def test_real_stream_statistics(fixture_path):
    import tempfile
    from pathlib import Path

    from video_analyzer.core.index_builder import build_index
    from video_analyzer.demux.ffmpeg_demux import extract_es, open_source
    from video_analyzer.demux.probe import select_track

    src = open_source(fixture_path("basic.mp4"))
    track = select_track(src)
    es = extract_es(src, track, out_path=Path(tempfile.mkdtemp()) / "e.h264")
    index = build_index(es)
    stats = compute_statistics(index, frame_rate=track.frame_rate)

    assert stats.frame_count == 60
    assert stats.gop_summary.gop_count == 4
    assert stats.gop_summary.gop_lengths == (15, 15, 15, 15)
    assert stats.gop_summary.is_closed_gop is True
    assert stats.avg_bitrate_bps is not None
    assert stats.avg_qp is not None
    assert sum(stats.frame_type_counts.values()) == 60
