"""POC 计算与显示顺序（T068、FR-022）。

重点是 IDR 分段：POC 在 IDR 处重置回 0，全局排序会让不同 GOP
的帧交错。这个 bug 在真实素材上表现为「缩略图条顺序错乱」。
"""

from __future__ import annotations

from video_analyzer.core.poc import assign_display_order


def test_single_gop_sorts_by_poc():
    pocs = [0, 8, 4, 2, 6]
    idr = [True, False, False, False, False]
    assert assign_display_order(pocs, idr) == [0, 4, 2, 1, 3]


def test_multi_gop_segments_do_not_interleave():
    """**关键测试**：两个 GOP 各自 POC 从 0 开始，不能交错排序。

    若全局排序，第二个 GOP 的 poc=0 会排到第一个 GOP 的 poc=2 之前，
    显示顺序变成 0,2,4,1,3,5 之类的错乱结果。
    """
    pocs = [0, 4, 2, 0, 4, 2]
    idr = [True, False, False, True, False, False]
    result = assign_display_order(pocs, idr)
    assert result == [0, 2, 1, 3, 5, 4]
    # 第一段的显示序号必须全部小于第二段
    assert max(result[:3]) < min(result[3:])


def test_display_order_is_contiguous():
    pocs = [0, 8, 4, 2, 6, 0, 8, 4, 2, 6]
    idr = [True] + [False] * 4 + [True] + [False] * 4
    result = assign_display_order(pocs, idr)
    assert sorted(result) == list(range(10))


def test_missing_poc_stays_none():
    """POC 算不出的帧显示顺序为 None —— 不猜（章程 I.1）。"""
    pocs = [0, None, 4, 2]
    idr = [True, False, False, False]
    result = assign_display_order(pocs, idr)
    assert result[1] is None
    assert None not in [result[0], result[2], result[3]]


def test_equal_poc_stable_by_decode_order():
    pocs = [0, 2, 2, 4]
    idr = [True, False, False, False]
    result = assign_display_order(pocs, idr)
    assert result[1] < result[2], "相同 POC 应按解码顺序稳定排序"


def test_no_idr_flags_falls_back_to_global_sort():
    pocs = [0, 4, 2]
    assert assign_display_order(pocs) == [0, 2, 1]


def test_all_none_returns_all_none():
    assert assign_display_order([None, None]) == [None, None]


def test_empty():
    assert assign_display_order([]) == []


def test_three_gops():
    pocs = [0, 2, 0, 2, 0, 2]
    idr = [True, False, True, False, True, False]
    result = assign_display_order(pocs, idr)
    assert result == [0, 1, 2, 3, 4, 5]


def test_poc_type2_style_monotonic():
    """POC type 2：解码顺序即显示顺序（无 B 帧重排）。"""
    pocs = [0, 2, 4, 6, 8]
    idr = [True, False, False, False, False]
    assert assign_display_order(pocs, idr) == [0, 1, 2, 3, 4]


# ------------------------------------------- 真实码流的端到端验证


def test_real_stream_display_order_contiguous(fixture_path):
    """basic.h264 有 4 个 GOP，显示顺序须为 0..59 且 IDR 落在 GOP 边界。"""
    import tempfile
    from pathlib import Path

    from video_analyzer.core.index_builder import build_index
    from video_analyzer.demux.ffmpeg_demux import extract_es, open_source
    from video_analyzer.demux.probe import select_track

    src = open_source(fixture_path("basic.h264"))
    es = extract_es(
        src, select_track(src), out_path=Path(tempfile.mkdtemp()) / "e.h264"
    )
    index = build_index(es)

    disp = [e.display_order for e in index.entries]
    assert sorted(disp) == list(range(index.frame_count))

    idr_display = sorted(e.display_order for e in index.entries if e.is_idr)
    assert idr_display == [0, 15, 30, 45], f"IDR 显示位置异常：{idr_display}"


def test_real_stream_poc_monotonic_within_gop(fixture_path):
    """按显示顺序排列时，同 GOP 内 POC 必须单调递增。"""
    import tempfile
    from pathlib import Path

    from video_analyzer.core.frame_locator import gop_of
    from video_analyzer.core.index_builder import build_index
    from video_analyzer.demux.ffmpeg_demux import extract_es, open_source
    from video_analyzer.demux.probe import select_track

    src = open_source(fixture_path("basic.h264"))
    es = extract_es(
        src, select_track(src), out_path=Path(tempfile.mkdtemp()) / "e.h264"
    )
    index = build_index(es)

    by_display = sorted(index.entries, key=lambda e: e.display_order)
    for i in range(1, len(by_display)):
        prev, cur = by_display[i - 1], by_display[i]
        if gop_of(index, prev.decode_order) == gop_of(index, cur.decode_order):
            assert cur.poc > prev.poc, (
                f"同 GOP 内 POC 未单调：显示序 {prev.display_order}(poc={prev.poc}) "
                f"→ {cur.display_order}(poc={cur.poc})"
            )
