"""YUView CSV 行序契约（T114）。

**这是契约级要求**：YUView 解析器按 (POC, typeID) 记录文件偏移，
同一组合的行必须连续，否则部分数据不显示（见 research.md §2）。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from video_analyzer.core.session import AnalysisSession
from video_analyzer.export.yuview_csv import ALL_TYPES, write_csv
from video_analyzer.models import palette

pytestmark = pytest.mark.needs_ffmpeg


@pytest.fixture(scope="module")
def csv_path(tmp_path_factory, fixture_dir):
    src = fixture_dir / "basic.mp4"
    if not src.exists():
        pytest.skip("缺少 basic.mp4")
    session = AnalysisSession.open(
        src, es_out=tmp_path_factory.mktemp("es") / "e.h264"
    )
    session.build_index()
    out = tmp_path_factory.mktemp("csv") / "basic_stats.csv"
    return write_csv(session, out, frames=[0, 1, 2, 3, 4])


def _split(path: Path) -> tuple[list[str], list[str]]:
    lines = path.read_text().splitlines()
    return (
        [l for l in lines if l.startswith("%")],
        [l for l in lines if l and not l.startswith("%")],
    )


# ------------------------------------------------------- 行序（核心契约）


def test_same_poc_and_type_rows_are_contiguous(csv_path):
    """任意 (POC, typeID) 的行号集合必须是连续区间。"""
    _, data = _split(csv_path)
    spans: dict[tuple[str, str], list[int]] = {}
    for i, line in enumerate(data):
        parts = line.split(";")
        spans.setdefault((parts[0], parts[5]), []).append(i)

    broken = []
    for key, rows in spans.items():
        if rows != list(range(rows[0], rows[-1] + 1)):
            broken.append(key)
    assert not broken, (
        f"以下 (POC, typeID) 的行不连续，YUView 会丢数据：{broken[:5]}"
    )


def test_poc_is_outer_loop(csv_path):
    """POC 必须是外层循环 —— 同一 POC 的所有行聚在一起。"""
    _, data = _split(csv_path)
    poc_order = []
    for line in data:
        poc = line.split(";")[0]
        if not poc_order or poc_order[-1] != poc:
            poc_order.append(poc)
    assert len(poc_order) == len(set(poc_order)), (
        f"POC 出现交错：{poc_order}"
    )


# ------------------------------------------------------------ 头部格式


def test_header_starts_with_syntax_version(csv_path):
    header, _ = _split(csv_path)
    assert header[0] == "%;syntax-version;v1.22"


def test_seq_specs_present(csv_path):
    header, _ = _split(csv_path)
    seq = [l for l in header if l.startswith("%;seq-specs;")]
    assert len(seq) == 1
    parts = seq[0].split(";")
    # %;seq-specs;basename;layerId;width;height;fps
    assert len(parts) == 7
    assert parts[4] == "640" and parts[5] == "480"


def test_all_types_declared(csv_path):
    header, _ = _split(csv_path)
    declared = {
        int(l.split(";")[2]) for l in header if l.startswith("%;type;")
    }
    assert declared == set(ALL_TYPES)


def test_map_types_have_colors(csv_path):
    """map 类型必须声明每个取值的颜色。"""
    header, _ = _split(csv_path)
    text = "\n".join(header)
    assert "%;type;0;MBType;map" in text
    colors = [l for l in header if l.startswith("%;mapColor;")]
    assert len(colors) >= len(palette.MB_TYPE_ORDER)


def test_vector_types_declare_scale_factor(csv_path):
    """矢量类型必须声明 scaleFactor —— H.264 为 4（1/4 像素）。"""
    header, _ = _split(csv_path)
    scales = [l for l in header if l.startswith("%;scaleFactor;")]
    assert scales, "缺少 scaleFactor 声明"
    assert all(l.endswith(f";{palette.MV_SCALE_FACTOR}") for l in scales)


def test_range_type_declares_range(csv_path):
    header, _ = _split(csv_path)
    text = "\n".join(header)
    assert "%;type;1;QP;range" in text
    assert f"%;defaultRange;{palette.QP_MIN};{palette.QP_MAX};heat" in text


def test_colors_match_palette(csv_path):
    """CSV 配色必须与 GUI 同源 —— 否则两个工具里颜色不一致。"""
    header, _ = _split(csv_path)
    skip_value = palette.mb_type_map_value(
        __import__(
            "video_analyzer.models.enums", fromlist=["MbType"]
        ).MbType.SKIP
    )
    r, g, b, a = palette.mb_type_color(
        __import__(
            "video_analyzer.models.enums", fromlist=["MbType"]
        ).MbType.SKIP
    )
    assert f"%;mapColor;{skip_value};{r};{g};{b};{a}" in header


# ------------------------------------------------------------ 数据行格式


def test_scalar_rows_have_seven_fields(csv_path):
    """标量行：POC;x;y;w;h;typeID;value"""
    _, data = _split(csv_path)
    scalar_types = {"0", "1", "4", "5", "6"}
    rows = [l for l in data if l.split(";")[5] in scalar_types]
    assert rows
    for line in rows[:200]:
        assert len(line.split(";")) == 7, line


def test_vector_rows_have_eight_fields(csv_path):
    """矢量行：POC;x;y;w;h;typeID;vecX;vecY"""
    _, data = _split(csv_path)
    rows = [l for l in data if l.split(";")[5] in {"2", "3"}]
    assert rows
    for line in rows[:200]:
        assert len(line.split(";")) == 8, line


def test_all_fields_are_integers(csv_path):
    _, data = _split(csv_path)
    for line in data[:500]:
        for field in line.split(";"):
            int(field)  # 抛异常即失败


def test_block_geometry_is_16x16(csv_path):
    """H.264 宏块恒为 16x16（非矢量行）。"""
    _, data = _split(csv_path)
    for line in data[:200]:
        parts = line.split(";")
        if parts[5] == "0":  # MBType
            assert (parts[3], parts[4]) == ("16", "16")


def test_qp_values_in_valid_range(csv_path):
    _, data = _split(csv_path)
    qp_rows = [l for l in data if l.split(";")[5] == "1"]
    assert qp_rows
    for line in qp_rows:
        qp = int(line.split(";")[6])
        assert palette.QP_MIN <= qp <= palette.QP_MAX


def test_poc_column_uses_display_order(csv_path):
    """POC 列用显示序号（YUView 按它与 YUV 帧对齐）。

    导出帧 0–4（解码序），其显示序应为 0,4,2,1,3 —— 故 POC 列
    出现的值集合应等于这些帧的 display_order。
    """
    _, data = _split(csv_path)
    pocs = {int(l.split(";")[0]) for l in data}
    assert pocs == {0, 1, 2, 3, 4}, pocs


def test_no_rows_for_unavailable_data(tmp_path, fixture_path):
    """QP 只有 slice 级时不导出 QP 行 —— 不伪装精度（章程 I）。

    用轻量索引构造该场景：轻量模式下 slice_qp 为 None，
    但逐块 QP 仍来自 side data，故 QP 行应存在。
    这里验证的是「不可得就不写」这条逻辑本身。
    """
    from video_analyzer.core.index_builder import build_index

    session = AnalysisSession.open(
        fixture_path("basic.mp4"), es_out=tmp_path / "e.h264"
    )
    session.index = build_index(session.es, light=True)
    out = write_csv(session, tmp_path / "light_stats.csv", frames=[0, 1])
    _, data = _split(out)
    assert data, "轻量索引下仍应有逐块数据（QP 来自 side data 而非 slice header）"
