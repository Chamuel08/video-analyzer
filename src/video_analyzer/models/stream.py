"""容器与基本流模型。

``ElementaryStream`` 是跨标准的统一契约（章程 III）：后续标准只扩展
``codec`` / ``format`` 的取值，消费它的 ``syntax/`` 与 ``adapters/``
签名不变。
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

from pydantic import BaseModel, Field

from video_analyzer.models.enums import AvailabilityState, ContainerKind, SourceKind
from video_analyzer.models.issues import AnalysisIssue


class TrackInfo(BaseModel):
    """容器中的一条轨道。"""

    model_config = {"frozen": True}

    index: int = Field(ge=0)
    track_id: int | None = Field(default=None, description="TS 场景为 PID")
    codec: str
    codec_type: str = "video"
    width: int | None = None
    height: int | None = None
    frame_rate: Fraction | None = None
    profile: str | None = None
    level: str | None = None
    pixel_format: str | None = None
    bit_depth: int | None = None
    nb_frames: int | None = Field(default=None, description="容器未记录时为 None")
    is_supported: bool = False

    @property
    def resolution_zh(self) -> str:
        if self.width is None or self.height is None:
            return "未知"
        return f"{self.width}x{self.height}"

    @property
    def frame_rate_str(self) -> str:
        return str(self.frame_rate) if self.frame_rate else "-"


class MediaSource(BaseModel):
    """用户打开的输入文件。"""

    model_config = {"frozen": True}

    path: Path
    container: ContainerKind
    size_bytes: int = Field(ge=0)
    duration_sec: float | None = Field(default=None, description="裸流为 None，不伪造")
    tracks: tuple[TrackInfo, ...] = ()
    source: SourceKind = SourceKind.FFMPEG_PROBE
    issues: tuple[AnalysisIssue, ...] = ()

    @property
    def video_tracks(self) -> list[TrackInfo]:
        return [t for t in self.tracks if t.codec_type == "video"]

    def default_video_track(self) -> TrackInfo | None:
        """首个受支持的视频轨；无则返回首个视频轨；再无则 None。"""
        vids = self.video_tracks
        for t in vids:
            if t.is_supported:
                return t
        return vids[0] if vids else None


class StreamTimestamps(BaseModel):
    """逐帧时间戳。

    **裸流场景 availability 为 unavailable_unsupported，pts/dts 为 None**
    —— 章程 I.1 禁止填 0 冒充「时间戳从零开始」（FR-005）。
    """

    model_config = {"frozen": True}

    availability: AvailabilityState = AvailabilityState.UNAVAILABLE_NOT_LOADED
    pts_list: tuple[int, ...] | None = None
    dts_list: tuple[int, ...] | None = None
    time_base: Fraction | None = None
    reason_zh: str = ""

    @classmethod
    def unavailable(cls, reason_zh: str) -> "StreamTimestamps":
        return cls(
            availability=AvailabilityState.UNAVAILABLE_UNSUPPORTED,
            reason_zh=reason_zh,
        )

    def pts_at(self, index: int) -> int | None:
        if not self.availability.ok or self.pts_list is None:
            return None
        if 0 <= index < len(self.pts_list):
            return self.pts_list[index]
        return None

    def dts_at(self, index: int) -> int | None:
        if not self.availability.ok or self.dts_list is None:
            return None
        if 0 <= index < len(self.dts_list):
            return self.dts_list[index]
        return None


class ElementaryStream(BaseModel):
    """抽取出的视频基本流 —— 跨标准统一契约（章程 III）。"""

    model_config = {"frozen": True}

    codec: str = Field(description="h264（v0.1）；后续扩展 hevc/av1/vvc")
    format: str = Field(default="annexb", description="annexb 或 obu")
    data_path: Path
    size_bytes: int = Field(ge=0)
    extradata: bytes | None = Field(default=None, description="原容器 extradata，保留原始形态")
    timestamps: StreamTimestamps = Field(default_factory=StreamTimestamps)
    origin_track: int | None = None
    container_issues: tuple[AnalysisIssue, ...] = ()

    def read_bytes(self) -> bytes:
        return self.data_path.read_bytes()
