"""ffprobe 封装 —— 容器与轨道信息（T030）。

一律用 ``-of json``（章程 IV.4：主数据通路必须结构化）。
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

from video_analyzer.adapters.ffmpeg.runner import CancelToken, run_json
from video_analyzer.models.enums import ContainerKind, SourceKind
from video_analyzer.models.stream import MediaSource, TrackInfo

SUPPORTED_CODECS = frozenset({"h264", "hevc", "av1", "vvc"})
"""v0.1 支持的编码。后续版本扩展此集合。"""

_FORMAT_MAP: dict[str, ContainerKind] = {
    "mov,mp4,m4a,3gp,3g2,mj2": ContainerKind.MP4,
    "mpegts": ContainerKind.MPEGTS,
    "matroska,webm": ContainerKind.MATROSKA,
    # 裸 Annex-B 流：ffmpeg/PyAV 用编码名作 format 名
    "h264": ContainerKind.RAW_ANNEXB,
    "hevc": ContainerKind.RAW_ANNEXB,
    "obu": ContainerKind.RAW_ANNEXB,
    "av1": ContainerKind.RAW_ANNEXB,
    "vvc": ContainerKind.RAW_ANNEXB,
    "ivf": ContainerKind.IVF,
}


def _container_kind(format_name: str) -> ContainerKind:
    if format_name in _FORMAT_MAP:
        return _FORMAT_MAP[format_name]
    for key, kind in _FORMAT_MAP.items():
        if format_name in key.split(","):
            return kind
    return ContainerKind.UNKNOWN


def _parse_fraction(text: str | None) -> Fraction | None:
    """解析 ffprobe 的 "25/1" 形式。``0/0`` 表示未知 → None（不填 0）。"""
    if not text or "/" not in text:
        return None
    num, den = text.split("/", 1)
    try:
        n, d = int(num), int(den)
    except ValueError:
        return None
    if d == 0 or n == 0:
        return None
    return Fraction(n, d)


def _parse_int(value) -> int | None:
    """ffprobe 缺失字段返回 "N/A" 或不存在 —— 一律 None，不填 0。"""
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_track_id(value) -> int | None:
    """TS 的 stream id 是十六进制字符串（如 "0x101"）。"""
    if value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    try:
        return int(text, 16) if text.lower().startswith("0x") else int(text)
    except ValueError:
        return None


def _bit_depth(stream: dict) -> int | None:
    depth = _parse_int(stream.get("bits_per_raw_sample"))
    if depth:
        return depth
    pix_fmt = stream.get("pix_fmt") or ""
    if "p10" in pix_fmt:
        return 10
    if "p12" in pix_fmt:
        return 12
    if pix_fmt:
        return 8
    return None


def _track_from_stream(stream: dict) -> TrackInfo:
    codec = (stream.get("codec_name") or "").lower()
    codec_type = (stream.get("codec_type") or "").lower()
    return TrackInfo(
        index=_parse_int(stream.get("index")) or 0,
        track_id=_parse_track_id(stream.get("id")),
        codec=codec,
        codec_type=codec_type,
        width=_parse_int(stream.get("width")),
        height=_parse_int(stream.get("height")),
        frame_rate=_parse_fraction(stream.get("avg_frame_rate"))
        or _parse_fraction(stream.get("r_frame_rate")),
        profile=stream.get("profile"),
        level=str(stream["level"]) if stream.get("level") not in (None, -99) else None,
        pixel_format=stream.get("pix_fmt"),
        bit_depth=_bit_depth(stream),
        nb_frames=_parse_int(stream.get("nb_frames")),
        is_supported=codec_type == "video" and codec in SUPPORTED_CODECS,
    )


def probe_media(path: Path, *, cancel: CancelToken | None = None) -> MediaSource:
    """探测输入文件的容器与轨道信息（FR-002）。

    :raises ExternalToolError: ffprobe 不可用或输入无法识别
    """
    data = run_json(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ],
        cancel=cancel,
    )
    fmt = data.get("format", {})
    streams = data.get("streams", [])

    duration = fmt.get("duration")
    try:
        duration_sec = float(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration_sec = None

    return MediaSource(
        path=path,
        container=_container_kind(fmt.get("format_name", "")),
        size_bytes=_parse_int(fmt.get("size")) or path.stat().st_size,
        duration_sec=duration_sec,
        tracks=tuple(_track_from_stream(s) for s in streams),
        source=SourceKind.FFMPEG_PROBE,
    )


def probe_frame_timestamps(
    path: Path,
    *,
    track_index: int = 0,
    cancel: CancelToken | None = None,
) -> tuple[list[int | None], list[int | None]]:
    """取逐帧 PTS/DTS（FR-005）。缺失的帧填 None，不填 0。"""
    data = run_json(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            f"v:{track_index}",
            "-show_entries",
            "packet=pts,dts",
            "-of",
            "json",
            str(path),
        ],
        cancel=cancel,
    )
    pts: list[int | None] = []
    dts: list[int | None] = []
    for pkt in data.get("packets", []):
        pts.append(_parse_int(pkt.get("pts")))
        dts.append(_parse_int(pkt.get("dts")))
    return pts, dts
