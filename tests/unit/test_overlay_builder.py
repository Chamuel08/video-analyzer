"""叠加层构造（T098、FR-027/029/031）。"""

from __future__ import annotations

import pytest

from video_analyzer.core.overlay_builder import MV_MIN_PIXELS, build_overlay
from video_analyzer.models import palette
from video_analyzer.models.blocks import (
    Arrow,
    BlockInfo,
    BlockInfoSet,
    BlockPartition,
    BorderPath,
    FilledRect,
    MotionVector,
)
from video_analyzer.models.enums import (
    AvailabilityState,
    MbType,
    OverlayKind,
    QpGranularity,
)


def _blocks(*infos: BlockInfo, mb_width: int = 2, mb_height: int = 1) -> BlockInfoSet:
    return BlockInfoSet(
        frame_decode_order=0,
        availability=AvailabilityState.AVAILABLE,
        mb_width=mb_width,
        mb_height=mb_height,
        blocks=infos,
    )


def _mb(x=0, y=0, **kw) -> BlockInfo:
    kw.setdefault("mb_type", MbType.INTER_16X16)
    return BlockInfo(x=x, y=y, width=16, height=16, **kw)


# ------------------------------------------- 不可用时不画（FR-031）


@pytest.mark.parametrize("kind", list(OverlayKind))
def test_unavailable_blocks_produce_no_primitives(kind):
    """章程 I.1：宁可什么都不画，也不画推测数据。"""
    bs = BlockInfoSet.unavailable(
        0, AvailabilityState.UNAVAILABLE_TOOL_MISSING, "缺少 PyAV"
    )
    ov = build_overlay(kind, bs)
    assert ov.primitives == ()
    assert not ov.ok
    assert ov.unavailable_reason_zh == "缺少 PyAV"
    assert ov.legend.title_zh, "即便不可用也要有标题供 UI 显示"


# ------------------------------------------------------- 宏块类型


def test_mb_type_produces_one_rect_per_block():
    bs = _blocks(_mb(0, 0), _mb(16, 0, mb_type=MbType.SKIP))
    ov = build_overlay(OverlayKind.MB_TYPE, bs)
    assert len(ov.primitives) == 2
    assert all(isinstance(p, FilledRect) for p in ov.primitives)


def test_mb_type_colors_come_from_palette():
    """配色必须取自 palette —— 与 YUView CSV 导出同源。"""
    bs = _blocks(_mb(0, 0, mb_type=MbType.SKIP))
    ov = build_overlay(OverlayKind.MB_TYPE, bs)
    assert ov.primitives[0].rgba == palette.mb_type_color(MbType.SKIP)


def test_mb_type_legend_lists_present_types_only():
    """图例只列出该帧实际出现的类型（FR-029）。"""
    bs = _blocks(_mb(0, 0, mb_type=MbType.SKIP), _mb(16, 0, mb_type=MbType.SKIP))
    ov = build_overlay(OverlayKind.MB_TYPE, bs)
    assert len(ov.legend.entries) == 1
    assert ov.legend.entries[0].label_zh == palette.mb_type_label(MbType.SKIP)


# ------------------------------------------------------- QP 热力图


def test_qp_heatmap_skips_blocks_without_qp():
    """QP 不可得的块不着色 —— 留空比涂错好。"""
    bs = _blocks(
        _mb(0, 0, qp=26, qp_granularity=QpGranularity.BLOCK),
        _mb(16, 0, qp=None),
    )
    ov = build_overlay(OverlayKind.QP_HEATMAP, bs)
    assert len(ov.primitives) == 1
    assert ov.primitives[0].x == 0


def test_qp_heatmap_legend_shows_measured_range():
    bs = _blocks(
        _mb(0, 0, qp=20, qp_granularity=QpGranularity.BLOCK),
        _mb(16, 0, qp=40, qp_granularity=QpGranularity.BLOCK),
    )
    ov = build_overlay(OverlayKind.QP_HEATMAP, bs)
    assert "20" in ov.legend.title_zh and "40" in ov.legend.title_zh
    assert ov.legend.colormap is not None
    assert ov.legend.colormap.max_value == palette.QP_MAX


def test_qp_color_monotonic():
    """低 QP 偏蓝、高 QP 偏红 —— 色标方向不能反。"""
    low = palette.qp_color(5)
    high = palette.qp_color(48)
    assert low[2] > low[0], "低 QP 应偏蓝"
    assert high[0] > high[2], "高 QP 应偏红"


def test_qp_color_clamps_out_of_range():
    assert palette.qp_color(-10) == palette.qp_color(0)
    assert palette.qp_color(200) == palette.qp_color(51)


# ------------------------------------------------------- 运动矢量


def _mv(mv_x=12, mv_y=-8, list_idx=0) -> MotionVector:
    return MotionVector(
        part_x=0, part_y=0, part_w=16, part_h=16, list_idx=list_idx,
        mv_x=mv_x, mv_y=mv_y,
    )


def test_motion_vector_arrow_geometry():
    """箭头起点为分区中心，终点按实际像素位移（1/4 像素换算）。"""
    bs = _blocks(_mb(0, 0, motion_vectors=(_mv(12, -8),)))
    ov = build_overlay(OverlayKind.MOTION_VECTOR, bs)
    assert len(ov.primitives) == 1
    arrow = ov.primitives[0]
    assert isinstance(arrow, Arrow)
    assert (arrow.x0, arrow.y0) == (8.0, 8.0)  # 分区中心
    assert arrow.x1 == pytest.approx(8.0 + 3.0)  # 12/4
    assert arrow.y1 == pytest.approx(8.0 - 2.0)  # -8/4


def test_zero_motion_vectors_omitted():
    """零矢量不画 —— 画出来是一片噪点。"""
    bs = _blocks(_mb(0, 0, motion_vectors=(_mv(0, 0),)))
    ov = build_overlay(OverlayKind.MOTION_VECTOR, bs)
    assert ov.primitives == ()


def test_sub_threshold_motion_omitted():
    tiny = int(MV_MIN_PIXELS * 4) - 1
    bs = _blocks(_mb(0, 0, motion_vectors=(_mv(tiny, 0),)))
    ov = build_overlay(OverlayKind.MOTION_VECTOR, bs)
    assert ov.primitives == ()


def test_forward_backward_colors_differ():
    bs = _blocks(
        _mb(0, 0, motion_vectors=(_mv(list_idx=0), _mv(list_idx=1))),
    )
    ov = build_overlay(OverlayKind.MOTION_VECTOR, bs)
    colors = {p.rgba for p in ov.primitives}
    assert colors == {palette.MV_L0_COLOR, palette.MV_L1_COLOR}


def test_motion_vector_legend_reflects_present_lists():
    bs = _blocks(_mb(0, 0, motion_vectors=(_mv(list_idx=0),)))
    ov = build_overlay(OverlayKind.MOTION_VECTOR, bs)
    assert len(ov.legend.entries) == 1
    assert "前向" in ov.legend.entries[0].label_zh


# ------------------------------------------------------- 划分与切片


def test_partition_draws_macroblock_border():
    bs = _blocks(_mb(0, 0))
    ov = build_overlay(OverlayKind.MB_PARTITION, bs)
    assert any(isinstance(p, BorderPath) for p in ov.primitives)


def test_partition_draws_subpartition_borders():
    parts = (
        BlockPartition(x=0, y=0, width=8, height=16),
        BlockPartition(x=8, y=0, width=8, height=16),
    )
    bs = _blocks(_mb(0, 0, partitions=parts))
    ov = build_overlay(OverlayKind.MB_PARTITION, bs)
    dashed = [p for p in ov.primitives if isinstance(p, BorderPath) and p.dashed]
    assert len(dashed) == 2


def test_slice_boundary_only_between_different_slices():
    bs = _blocks(
        _mb(0, 0, slice_index=0),
        _mb(16, 0, slice_index=1),
        mb_width=2,
    )
    ov = build_overlay(OverlayKind.SLICE_BOUNDARY, bs)
    assert ov.primitives, "相邻不同切片间应有边界线"


def test_slice_boundary_absent_when_single_slice():
    bs = _blocks(_mb(0, 0, slice_index=0), _mb(16, 0, slice_index=0))
    ov = build_overlay(OverlayKind.SLICE_BOUNDARY, bs)
    assert ov.primitives == ()


def test_slice_boundary_skips_blocks_without_slice_index():
    bs = _blocks(_mb(0, 0, slice_index=None), _mb(16, 0, slice_index=None))
    ov = build_overlay(OverlayKind.SLICE_BOUNDARY, bs)
    assert ov.primitives == ()


# ------------------------------------------------------- 通用属性


@pytest.mark.parametrize("kind", list(OverlayKind))
def test_overlay_carries_frame_number_and_opacity(kind):
    bs = _blocks(
        _mb(0, 0, qp=26, qp_granularity=QpGranularity.BLOCK, slice_index=0,
            motion_vectors=(_mv(),)),
    )
    ov = build_overlay(kind, bs, opacity=0.35)
    assert ov.frame_decode_order == 0
    assert ov.opacity == pytest.approx(0.35)
    assert ov.kind is kind
