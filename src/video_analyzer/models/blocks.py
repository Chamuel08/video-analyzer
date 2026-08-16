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

from collections.abc import Sequence
from typing import Annotated, Literal, Union

from pydantic import BaseModel, BeforeValidator, Field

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


class BlockSequence(Sequence):
    """`BlockInfo` 的序列视图，底层是 `BlockArray`（v0.6）。

    实现 `Sequence` 协议使消费方零改动：`for b in blocks`、
    `blocks[i]`、`len(blocks)`、切片都照常。

    **每次索引都新构造一个 `BlockInfo`** —— 这是有意的：
    实测「反复造/弃同样对象时 RSS 稳定不涨」，即瞬时的 pydantic
    对象不会累积。故视图用完即弃，真正的存储是那个 37 字节/块的数组。

    热路径（叠加层构造）**不该走这里** —— 用
    `array.column(name)` 按列批量取，见 `core/overlay_builder._columns`。
    UHD 一帧 32400 块时逐块构造视图实测让耗时涨 37%。
    """

    __slots__ = ("_array",)

    def __init__(self, array) -> None:
        self._array = array

    def __len__(self) -> int:
        return len(self._array)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return tuple(
                self._array.view(i) for i in range(*index.indices(len(self)))
            )
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        return self._array.view(index)

    @property
    def array(self):
        """底层数组 —— 供热路径按列批量取用（见 `BlockArray.column`）。"""
        return self._array

    @classmethod
    def __get_pydantic_core_schema__(cls, _source, _handler):
        """告诉 pydantic 如何校验本类型。

        用 `is_instance_of` 而非 `arbitrary_types_allowed=True` ——
        后者是模型级开关，会让**该模型的全部字段**放弃校验。
        这里只给这一个类型开口子。

        `_coerce_blocks` 已由 `BeforeValidator` 在此之前跑过，
        故到这一步值必定已是 `BlockSequence`。
        """
        from pydantic_core import core_schema

        return core_schema.is_instance_schema(cls)

    def __eq__(self, other) -> bool:
        # 与 tuple 可比 —— 既有测试大量用 `blocks == (...)` 与 `blocks == ()`
        if isinstance(other, BlockSequence):
            return len(self) == len(other) and all(
                a == b for a, b in zip(self, other)
            )
        if isinstance(other, (tuple, list)):
            return len(self) == len(other) and all(
                a == b for a, b in zip(self, other)
            )
        return NotImplemented

    def __repr__(self) -> str:
        return f"BlockSequence({len(self)} blocks)"


def _coerce_blocks(value) -> BlockSequence:
    """把 `tuple[BlockInfo, ...]` 转存进 `BlockArray`。

    adapter 仍产出 `BlockInfo` 元组 —— 转存在此发生，
    故四个 adapter 的构造代码不用改（SC-602）。
    """
    from video_analyzer.models.block_array import BlockArray

    if isinstance(value, BlockSequence):
        return value
    items = tuple(value)
    array = BlockArray(len(items))
    for i, block in enumerate(items):
        array.set_block(i, block)
    # finish() 把累积的 MV 压成数组并建偏移索引 —— 不调用则 MV 取不到
    return BlockSequence(array.finish())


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
    source: SourceKind = SourceKind.FFMPEG_DECODE

    blocks: Annotated[
        BlockSequence,
        BeforeValidator(_coerce_blocks),
    ] = ()
    """逐块信息。

    **对外是序列，内部可能是数组**（v0.6）：传入 `tuple[BlockInfo, ...]`
    时会转存进 `BlockArray`，而 `blocks[i]` 按需构造 `BlockInfo` 视图。
    消费方看到的行为不变 —— 可迭代、可索引、有 `len()`。

    为什么这样做：pydantic 的 `BlockInfo` 每实例约 2.6KB，
    1080p 20 帧就 404MB；数组式同样数据 25MB（1/16，每块 161B）。
    """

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
        if not self.ok or not len(self.blocks):
            return None
        if self.mb_width and self.block_size:
            idx = (py // self.block_size) * self.mb_width + (px // self.block_size)
            if 0 <= idx < len(self.blocks):
                candidate = self.blocks[idx]
                if candidate.contains(px, py):
                    return candidate
        # 退化为全扫时走**向量化**路径 —— 这是 GUI 每次鼠标移动都调的热路径，
        # 逐块构造视图再比较会在 8160 块的帧上产生 8160 个临时对象。
        found = self.blocks.array.index_at(px, py)
        return self.blocks[found] if found is not None else None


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
