"""逐块信息与叠加图元。

两个前瞻性设计（理由见 data-model.md）：

1. ``OverlayPrimitive`` 定义**六个**变体，v0.1 只用前三个。
   后三个（线段/多边形/仿射控制点）为 VVC 的 GPM 与 Affine 预留 ——
   VTMBMS 的八种统计类型已证明这五类图元都会用到。
2. ``BlockInfo.extra`` 容纳工具特有的动态统计项。
   除 FFmpeg 外三个工具都能运行期列出自己支持的统计项
   （libHM 的类型查询 / libaom 的 <name>Map / VTM 的类型声明行），
   没有 extra 的话每接入一个标准都要改这个模型。
"""

from __future__ import annotations

from typing import Literal, Union

from pydantic import BaseModel, Field

from video_analyzer.models.enums import (
    AvailabilityState,
    MbType,
    OverlayKind,
    QpGranularity,
    SourceKind,
)

Rgba = tuple[int, int, int, int]


class MotionVector(BaseModel):
    """一个预测分区的运动矢量。

    ``mv_x``/``mv_y`` 存 **1/4 像素单位整数**而非浮点 —— 避免精度损失，
    也正对应 YUView CSV 的 scaleFactor=4（见 yuview-stats-csv.md）。
    """

    model_config = {"frozen": True}

    part_x: int = Field(ge=0)
    part_y: int = Field(ge=0)
    part_w: int = Field(gt=0)
    part_h: int = Field(gt=0)
    list_idx: int = Field(ge=0, le=1, description="0=List0(前向), 1=List1(后向)")
    ref_idx: int | None = None
    ref_poc: int | None = None
    mv_x: int
    mv_y: int

    @property
    def pixel_dx(self) -> float:
        return self.mv_x / 4.0

    @property
    def pixel_dy(self) -> float:
        return self.mv_y / 4.0

    @property
    def center(self) -> tuple[float, float]:
        return (self.part_x + self.part_w / 2, self.part_y + self.part_h / 2)


class ExtraStat(BaseModel):
    """工具特有的动态统计项。

    ``kind`` 取值刻意对齐 libHM 的 libHMDec_InternalsType 与 VTMBMS 的类型体系，
    使三个工具的动态项能共用同一套渲染逻辑。
    """

    model_config = {"frozen": True}

    name: str
    value: int | tuple[int, int] | None = None
    kind: Literal["flag", "range", "range_zerocenter", "vector", "intra_dir"] = "range"
    value_range: tuple[int, int] | None = None
    vector_scale: int | None = None
    source: SourceKind = SourceKind.INTERNAL


class BlockPartition(BaseModel):
    """宏块内的一个分区。"""

    model_config = {"frozen": True}

    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    motion_vectors: tuple[MotionVector, ...] = ()


class GeoPartition(BaseModel):
    """GPM（几何划分）的一个分区（v0.4 P7）。

    VVC 的 GPM 把一个 CU 沿任意角度的直线切成两片，各带独立 MV ——
    这是**矩形分区表达不了**的第一个工具，故不能塞进 BlockPartition。

    ``polygon`` 与 ``line_*`` **都是绝对像素坐标**。VTM 的 trace 里
    多边形是绝对的、划分线却是 CU 相对的（源码给多边形加了 TL 偏移、
    给线没加），该差异由 adapter 消除 —— 上层拿到的坐标系统一。
    """

    model_config = {"frozen": True}

    polygon: tuple[tuple[int, int], ...] = Field(default=(), max_length=5)
    """分区的角点（3–5 个）。GPM 的分区是凸多边形。"""
    line_x0: int | None = None
    line_y0: int | None = None
    line_x1: int | None = None
    line_y1: int | None = None
    """划分线的两个端点。与 polygon 各自可得 —— 线来自 CU 级的
    GeoPartitioning 项，多边形来自分区级的 GeoMVL0/L1 项。"""
    motion_vectors: tuple[MotionVector, ...] = ()

    @property
    def has_line(self) -> bool:
        return self.line_x0 is not None and self.line_x1 is not None


class AffineMotion(BaseModel):
    """仿射运动的控制点 MV（v0.4 P7）。

    VVC 的 Affine 用 2 个（4 参数）或 3 个（6 参数）控制点 MV
    描述一个 CU 的旋转/缩放 —— 单个平移 MV 表达不了，
    故不能用 MotionVector 顶替。

    ``control_points`` 的顺序即 VTM 的写出顺序：
    左上、右上、左下。4 参数模型下第三点由前两点导出，
    VTM 仍写出三个值 —— 如实保留，不判断哪个是「导出的」。
    """

    model_config = {"frozen": True}

    list_idx: int = Field(ge=0, le=1)
    control_points: tuple[tuple[int, int], ...] = Field(min_length=2, max_length=3)
    """各控制点的 MV，单位 1/4 像素（同 MotionVector 的约定）。"""
    block_x: int = Field(ge=0)
    block_y: int = Field(ge=0)
    block_w: int = Field(gt=0)
    block_h: int = Field(gt=0)
    """控制点挂在哪个 CU 上 —— 渲染时要知道把点画在哪三个角。"""


class BlockInfo(BaseModel):
    """一个宏块（后续标准为 CU/superblock）的信息。

    可为 None 的字段一律在不可得时置 None，UI 显示「不可用」而非 0
    （章程 I.1）。``qp_granularity`` 使「块级 QP」与「退化为 slice QP」
    在类型层面可区分 —— 禁止伪装精度。
    """

    model_config = {"frozen": True}

    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    mb_addr: int | None = None
    mb_type: MbType = MbType.UNKNOWN
    mb_type_raw: int | None = None
    qp: int | None = None
    qp_granularity: QpGranularity = QpGranularity.UNAVAILABLE
    cbp: int | None = None
    intra_pred_mode: int | None = None
    slice_index: int | None = None
    is_skip: bool | None = None
    partitions: tuple[BlockPartition, ...] = ()
    motion_vectors: tuple[MotionVector, ...] = ()
    extra: dict[str, ExtraStat] = Field(default_factory=dict)
    source: SourceKind = SourceKind.FFMPEG_DECODE

    geo_partitions: tuple[GeoPartition, ...] = ()
    """几何划分（VVC 的 GPM）。非 GPM 块为空 —— 见 GeoPartition。"""
    affine_mvs: tuple[AffineMotion, ...] = ()
    """仿射控制点 MV（VVC 的 Affine）。非仿射块为空。"""

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px < self.x + self.width and self.y <= py < self.y + self.height


class BlockInfoSet(BaseModel):
    """一帧的全部逐块信息。

    ``availability`` 非 available 时 ``blocks`` 必须为空 ——
    宁可什么都不画，也不画推测数据（FR-031）。
    """

    model_config = {"frozen": True}

    frame_decode_order: int = Field(ge=0)
    poc: int | None = None
    availability: AvailabilityState = AvailabilityState.UNAVAILABLE_NOT_LOADED
    unavailable_reason_zh: str = ""
    mb_width: int | None = None
    mb_height: int | None = None
    block_size: int = 16
    blocks: tuple[BlockInfo, ...] = ()
    source: SourceKind = SourceKind.FFMPEG_DECODE

    @classmethod
    def unavailable(
        cls,
        frame_decode_order: int,
        state: AvailabilityState,
        reason_zh: str,
    ) -> "BlockInfoSet":
        return cls(
            frame_decode_order=frame_decode_order,
            availability=state,
            unavailable_reason_zh=reason_zh,
        )

    @property
    def ok(self) -> bool:
        return self.availability.ok

    def block_at(self, px: int, py: int) -> BlockInfo | None:
        """按像素坐标反查宏块（FR-030 的命中测试，非 item 命中）。"""
        if not self.ok:
            return None
        if self.mb_width and self.block_size:
            idx = (py // self.block_size) * self.mb_width + (px // self.block_size)
            if 0 <= idx < len(self.blocks):
                candidate = self.blocks[idx]
                if candidate.contains(px, py):
                    return candidate
        for b in self.blocks:
            if b.contains(px, py):
                return b
        return None


# ------------------------------------------------------------ 叠加图元


class FilledRect(BaseModel):
    """着色矩形 —— 宏块类型着色、QP 热力图。"""

    model_config = {"frozen": True}
    shape: Literal["filled_rect"] = "filled_rect"
    x: int
    y: int
    width: int
    height: int
    rgba: Rgba


class BorderPath(BaseModel):
    """边界折线 —— 划分边界、slice 边界。"""

    model_config = {"frozen": True}
    shape: Literal["border_path"] = "border_path"
    points: tuple[tuple[int, int], ...]
    rgba: Rgba
    line_width: float = 1.0
    dashed: bool = False


class Arrow(BaseModel):
    """箭头 —— 运动矢量。"""

    model_config = {"frozen": True}
    shape: Literal["arrow"] = "arrow"
    x0: float
    y0: float
    x1: float
    y1: float
    rgba: Rgba
    head_size: float = 3.0


class LineSegment(BaseModel):
    """线段（v0.1 不使用）—— VTMBMS 的 Line 类型。"""

    model_config = {"frozen": True}
    shape: Literal["line_segment"] = "line_segment"
    x0: float
    y0: float
    x1: float
    y1: float
    rgba: Rgba
    line_width: float = 1.0


class FilledPolygon(BaseModel):
    """填充多边形（v0.1 不使用）—— VVC 的 GPM 几何划分。"""

    model_config = {"frozen": True}
    shape: Literal["filled_polygon"] = "filled_polygon"
    points: tuple[tuple[int, int], ...] = Field(min_length=3, max_length=5)
    rgba: Rgba


class ControlPoints(BaseModel):
    """控制点位移 —— VVC Affine 的控制点 MV（v0.4 P7 启用）。

    每项是 ``(x, y, dx, dy)``：``x``/``y`` 是控制点所在的角点（绝对像素），
    ``dx``/``dy`` 是**该点的位移**（相对量，非终点坐标）——
    渲染时画 ``(x, y) → (x + dx, y + dy)`` 并在 ``(x, y)`` 处点一个圆。

    位移为零的点仍要给出：那是「这个块是仿射编码的」的证据，
    不画就看不出该块与普通平移块的区别。
    """

    model_config = {"frozen": True}
    shape: Literal["control_points"] = "control_points"
    points: tuple[tuple[int, int, int, int], ...]
    rgba: Rgba


OverlayPrimitive = Union[
    FilledRect,
    BorderPath,
    Arrow,
    LineSegment,
    FilledPolygon,
    ControlPoints,
]


class LegendEntry(BaseModel):
    model_config = {"frozen": True}
    label_zh: str
    rgba: Rgba


class ColorMapSpec(BaseModel):
    """连续量的色标定义。"""

    model_config = {"frozen": True}
    min_value: float
    max_value: float
    ramp_name: str = "heat"


class OverlayLegend(BaseModel):
    """图例（FR-029）—— 没有图例的叠加层等于没有意义。"""

    model_config = {"frozen": True}
    title_zh: str
    entries: tuple[LegendEntry, ...] = ()
    colormap: ColorMapSpec | None = None


class BlockOverlay(BaseModel):
    """一个叠加层的渲染数据。**与具体标准解耦**（跨版本不变量 4）。"""

    model_config = {"frozen": True}

    kind: OverlayKind
    frame_decode_order: int = Field(ge=0)
    primitives: tuple[OverlayPrimitive, ...] = ()
    legend: OverlayLegend
    availability: AvailabilityState = AvailabilityState.AVAILABLE
    unavailable_reason_zh: str = ""
    opacity: float = Field(default=0.6, ge=0.0, le=1.0)

    @property
    def ok(self) -> bool:
        return self.availability.ok
