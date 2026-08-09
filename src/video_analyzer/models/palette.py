"""叠加层配色 —— **单一配色源**。

放在 models 层而非 gui/，因为三处消费者都要用它且不都在 GUI 里：

1. GUI 叠加层渲染
2. YUView CSV 导出的 mapColor 行（contracts/yuview-stats-csv.md）
3. PNG 导出

若配色定义在 gui/，则 export/ 要 import gui/，违反章程 V.1 的单向依赖。
"""

from __future__ import annotations

from video_analyzer.models.enums import FrameType, MbType, OverlayKind

Rgba = tuple[int, int, int, int]
Rgb = tuple[int, int, int]

# ------------------------------------------------- 宏块类型（映射值即枚举序）

MB_TYPE_ORDER: tuple[MbType, ...] = (
    MbType.INTRA_4X4,
    MbType.INTRA_8X8,
    MbType.INTRA_16X16,
    MbType.INTRA_PCM,
    MbType.INTER_16X16,
    MbType.INTER_16X8,
    MbType.INTER_8X16,
    MbType.INTER_8X8,
    MbType.INTER_SUB8X8,
    MbType.SKIP,
    MbType.DIRECT,
    MbType.UNKNOWN,
)
"""YUView CSV 的 mapColor 映射值顺序 —— 与该文档的表格一一对应。"""

MB_TYPE_COLORS: dict[MbType, Rgba] = {
    MbType.INTRA_4X4: (0, 0, 255, 160),
    MbType.INTRA_8X8: (0, 80, 255, 160),
    MbType.INTRA_16X16: (0, 160, 255, 160),
    MbType.INTRA_PCM: (255, 0, 255, 160),
    MbType.INTER_16X16: (255, 0, 0, 160),
    MbType.INTER_16X8: (255, 80, 0, 160),
    MbType.INTER_8X16: (255, 160, 0, 160),
    MbType.INTER_8X8: (255, 200, 0, 160),
    MbType.INTER_SUB8X8: (255, 255, 0, 160),
    MbType.SKIP: (0, 255, 0, 160),
    MbType.DIRECT: (0, 255, 160, 160),
    MbType.UNKNOWN: (128, 128, 128, 160),
}

MB_TYPE_LABELS: dict[MbType, str] = {
    MbType.INTRA_4X4: "帧内 4x4",
    MbType.INTRA_8X8: "帧内 8x8",
    MbType.INTRA_16X16: "帧内 16x16",
    MbType.INTRA_PCM: "帧内 PCM",
    MbType.INTER_16X16: "帧间 16x16",
    MbType.INTER_16X8: "帧间 16x8",
    MbType.INTER_8X16: "帧间 8x16",
    MbType.INTER_8X8: "帧间 8x8",
    MbType.INTER_SUB8X8: "帧间 8x8 以下",
    MbType.SKIP: "跳过 (Skip)",
    MbType.DIRECT: "直接 (Direct)",
    MbType.UNKNOWN: "未知",
}

# ------------------------------------------------------------ 运动矢量

MV_L0_COLOR: Rgba = (255, 0, 0, 255)
"""前向（List0）红色 —— 与 yuview-stats-csv.md 的 vectorColor 一致。"""
MV_L1_COLOR: Rgba = (0, 0, 255, 255)
"""后向（List1）蓝色。"""

MV_SCALE_FACTOR = 4
"""H.264 的 MV 精度为 1/4 像素 → YUView CSV 的 scaleFactor。"""

# ------------------------------------------------------------ 其它叠加层

SLICE_BOUNDARY_COLORS: tuple[Rgba, ...] = (
    (255, 255, 255, 80),
    (255, 255, 0, 80),
    (0, 255, 255, 80),
    (255, 0, 255, 80),
)

PARTITION_COLORS: dict[int, Rgba] = {
    0: (255, 255, 255, 100),
    1: (255, 220, 180, 100),
    2: (255, 180, 220, 100),
    3: (180, 255, 220, 100),
    4: (220, 180, 255, 100),
}

PARTITION_LABELS: dict[int, str] = {
    0: "16x16",
    1: "16x8",
    2: "8x16",
    3: "8x8",
    4: "8x8 以下",
}

OVERLAY_LABELS: dict[OverlayKind, str] = {
    OverlayKind.MB_TYPE: "宏块类型",
    OverlayKind.MB_PARTITION: "宏块划分",
    OverlayKind.MOTION_VECTOR: "运动矢量",
    OverlayKind.QP_HEATMAP: "QP 热力图",
    OverlayKind.SLICE_BOUNDARY: "切片边界",
    OverlayKind.GEO_PARTITION: "几何划分（GPM）",
    OverlayKind.AFFINE_CONTROL: "仿射控制点",
}

# --------------------------------------------- VVC 新图元（v0.4 P7）

GEO_PARTITION_COLORS: tuple[Rgba, ...] = (
    (250, 170, 60, 150),
    (90, 190, 240, 150),
)
"""GPM 的两个分区各一色 —— 两片必须视觉可分，否则看不出划分方向。"""

GEO_LINE_COLOR: Rgba = (255, 255, 255, 230)
"""划分线：高对比白，压在两片填充之上。"""

AFFINE_CONTROL_COLOR: Rgba = (240, 90, 200, 220)
"""仿射控制点的箭头色 —— 与常规 MV（蓝/黄）区分开，
否则用户分不清「这个块是仿射的」还是「普通平移」。"""

# ------------------------------------------------------------ 帧类型

FRAME_TYPE_COLORS: dict[FrameType, Rgb] = {
    FrameType.I: (220, 60, 60),
    FrameType.P: (70, 140, 220),
    FrameType.B: (90, 190, 110),
    FrameType.SI: (200, 140, 60),
    FrameType.SP: (160, 110, 200),
    FrameType.UNKNOWN: (130, 130, 130),
}

FRAME_TYPE_LABELS: dict[FrameType, str] = {
    FrameType.I: "I 帧（帧内）",
    FrameType.P: "P 帧（前向预测）",
    FrameType.B: "B 帧（双向预测）",
    FrameType.SI: "SI 帧（切换帧内）",
    FrameType.SP: "SP 帧（切换预测）",
    FrameType.UNKNOWN: "未知类型",
}

# ------------------------------------------------------------ QP 色标

QP_MIN, QP_MAX = 0, 51
"""H.264 QP 范围（§7.4.5）。"""


def qp_color(qp: int) -> Rgba:
    """QP → 颜色（蓝=低 QP 高质量，红=高 QP 低质量）。

    heat 色带的简化实现，与 YUView 的 ``defaultRange ... heat`` 语义一致。
    """
    span = QP_MAX - QP_MIN
    t = 0.0 if span == 0 else max(0.0, min(1.0, (qp - QP_MIN) / span))
    if t < 0.5:
        f = t * 2
        return (0, int(255 * f), int(255 * (1 - f)), 160)
    f = (t - 0.5) * 2
    return (int(255 * f), int(255 * (1 - f)), 0, 160)


def mb_type_color(mb: MbType) -> Rgba:
    return MB_TYPE_COLORS.get(mb, MB_TYPE_COLORS[MbType.UNKNOWN])


def mb_type_label(mb: MbType) -> str:
    return MB_TYPE_LABELS.get(mb, MB_TYPE_LABELS[MbType.UNKNOWN])


def mb_type_map_value(mb: MbType) -> int:
    """YUView CSV 的 mapColor 映射值。"""
    try:
        return MB_TYPE_ORDER.index(mb)
    except ValueError:
        return MB_TYPE_ORDER.index(MbType.UNKNOWN)


def frame_type_color(ft: FrameType) -> Rgb:
    return FRAME_TYPE_COLORS.get(ft, FRAME_TYPE_COLORS[FrameType.UNKNOWN])
