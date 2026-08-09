"""VTMBMS 文本格式解析（v0.4 P6）。

样本行取自 `vendor/vtm/DecoderApp` 对 `tests/fixtures/vvc_ibc_off.266`
的实际输出，以及 `dtrace_blockstatistics.cpp` 的 format 串 ——
不是照 spec 猜的形状。
"""

from __future__ import annotations

import pytest

from video_analyzer.adapters.vtm.vtmbms import (
    MAGIC,
    VtmbmsError,
    complete_pocs,
    group_by_block,
    parse_data_line,
    parse_file,
    parse_header,
)

HEADER = [
    MAGIC,
    "# Sequence size: [320x 240]",
    "# Block Statistic Type: PredMode; Integer; [0, 4]",
    "# Block Statistic Type: Depth; Integer; [0, 7]",
    "# Block Statistic Type: QP; Integer; [0, 51]",
    "# Block Statistic Type: SkipFlag; Flag",
    "# Block Statistic Type: MVL0; Vector; Scale: 4",
    "# Block Statistic Type: MotionBufL0; Vector; Scale: 16",
    "# Block Statistic Type: AffineMVL0; AffineTFVectors; Scale: 4",
    "# Block Statistic Type: GeoPartitioning; Line; ",
    "# Block Statistic Type: GeoMVL0; VectorPolygon; Scale: 4",
]


# ------------------------------------------------------------------ 头部


def test_header_parses_size_and_types():
    h = parse_header(HEADER)
    assert (h.width, h.height) == (320, 240)
    assert len(h.types) == 9


def test_type_ids_assigned_in_declaration_order():
    """类型 ID 不在文件里，按声明顺序分配（YUView 参照的要点 1）。"""
    h = parse_header(HEADER)
    assert [t.type_id for t in h.types] == list(range(9))
    assert h.by_name("PredMode").type_id == 0
    assert h.by_name("Depth").type_id == 1


def test_affine_not_misread_as_vector():
    """`AffineTFVectors` 含 "Vector"，必须先判长的（YUView 参照的要点 2）。"""
    h = parse_header(HEADER)
    assert h.by_name("AffineMVL0").kind == "affine"
    assert h.by_name("GeoMVL0").kind == "vector_polygon"
    assert h.by_name("MVL0").kind == "vector"


def test_scale_and_range_captured():
    h = parse_header(HEADER)
    assert h.by_name("MVL0").scale == 4
    assert h.by_name("MotionBufL0").scale == 16
    assert h.by_name("QP").value_range == (0, 51)
    assert h.by_name("SkipFlag").kind == "flag"


def test_missing_magic_rejected():
    with pytest.raises(VtmbmsError, match="VTMBMS"):
        parse_header(["# Sequence size: [320x 240]"])


def test_missing_size_rejected():
    with pytest.raises(VtmbmsError, match="Sequence size"):
        parse_header([MAGIC, "# Block Statistic Type: QP; Integer; [0, 51]"])


# ---------------------------------------------------------------- 数据行


def test_scalar_line():
    s = parse_data_line("BlockStat: POC 7 @(   0,   0) [ 4x 4] Depth=4")
    assert (s.poc, s.x, s.y, s.width, s.height) == (7, 0, 0, 4, 4)
    assert s.name == "Depth"
    assert s.scalar == 4


def test_negative_scalar():
    """ChromaQPAdj 的范围是 [-10, 10] —— 负值必须解出来。"""
    s = parse_data_line("BlockStat: POC 3 @(  16,  32) [ 8x 8] ChromaQPAdj=-3")
    assert s.scalar == -3


def test_vector_line():
    s = parse_data_line("BlockStat: POC 3 @(  16,   0) [16x16] MVL0={ -12,   8}")
    assert s.vector == (-12, 8)
    assert s.scalar is None


def test_line_value_has_four_numbers():
    """GeoPartitioning 是 `{x0,y0,x1,y1}` —— 不能误判成 Vector。"""
    s = parse_data_line(
        "BlockStat: POC 5 @(  32,  32) [16x16] GeoPartitioning={   0,   8,  16,   8}"
    )
    assert s.line == (0, 8, 16, 8)
    assert s.vector is None


def test_affine_value_has_six_numbers():
    s = parse_data_line(
        "BlockStat: POC 5 @(  32,  32) [16x16] "
        "AffineMVL0={   1,   2,   3,   4,   5,   6}"
    )
    assert s.affine == ((1, 2), (3, 4), (5, 6))
    assert s.vector is None


def test_polygon_position_form():
    """多边形的**位置**是角点列表，不是 `@(x,y) [WxH]`。"""
    s = parse_data_line(
        "BlockStat: POC 5 @[(0, 0)--(16, 0)--(16, 8)--] GeoMVL0={   4,  -4}"
    )
    assert s.polygon == ((0, 0), (16, 0), (16, 8))
    assert s.vector == (4, -4)
    # 位置退化为角点的包围盒
    assert (s.x, s.y, s.width, s.height) == (0, 0, 16, 8)


def test_non_data_line_returns_none():
    assert parse_data_line("# Sequence size: [320x 240]") is None
    assert parse_data_line("") is None


def test_unknown_value_form_keeps_position_without_guessing():
    """章程 I.1：不猜数值。"""
    s = parse_data_line("BlockStat: POC 1 @(   0,   0) [ 4x 4] Weird=abc")
    assert s is not None
    assert s.scalar is None and s.vector is None


# ------------------------------------------------------------ 块的切分


def _stats(lines):
    return [s for s in (parse_data_line(x) for x in lines) if s is not None]


def test_grouping_splits_on_repeated_anchor():
    """同名项再次出现即新块 —— 靠行序而非坐标。"""
    recs = group_by_block(_stats([
        "BlockStat: POC 0 @(   0,   0) [ 8x 8] Depth=3",
        "BlockStat: POC 0 @(   0,   0) [ 8x 8] QP=30",
        "BlockStat: POC 0 @(   8,   0) [ 8x 8] Depth=3",
        "BlockStat: POC 0 @(   8,   0) [ 8x 8] QP=31",
    ]))
    assert len(recs) == 2
    assert recs[0].values == {"Depth": 3, "QP": 30}
    assert recs[1].x == 8 and recs[1].values["QP"] == 31


def test_identical_geometry_luma_and_chroma_stay_separate():
    """**回归**：色度树写的是亮度坐标，双树帧里两棵树几何可能全同。

    按坐标聚合会把两者混成一条（实测单帧 302 处冲突）。
    """
    recs = group_by_block(_stats([
        "BlockStat: POC 7 @(   0,   0) [ 8x 8] Depth=3",
        "BlockStat: POC 7 @(   0,   0) [ 8x 8] QP=29",
        "BlockStat: POC 7 @(   0,   0) [ 8x 8] PredMode=1",
        "BlockStat: POC 7 @(   0,   0) [ 8x 8] Depth_Chroma=3",
        "BlockStat: POC 7 @(   0,   0) [ 8x 8] QP_Chroma=29",
    ]))
    assert len(recs) == 2
    luma, chroma = recs
    assert not luma.is_chroma_tree and chroma.is_chroma_tree
    assert "Depth_Chroma" not in luma.values
    assert "PredMode" not in chroma.values


def test_luma_anchor_taken_from_first_line_not_hardcoded():
    """`_ALL` 通道先写 PredMode，`_CODED` 先写 Depth —— 不硬编码。"""
    recs = group_by_block(_stats([
        "BlockStat: POC 0 @(   0,   0) [ 8x 8] PredMode=1",
        "BlockStat: POC 0 @(   0,   0) [ 8x 8] Depth=3",
        "BlockStat: POC 0 @(   8,   0) [ 8x 8] PredMode=0",
        "BlockStat: POC 0 @(   8,   0) [ 8x 8] Depth=3",
    ]))
    assert len(recs) == 2
    assert all("Depth" in r.values for r in recs)


def test_zero_size_anchor_recovers_position_from_later_lines():
    """局部双树的色度 CU：亮度区域无效故 `cu.lwidth()`=0。

    **不丢弃** —— 那是真实存在的编码块（章程 I.1）。
    """
    recs = group_by_block(_stats([
        "BlockStat: POC 3 @(   0,   0) [ 0x 0] Depth=3",
        "BlockStat: POC 3 @(   0,   0) [ 0x 0] QP=38",
        "BlockStat: POC 3 @( 232,  40) [ 8x 8] Cbf_Cb=0",
    ]))
    assert len(recs) == 1
    r = recs[0]
    assert (r.x, r.y, r.width, r.height) == (232, 40, 8, 8)
    assert not r.degenerate
    assert r.values["QP"] == 38


def test_empty_input():
    assert group_by_block([]) == []


# ------------------------------------------------------------ 截断判定


def test_complete_pocs_excludes_last():
    """截断只可能发生在最后一个 POC（写出是顺序的）。"""
    assert complete_pocs({7: [], 3: [], 1: []}) == {7, 3}
    assert complete_pocs({7: []}) == set()
    assert complete_pocs({}) == set()


# -------------------------------------------------------------- 整文件


def test_parse_file_preserves_line_order(tmp_path):
    """行序是块切分的依据，parse_file 不得打乱。"""
    p = tmp_path / "s.txt"
    p.write_text("\n".join(HEADER + [
        "BlockStat: POC 7 @(   0,   0) [ 8x 8] Depth=3",
        "BlockStat: POC 7 @(   0,   0) [ 8x 8] QP=29",
        "BlockStat: POC 3 @(   0,   0) [ 8x 8] Depth=2",
    ]) + "\n")
    header, by_poc = parse_file(p)
    assert (header.width, header.height) == (320, 240)
    assert list(by_poc) == [7, 3]  # 解码顺序，非升序
    assert [s.name for s in by_poc[7]] == ["Depth", "QP"]


def test_parse_file_rejects_non_vtmbms(tmp_path):
    p = tmp_path / "bad.txt"
    p.write_text("hello\n")
    with pytest.raises(VtmbmsError):
        parse_file(p)


def test_parse_file_tolerates_truncated_tail(tmp_path):
    """VTM 崩溃时输出会截在半行 —— 前面的帧仍有价值（章程 I.2）。"""
    p = tmp_path / "trunc.txt"
    p.write_text("\n".join(HEADER + [
        "BlockStat: POC 7 @(   0,   0) [ 8x 8] Depth=3",
        "BlockStat: POC 7 @(   0,   0) [ 8x 8] Q",
    ]))
    _header, by_poc = parse_file(p)
    assert len(by_poc[7]) == 1
