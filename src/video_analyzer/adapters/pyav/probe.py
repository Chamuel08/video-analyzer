"""容器与轨道探测（PyAV 实现）。

替代 ffprobe 子进程。产出与 ``adapters/ffmpeg/probe.py`` 完全相同的模型 ——
两者可互换，由 registry 按可用性选择（章程 IV）。

选 PyAV 作首选实现的理由：PyAV 自带完整的 libav* 动态库
（``av/.dylibs/`` 下 28 个 dylib，用 @loader_path 定位），
无需用户机器上有 ffmpeg，故打包成 app 后开箱即用。
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

from video_analyzer.models.enums import ContainerKind, SourceKind
from video_analyzer.models.stream import MediaSource, TrackInfo

SUPPORTED_CODECS = frozenset({"h264", "hevc", "av1", "vvc"})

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


class ProbeError(Exception):
    """探测失败。"""

    def __init__(self, message_zh: str) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh


def _container_kind(format_name: str) -> ContainerKind:
    if format_name in _FORMAT_MAP:
        return _FORMAT_MAP[format_name]
    for key, kind in _FORMAT_MAP.items():
        if format_name in key.split(","):
            return kind
    return ContainerKind.UNKNOWN


def _bit_depth(codec_ctx) -> int | None:
    fmt = getattr(codec_ctx, "format", None)
    name = getattr(fmt, "name", "") or ""
    if "p10" in name:
        return 10
    if "p12" in name:
        return 12
    if name:
        return 8
    return None


def _level_from_extradata(codec_ctx) -> str | None:
    """取 level_idc。PyAV 不暴露该字段，故从 extradata 解。

    两种 extradata 形态：

    * **avcC**（MP4/MKV）—— 第 4 字节即 level_idc
      （ISO/IEC 14496-15 §5.2.4.1：version/profile/compat/level）
    * **Annex-B**（TS/裸流）—— extradata 是 SPS/PPS 的起始码序列，
      用自研解析器读 SPS 的 level_idc

    两者都拿不到时返回 None，UI 显示「-」。真正的 level 在语法层
    解析 SPS 后必然可得，轨道信息只是概览。
    """
    extradata = getattr(codec_ctx, "extradata", None)
    if not extradata or len(extradata) < 4:
        return None

    if extradata[0] == 1:  # avcC
        return str(extradata[3])

    # Annex-B：找 SPS NAL 并解析
    try:
        from video_analyzer.syntax.h264.sps import parse_sps
        from video_analyzer.syntax.nal_scanner import scan

        for nal in scan(bytes(extradata)):
            if nal.nal_type == 7:
                sps = parse_sps(nal.rbsp_body(bytes(extradata)), 0)
                return str(sps.level_idc)
    except Exception:  # noqa: BLE001 — 探测阶段不因此失败
        return None
    return None


def _codec_name(codec_ctx) -> str:
    """取规范编码名。

    PyAV 的 `codec_context.name` 给的是**解码器名**（如 libdav1d、
    libopenh264），而我们按编码名分派（av1、h264）。
    `codec.canonical_name` 才是规范名。
    """
    if codec_ctx is None:
        return ""
    codec = getattr(codec_ctx, "codec", None)
    canonical = getattr(codec, "canonical_name", None) if codec else None
    return (canonical or codec_ctx.name or "").lower()


def _track_from_stream(stream) -> TrackInfo:
    cc = stream.codec_context
    codec = _codec_name(cc)
    stream_type = stream.type or ""

    width = height = None
    profile = pixel_format = None
    if stream_type == "video" and cc is not None:
        width = cc.width or None
        height = cc.height or None
        profile = cc.profile
        fmt = getattr(cc, "format", None)
        pixel_format = getattr(fmt, "name", None)

    # average_rate 只在视频流上有 —— 音频流访问会抛 AttributeError
    frame_rate = None
    if stream_type == "video":
        rate = getattr(stream, "average_rate", None) or getattr(
            stream, "base_rate", None
        )
        frame_rate = Fraction(rate) if rate else None

    # level：PyAV 不暴露该字段（CodecContext 与 Stream 都没有）。
    # 从 avcC extradata 解 —— 其第 4 字节即 level_idc。
    # 取不到时为 None，UI 显示「-」而非猜一个值（章程 I.1）。
    level = _level_from_extradata(cc) if stream_type == "video" else None

    return TrackInfo(
        index=stream.index,
        track_id=getattr(stream, "id", None) or None,
        codec=codec,
        codec_type=stream_type,
        width=width,
        height=height,
        frame_rate=frame_rate,
        profile=profile,
        level=level,
        pixel_format=pixel_format,
        bit_depth=_bit_depth(cc) if stream_type == "video" else None,
        # frames 为 0 表示容器未记录 —— 转 None，不填 0（章程 I.1）
        nb_frames=stream.frames or None,
        is_supported=stream_type == "video" and codec in SUPPORTED_CODECS,
    )


def probe_media(path: Path) -> MediaSource:
    """探测输入文件（FR-002）。

    :raises ProbeError: 无法打开或识别
    """
    try:
        import av
    except ImportError as exc:  # pragma: no cover
        raise ProbeError(f"PyAV 不可用：{exc}") from exc

    try:
        container = av.open(str(path))
    except Exception as exc:  # noqa: BLE001 — PyAV 抛多种异常
        raise ProbeError(f"无法打开输入：{exc}") from exc

    try:
        duration = (
            float(container.duration) / av.time_base if container.duration else None
        )
        tracks = tuple(_track_from_stream(s) for s in container.streams)

        # PyAV 对某些容器/编码组合拿不到 codec_context（实测
        # Matroska 里的 VVC：codec_context 为 None，stream.codec 也是）。
        # 此时 codec 名为空串，轨道会被误判为「不支持」——
        # 抛 ProbeError 让 backend 回退到 ffprobe（它认得），
        # 而不是报一个错误的「暂不支持」（章程 I.1）。
        video = [t for t in tracks if t.codec_type == "video"]
        if video and all(not t.codec for t in video):
            raise ProbeError(
                f"PyAV 无法识别 {container.format.name} 容器中的视频编码"
            )

        return MediaSource(
            path=path,
            container=_container_kind(container.format.name),
            size_bytes=path.stat().st_size,
            duration_sec=duration,
            tracks=tracks,
            source=SourceKind.FFMPEG_PROBE,
        )
    finally:
        container.close()


def probe_frame_timestamps(
    path: Path, *, track_index: int = 0
) -> tuple[list[int | None], list[int | None]]:
    """取逐帧 PTS/DTS（FR-005）。缺失填 None，不填 0。"""
    import av

    container = av.open(str(path))
    try:
        streams = [s for s in container.streams if s.type == "video"]
        if not streams:
            return [], []
        stream = streams[min(track_index, len(streams) - 1)]
        pts: list[int | None] = []
        dts: list[int | None] = []
        for packet in container.demux(stream):
            if packet.pts is None and packet.dts is None:
                continue  # flush 包
            pts.append(packet.pts)
            dts.append(packet.dts)
        return pts, dts
    finally:
        container.close()
