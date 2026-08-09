"""VVC 的新图元与双树分量切换（v0.4 P7）。

三组：

1. **GPM** —— 几何划分的多边形与划分线（含 CU 相对 → 绝对的换算）
2. **Affine** —— 三个控制点 MV
3. **双树** —— 亮度/色度分量切换

⚠️ GPM 的数据**只在 `D_BLOCK_STATISTICS_ALL` 通道输出**，
而两条通道互斥（VTM 内有 CHECK 断言）。故本组测试走
`get_geometry` 而非 `get_blocks`。
"""

from __future__ import annotations

import subprocess

import pytest

from video_analyzer.adapters.vtm import blockdata as bd
from video_analyzer.adapters.vtm.vtmbms import group_by_block, parse_file
from video_analyzer.core.overlay_builder import build_overlay
from video_analyzer.models.blocks import ControlPoints, FilledPolygon, LineSegment
from video_analyzer.models.enums import AvailabilityState, OverlayKind

requires_vtm = pytest.mark.skipif(
    not bd.available(), reason="vendor/vtm/DecoderApp 未构建（scripts/build_vtm.sh）"
)

GEO = "vvc_geo_affine.266"
"""含 GPM 与 Affine 的 fixture（--IBC=0 --Geo=4 --Affine=1）。

`--Geo=1` 产不出几何划分 —— 该选项不是布尔开关而是模式数，
默认值就是 4，置 1 反而把候选压到最低。见 gen_fixtures.py。
"""

GEO_FRAME = 2
"""该帧实测有 3 个 GPM CU 与 6 个仿射 CU（POC 1）。

帧 0 是 IDR（全帧内），没有 GPM/Affine —— 用它验不出东西。
"""


def _provider(fixture_path):
    return bd.VtmBlockDataProvider(fixture_path(GEO))


# ============================================ GPM


@requires_vtm
def test_geo_partitions_present(fixture_path):
    got = _provider(fixture_path).get_geometry(None, GEO_FRAME)
    assert got.ok, got.unavailable_reason_zh
    geo = [b for b in got.blocks if b.geo_partitions]
    assert geo, "该帧应有 GPM 块"


@requires_vtm
def test_gpm_cu_has_two_partitions(fixture_path):
    """GPM 恒把 CU 切成两片 —— 一片说明多边形聚合错了。

    **回归**：两个分区的 `GeoMVL0` **项名相同**，早先用 dict 存
    会让后者覆盖前者，结果每个 CU 只剩一片。
    """
    got = _provider(fixture_path).get_geometry(None, GEO_FRAME)
    geo = [b for b in got.blocks if b.geo_partitions]
    for b in geo:
        assert len(b.geo_partitions) == 2, (
            f"CU ({b.x},{b.y}) 有 {len(b.geo_partitions)} 个分区"
        )


@requires_vtm
def test_gpm_polygons_within_cu(fixture_path):
    """多边形角点必须落在 CU 内 —— 越界说明坐标系搞错了。"""
    got = _provider(fixture_path).get_geometry(None, GEO_FRAME)
    for b in got.blocks:
        for gp in b.geo_partitions:
            for px, py in gp.polygon:
                assert b.x <= px <= b.x + b.width, f"角点 x={px} 越出 CU"
                assert b.y <= py <= b.y + b.height, f"角点 y={py} 越出 CU"


@requires_vtm
def test_gpm_line_converted_to_absolute(fixture_path, tmp_path):
    """**划分线的坐标在 trace 里是 CU 相对的**，adapter 须换算为绝对。

    VTM 的 `retrieveGeoPolygons` 给多边形加了 TL 偏移、给
    `linePositions` 没加。不换算的话线会画到画面左上角附近。

    直接与原始 trace 比对：绝对值应当等于原始值加 CU 的 (x, y)。
    """
    src = fixture_path(GEO)
    out = tmp_path / "all.txt"
    proc = subprocess.run(
        [
            str(bd.find_decoder()), "-b", str(src), "-o", "/dev/null",
            f"--TraceFile={out}", f"--TraceRule={bd.CHANNEL_ALL}:poc>=0",
        ],
        capture_output=True, text=True, timeout=300, check=False,
    )
    assert proc.returncode == 0

    _header, by_poc = parse_file(out)
    poc = list(by_poc)[GEO_FRAME]
    raw = {
        (r.x, r.y): r.values["GeoPartitioning"]
        for r in group_by_block(by_poc[poc])
        if "GeoPartitioning" in r.values
    }
    assert raw, "原始 trace 应含 GeoPartitioning"

    got = bd.VtmBlockDataProvider(src).get_geometry(None, GEO_FRAME)
    checked = 0
    for b in got.blocks:
        line = next((g for g in b.geo_partitions if g.has_line), None)
        if line is None:
            continue
        rx0, ry0, rx1, ry1 = raw[(b.x, b.y)]
        assert (line.line_x0, line.line_y0) == (rx0 + b.x, ry0 + b.y)
        assert (line.line_x1, line.line_y1) == (rx1 + b.x, ry1 + b.y)
        checked += 1
    assert checked > 0


@requires_vtm
def test_gpm_line_attached_to_first_partition_only(fixture_path):
    """划分线是 CU 级的，两片共用一条 —— 只挂第一片，免得重复画。"""
    got = _provider(fixture_path).get_geometry(None, GEO_FRAME)
    for b in got.blocks:
        if not b.geo_partitions:
            continue
        with_line = [g for g in b.geo_partitions if g.has_line]
        assert len(with_line) <= 1


@requires_vtm
def test_gpm_partitions_carry_own_mv(fixture_path):
    """两片各有独立 MV —— 那正是 GPM 的意义。"""
    got = _provider(fixture_path).get_geometry(None, GEO_FRAME)
    geo = [b for b in got.blocks if b.geo_partitions]
    assert any(
        any(gp.motion_vectors for gp in b.geo_partitions) for b in geo
    ), "GPM 分区应带 MV"


# ============================================ Affine


@requires_vtm
def test_affine_control_points(fixture_path):
    """仿射块有 2–3 个控制点，且 VTM 恒写三个。"""
    got = _provider(fixture_path).get_geometry(None, GEO_FRAME)
    aff = [b for b in got.blocks if b.affine_mvs]
    assert aff, "该帧应有仿射块"
    for b in aff:
        for am in b.affine_mvs:
            assert 2 <= len(am.control_points) <= 3
            assert (am.block_x, am.block_y) == (b.x, b.y)


@requires_vtm
def test_affine_control_points_can_differ(fixture_path):
    """控制点之间必须能不同 —— 全相等就退化成平移，仿射没意义。

    若此断言失败，通常是 6 个数被当成 3 组却取错了配对。
    """
    got = _provider(fixture_path).get_geometry(None, GEO_FRAME)
    varied = [
        am for b in got.blocks for am in b.affine_mvs
        if len(set(am.control_points)) > 1
    ]
    assert varied, "没有任何仿射块的控制点互不相同"


@requires_vtm
def test_affine_available_on_default_channel_too(fixture_path):
    """Affine 在两条通道都有输出 —— 只要 Affine 不必付 ALL 的代价。"""
    got = _provider(fixture_path).get_blocks(None, GEO_FRAME)
    assert any(b.affine_mvs for b in got.blocks)


# ============================================ 通道隔离


@requires_vtm
def test_gpm_absent_from_default_channel(fixture_path):
    """GPM 只在 _ALL 通道输出 —— 默认通道拿不到，这是预期而非缺陷。

    该行为**必须被测**：否则有人「优化」掉 get_geometry 的额外解码后，
    GPM 会静默消失。
    """
    got = _provider(fixture_path).get_blocks(None, GEO_FRAME)
    assert not any(b.geo_partitions for b in got.blocks)


@requires_vtm
def test_two_channels_cached_separately(fixture_path, monkeypatch):
    """两条通道各自缓存，且各只跑一次解码。"""
    calls: list[str] = []
    real = bd._run_decoder

    def counting(decoder, es, poc, tmpdir, channel=bd.CHANNEL):
        calls.append(channel)
        return real(decoder, es, poc, tmpdir, channel)

    monkeypatch.setattr(bd, "_run_decoder", counting)
    p = _provider(fixture_path)
    for _ in range(3):
        p.get_blocks(None, GEO_FRAME)
        p.get_geometry(None, GEO_FRAME)
    assert sorted(calls) == sorted([bd.CHANNEL, bd.CHANNEL_ALL]), calls


# ============================================ 叠加层图元


@requires_vtm
def test_geo_overlay_emits_polygons_and_line(fixture_path):
    got = _provider(fixture_path).get_geometry(None, GEO_FRAME)
    ov = build_overlay(OverlayKind.GEO_PARTITION, got)
    assert any(isinstance(p, FilledPolygon) for p in ov.primitives)
    assert any(isinstance(p, LineSegment) for p in ov.primitives)
    assert ov.legend.entries, "图例不得为空（FR-029）"


@requires_vtm
def test_affine_overlay_emits_control_points(fixture_path):
    got = _provider(fixture_path).get_geometry(None, GEO_FRAME)
    ov = build_overlay(OverlayKind.AFFINE_CONTROL, got)
    cps = [p for p in ov.primitives if isinstance(p, ControlPoints)]
    assert cps
    # 每项是 (x, y, dx, dy)，dx/dy 是位移而非终点
    for cp in cps:
        for x, y, _dx, _dy in cp.points:
            assert x >= 0 and y >= 0


@requires_vtm
def test_overlay_reports_empty_frame_honestly(fixture_path):
    """IDR 帧没有 GPM/Affine —— 图例须说明，不能假装有数据。"""
    got = _provider(fixture_path).get_geometry(None, 0)
    ov = build_overlay(OverlayKind.GEO_PARTITION, got)
    assert ov.primitives == ()
    assert "无" in ov.legend.title_zh


def test_new_overlay_kinds_have_labels():
    """新叠加层必须有中文名（章程 VIII）。不需要 VTM。"""
    from video_analyzer.models import palette

    for kind in (OverlayKind.GEO_PARTITION, OverlayKind.AFFINE_CONTROL):
        assert palette.OVERLAY_LABELS[kind]


# ============================================ 双树分量切换


@requires_vtm
def test_chroma_tree_differs_from_luma(fixture_path):
    """双树帧的色度划分与亮度不同 —— 相同就说明分量切换没意义。"""
    p = bd.VtmBlockDataProvider(fixture_path("vvc_ibc_off.266"))
    luma = p.get_blocks(None, 0)
    chroma = p.get_chroma_blocks(None, 0)
    assert luma.ok and chroma.ok
    luma_geoms = {(b.x, b.y, b.width, b.height) for b in luma.blocks}
    chroma_geoms = {(b.x, b.y, b.width, b.height) for b in chroma.blocks}
    assert luma_geoms != chroma_geoms


@requires_vtm
def test_session_chroma_switch(fixture_path):
    """session 层的分量切换按能力分发，不按 codec 判断。"""
    from video_analyzer.core.session import AnalysisSession

    s = AnalysisSession.open(fixture_path("vvc_ibc_off.266"))
    s.build_index()
    assert s.chroma_blocks(0).ok


def test_session_chroma_degrades_for_other_codecs(fixture_path):
    """其余标准无独立色度树 —— 如实返回 unavailable 而非崩溃。"""
    from video_analyzer.core.session import AnalysisSession

    s = AnalysisSession.open(fixture_path("basic.h264"))
    s.build_index()
    got = s.chroma_blocks(0)
    assert got.availability is AvailabilityState.UNAVAILABLE_TOOL_MISSING
    assert got.blocks == ()


def test_session_geometry_degrades_for_other_codecs(fixture_path):
    from video_analyzer.core.session import AnalysisSession

    s = AnalysisSession.open(fixture_path("basic.h264"))
    s.build_index()
    got = s.blocks_for_overlay(0, OverlayKind.GEO_PARTITION)
    assert not got.ok
    assert got.blocks == ()
