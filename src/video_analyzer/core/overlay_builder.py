"""叠加层构造（T089/T090、FR-027/029）。

``BlockInfo[]`` → ``BlockOverlay``（通用图元 + 图例）。
**与具体标准解耦**（跨版本不变量 4）—— 后续标准只需产出 BlockInfo，
本模块不用改。

配色一律取自 ``models/palette``（单一配色源）—— 与 YUView CSV
导出同源，保证同一份数据在两个工具里颜色一致。
配色放 models 而非 gui，是因为 export/ 也要用它（章程 V.1 单向依赖）。
"""

from __future__ import annotations

from video_analyzer.models import palette
from video_analyzer.models.blocks import (
    Arrow,
    BlockInfo,
    BlockInfoSet,
    BlockOverlay,
    BorderPath,
    ColorMapSpec,
    ControlPoints,
    FilledPolygon,
    FilledRect,
    LegendEntry,
    LineSegment,
    OverlayLegend,
    OverlayPrimitive,
)
from video_analyzer.models.enums import MbType, OverlayKind

MV_MIN_PIXELS = 0.5
"""小于此像素位移的 MV 不画箭头 —— 零矢量画出来是一片噪点。"""

_MB_TYPES = list(MbType)
"""`mb_type` 列存的是索引，此表反查 —— 顺序须与 `block_array` 一致。"""


def _columns(blocks: BlockInfoSet, *names: str):
    """按列批量取字段，产出 Python 标量的元组序列。

    热路径优化（v0.6）：叠加层构造只用少数标量字段，
    而 `BlockInfo` 视图要装配全部字段 —— UHD 一帧 32400 块时
    逐块构造实测让耗时涨 37%（200→275ms）。

    没有数组存储时（理论上不该发生）退化为逐块取属性，
    保证行为一致而非报错。
    """
    array = getattr(blocks.blocks, "array", None)
    if array is None:
        return [
            tuple(getattr(b, n) for n in names) for b in blocks.blocks
        ]
    # 可空字段在数组里存哨兵值，须还原成 None ——
    # 不还原会让 QP 热力图给「QP 不可得」的块涂上 -32768 对应的颜色
    from video_analyzer.models.block_array import NULLABLE_FIELDS, NULL_INT

    cols = []
    for n in names:
        raw = array.column(n).tolist()
        if n in NULLABLE_FIELDS:
            raw = [None if v == NULL_INT else v for v in raw]
        cols.append(raw)
    return zip(*cols)


def build_overlay(
    kind: OverlayKind, blocks: BlockInfoSet, *, opacity: float = 0.6
) -> BlockOverlay:
    """构造指定类型的叠加层。

    数据不可用时返回带 unavailable 状态的空叠加层 ——
    **不画任何图元**（FR-031、章程 I.1）。
    """
    if not blocks.ok:
        return BlockOverlay(
            kind=kind,
            frame_decode_order=blocks.frame_decode_order,
            primitives=(),
            legend=OverlayLegend(title_zh=palette.OVERLAY_LABELS[kind]),
            availability=blocks.availability,
            unavailable_reason_zh=blocks.unavailable_reason_zh,
            opacity=opacity,
        )

    builder = {
        OverlayKind.MB_TYPE: _build_mb_type,
        OverlayKind.QP_HEATMAP: _build_qp_heatmap,
        OverlayKind.MOTION_VECTOR: _build_motion_vectors,
        OverlayKind.MB_PARTITION: _build_partitions,
        OverlayKind.SLICE_BOUNDARY: _build_slice_boundary,
        OverlayKind.GEO_PARTITION: _build_geo_partition,
        OverlayKind.AFFINE_CONTROL: _build_affine_control,
    }[kind]
    primitives, legend = builder(blocks)

    return BlockOverlay(
        kind=kind,
        frame_decode_order=blocks.frame_decode_order,
        primitives=tuple(primitives),
        legend=legend,
        opacity=opacity,
    )


# ------------------------------------------------------------ 宏块类型


def _build_mb_type(blocks: BlockInfoSet):
    prims: list[OverlayPrimitive] = []
    seen: set[MbType] = set()
    # **按列批量取**而非逐块构造 `BlockInfo` 视图（v0.6）：
    # 本函数只要 5 个标量字段，而视图构造要装配全部字段 + 变长旁路。
    # UHD 一帧 32400 块，逐块构造实测让叠加层从 200ms 涨到 275ms。
    for x, y, w, h, mb_type in _columns(
        blocks, "x", "y", "width", "height", "mb_type"
    ):
        mb_type = _MB_TYPES[mb_type]
        rgba = palette.mb_type_color(mb_type)
        prims.append(FilledRect(x=x, y=y, width=w, height=h, rgba=rgba))
        seen.add(mb_type)

    legend = OverlayLegend(
        title_zh=palette.OVERLAY_LABELS[OverlayKind.MB_TYPE],
        entries=tuple(
            LegendEntry(label_zh=palette.mb_type_label(t), rgba=palette.mb_type_color(t))
            for t in sorted(seen, key=lambda x: x.value)
        ),
    )
    return prims, legend


# ------------------------------------------------------------ QP 热力图



def _build_qp_heatmap(blocks: BlockInfoSet):
    prims: list[OverlayPrimitive] = []
    values: list[int] = []
    # 按列批量取（v0.6，理由见 `_columns`）
    for x, y, w, h, qp in _columns(blocks, "x", "y", "width", "height", "qp"):
        if qp is None:
            continue  # QP 不可得的块不着色 —— 留空比涂错好
        values.append(qp)
        prims.append(
            FilledRect(x=x, y=y, width=w, height=h, rgba=palette.qp_color(qp))
        )

    subtitle = ""
    if values:
        subtitle = f"（实测 {min(values)}–{max(values)}）"
    legend = OverlayLegend(
        title_zh=f"{palette.OVERLAY_LABELS[OverlayKind.QP_HEATMAP]}{subtitle}",
        colormap=ColorMapSpec(min_value=palette.QP_MIN, max_value=palette.QP_MAX, ramp_name="heat"),
    )
    return prims, legend


# ------------------------------------------------------------ 运动矢量


def _build_motion_vectors(blocks: BlockInfoSet):
    prims: list[OverlayPrimitive] = []
    has_l0 = has_l1 = False
    for b in blocks.blocks:
        for mv in b.motion_vectors:
            dx, dy = mv.pixel_dx, mv.pixel_dy
            if abs(dx) < MV_MIN_PIXELS and abs(dy) < MV_MIN_PIXELS:
                continue
            cx, cy = mv.center
            rgba = palette.MV_L0_COLOR if mv.list_idx == 0 else palette.MV_L1_COLOR
            if mv.list_idx == 0:
                has_l0 = True
            else:
                has_l1 = True
            prims.append(
                Arrow(x0=cx, y0=cy, x1=cx + dx, y1=cy + dy, rgba=rgba)
            )

    entries = []
    if has_l0:
        entries.append(LegendEntry(label_zh="前向 (List0)", rgba=palette.MV_L0_COLOR))
    if has_l1:
        entries.append(LegendEntry(label_zh="后向 (List1)", rgba=palette.MV_L1_COLOR))
    legend = OverlayLegend(
        title_zh=palette.OVERLAY_LABELS[OverlayKind.MOTION_VECTOR],
        entries=tuple(entries),
    )
    return prims, legend


# --------------------------------------------- VVC 新图元（v0.4 P7）


def _build_geo_partition(blocks: BlockInfoSet):
    """GPM 的几何划分：两片各自填色 + 划分线。

    本模块仍与标准解耦 —— 读的是 `BlockInfo.geo_partitions`，
    不知道数据来自 VTM。非 GPM 的块自然不产图元
    （其余三个标准的 BlockInfo 该字段恒为空）。
    """
    prims: list[OverlayPrimitive] = []
    n_cu = 0
    has_line = False

    for b in blocks.blocks:
        if not b.geo_partitions:
            continue
        n_cu += 1
        for idx, gp in enumerate(b.geo_partitions):
            if len(gp.polygon) >= 3:
                prims.append(
                    FilledPolygon(
                        points=gp.polygon,
                        rgba=palette.GEO_PARTITION_COLORS[
                            idx % len(palette.GEO_PARTITION_COLORS)
                        ],
                    )
                )
            if gp.has_line:
                has_line = True
                prims.append(
                    LineSegment(
                        x0=gp.line_x0, y0=gp.line_y0,
                        x1=gp.line_x1, y1=gp.line_y1,
                        rgba=palette.GEO_LINE_COLOR,
                        line_width=1.5,
                    )
                )

    entries = [
        LegendEntry(label_zh=f"分区 {i}", rgba=c)
        for i, c in enumerate(palette.GEO_PARTITION_COLORS)
    ] if n_cu else []
    if has_line:
        entries.append(
            LegendEntry(label_zh="划分线", rgba=palette.GEO_LINE_COLOR)
        )

    title = palette.OVERLAY_LABELS[OverlayKind.GEO_PARTITION]
    suffix = f"（{n_cu} 个 CU）" if n_cu else "（本帧无 GPM 块）"
    return prims, OverlayLegend(
        title_zh=f"{title}{suffix}", entries=tuple(entries)
    )


def _build_affine_control(blocks: BlockInfoSet):
    """仿射控制点：从各角点画出该点的 MV。

    控制点顺序是左上、右上、左下（VTM 的写出顺序），故第 i 个点
    的锚位置按此映射。**不画第四角** —— 那个点不是控制点，
    画上去会让用户以为有四个。
    """
    prims: list[OverlayPrimitive] = []
    n_cu = 0

    for b in blocks.blocks:
        if not b.affine_mvs:
            continue
        n_cu += 1
        for am in b.affine_mvs:
            corners = (
                (am.block_x, am.block_y),
                (am.block_x + am.block_w, am.block_y),
                (am.block_x, am.block_y + am.block_h),
            )
            # ControlPoints 的每项是 (x, y, dx, dy)，dx/dy 是**位移**
            # 而非终点 —— 渲染层画 (x,y)→(x+dx,y+dy) 并在 (x,y) 点圆。
            # 一个图元画完三个点，不再叠 Arrow（那会重复画同一条线）。
            prims.append(
                ControlPoints(
                    points=tuple(
                        (
                            cx, cy,
                            round(mvx / palette.MV_SCALE_FACTOR),
                            round(mvy / palette.MV_SCALE_FACTOR),
                        )
                        for (cx, cy), (mvx, mvy) in zip(
                            corners, am.control_points
                        )
                    ),
                    rgba=palette.AFFINE_CONTROL_COLOR,
                )
            )

    entries = (
        [LegendEntry(label_zh="控制点 MV", rgba=palette.AFFINE_CONTROL_COLOR)]
        if n_cu else []
    )
    title = palette.OVERLAY_LABELS[OverlayKind.AFFINE_CONTROL]
    suffix = f"（{n_cu} 个 CU）" if n_cu else "（本帧无仿射块）"
    return prims, OverlayLegend(
        title_zh=f"{title}{suffix}", entries=tuple(entries)
    )


# ------------------------------------------------------------ 划分与切片


def _partition_class(b: BlockInfo) -> int:
    """分区方式分类（用于着色）。"""
    parts = b.partitions or ()
    if not parts:
        mvs = b.motion_vectors
        if len(mvs) <= 1:
            return 0
        return 3
    smallest = min((p.width * p.height) for p in parts)
    if smallest >= 256:
        return 0
    if smallest >= 128:
        return 1
    if smallest >= 64:
        return 3
    return 4


def _build_partitions(blocks: BlockInfoSet):
    prims: list[OverlayPrimitive] = []
    for b in blocks.blocks:
        # 宏块边界
        prims.append(
            BorderPath(
                points=(
                    (b.x, b.y),
                    (b.x + b.width, b.y),
                    (b.x + b.width, b.y + b.height),
                    (b.x, b.y + b.height),
                    (b.x, b.y),
                ),
                rgba=(255, 255, 255, 90),
                line_width=1.0,
            )
        )
        # 子分区边界（若有）
        for p in b.partitions:
            if (p.width, p.height) == (b.width, b.height):
                continue
            prims.append(
                BorderPath(
                    points=(
                        (p.x, p.y),
                        (p.x + p.width, p.y),
                        (p.x + p.width, p.y + p.height),
                        (p.x, p.y + p.height),
                        (p.x, p.y),
                    ),
                    rgba=(255, 220, 120, 140),
                    line_width=1.0,
                    dashed=True,
                )
            )

    legend = OverlayLegend(
        title_zh=palette.OVERLAY_LABELS[OverlayKind.MB_PARTITION],
        entries=(
            LegendEntry(label_zh="宏块边界", rgba=(255, 255, 255, 90)),
            LegendEntry(label_zh="子分区边界", rgba=(255, 220, 120, 140)),
        ),
    )
    return prims, legend


def _build_slice_boundary(blocks: BlockInfoSet):
    """切片边界：相邻宏块 slice_index 不同处画线。"""
    prims: list[OverlayPrimitive] = []
    by_pos = {(b.x // 16, b.y // 16): b for b in blocks.blocks}
    seen_slices: set[int] = set()

    for (mx, my), b in by_pos.items():
        if b.slice_index is None:
            continue
        seen_slices.add(b.slice_index)
        left = by_pos.get((mx - 1, my))
        top = by_pos.get((mx, my - 1))
        rgba = palette.SLICE_BOUNDARY_COLORS[
            b.slice_index % len(palette.SLICE_BOUNDARY_COLORS)
        ]
        strong = (rgba[0], rgba[1], rgba[2], 220)
        if left is not None and left.slice_index != b.slice_index:
            prims.append(
                BorderPath(
                    points=((b.x, b.y), (b.x, b.y + b.height)),
                    rgba=strong,
                    line_width=2.0,
                )
            )
        if top is not None and top.slice_index != b.slice_index:
            prims.append(
                BorderPath(
                    points=((b.x, b.y), (b.x + b.width, b.y)),
                    rgba=strong,
                    line_width=2.0,
                )
            )

    legend = OverlayLegend(
        title_zh=f"{palette.OVERLAY_LABELS[OverlayKind.SLICE_BOUNDARY]}"
        f"（{len(seen_slices)} 个切片）",
        entries=tuple(
            LegendEntry(
                label_zh=f"切片 {i}",
                rgba=palette.SLICE_BOUNDARY_COLORS[
                    i % len(palette.SLICE_BOUNDARY_COLORS)
                ],
            )
            for i in sorted(seen_slices)
        ),
    )
    return prims, legend
