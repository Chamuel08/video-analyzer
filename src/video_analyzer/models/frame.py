"""帧索引与解码结果。

``FrameIndexEntry`` 由索引阶段产出（只扫 NAL + 解析 slice header，不解码），
``DecodedFrame`` 由像素层按需产出。二者分离是章程 II 与 VI 的落点。
"""

from __future__ import annotations

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from video_analyzer.models.enums import AvailabilityState, FrameType, SourceKind


class FrameIndexEntry(BaseModel):
    """一帧（访问单元）的索引项。索引完成后不可变。"""

    model_config = {"frozen": True}

    decode_order: int = Field(ge=0)
    display_order: int | None = Field(
        default=None, description="全流索引完成后才能填（依赖 POC 排序）"
    )
    poc: int | None = None
    frame_type: FrameType = FrameType.UNKNOWN
    is_idr: bool = False
    is_reference: bool | None = None

    byte_offset: int = Field(ge=0, description="该 AU 在 ES 中的起始字节偏移")
    size_bytes: int = Field(ge=0)
    nal_indices: tuple[int, ...] = ()

    slice_count: int = Field(default=1, ge=0)
    slice_qp: float | None = Field(
        default=None, description="多 slice 时为均值；不可得为 None"
    )

    pts: int | None = None
    dts: int | None = None

    sps_ref: tuple[int, int] | None = Field(
        default=None, description="(ps_id, version) —— 不是仅 ps_id"
    )
    pps_ref: tuple[int, int] | None = None

    @property
    def is_intra(self) -> bool:
        return self.frame_type is FrameType.I

    def label_zh(self) -> str:
        idr = " IDR" if self.is_idr else ""
        return f"{self.frame_type.value}{idr}"


class DecodedFrame(BaseModel):
    """一帧解码结果。

    解码失败时 ``availability`` 非 available 且 ``planes`` 为空 ——
    **不返回黑帧冒充成功**（章程 I.1、FR-025）。
    """

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    decode_order: int = Field(ge=0)
    availability: AvailabilityState = AvailabilityState.UNAVAILABLE_NOT_LOADED
    width: int = 0
    height: int = 0
    bit_depth: int = 8
    pixel_format: str = ""
    planes: tuple[np.ndarray, ...] = ()
    error_zh: str = ""
    source: SourceKind = SourceKind.FFMPEG_DECODE

    @classmethod
    def failed(
        cls,
        decode_order: int,
        error_zh: str,
        *,
        state: AvailabilityState = AvailabilityState.UNAVAILABLE_DECODE_FAILED,
    ) -> "DecodedFrame":
        return cls(decode_order=decode_order, availability=state, error_zh=error_zh)

    @property
    def ok(self) -> bool:
        return self.availability.ok and bool(self.planes)

    def pixel_yuv(self, x: int, y: int) -> tuple[int, int, int] | None:
        """取指定亮度坐标的 Y/U/V 值（FR-024）。越界或不可用返回 None。"""
        if not self.ok:
            return None
        if not (0 <= x < self.width and 0 <= y < self.height):
            return None
        luma = self.planes[0]
        yv = int(luma[y, x])
        if len(self.planes) < 3:
            return (yv, 0, 0) if self.pixel_format.startswith("gray") else (yv, 0, 0)
        # 色度按平面自身尺寸缩放，兼容 420/422/444
        u_plane, v_plane = self.planes[1], self.planes[2]
        cy = min(y * u_plane.shape[0] // self.height, u_plane.shape[0] - 1)
        cx = min(x * u_plane.shape[1] // self.width, u_plane.shape[1] - 1)
        return (yv, int(u_plane[cy, cx]), int(v_plane[cy, cx]))
