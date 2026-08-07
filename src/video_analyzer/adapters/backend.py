r"""后端选择（PyAV 优先，子进程 fallback）。

两套实现产出**完全相同的模型**，实测：

* 容器探测 —— 四种视频输入零字段差异
* ES 抽取 —— MP4/TS/MKV 字节完全一致
* 像素解码 —— 逐像素一致（含 10-bit、4:2:2）

**PyAV 优先**的理由：它自带完整的 libav\* 动态库
（``av/.dylibs/`` 下 28 个，用 @loader_path 定位），
故打包成 app 后无需用户机器上有 ffmpeg —— 这是可分发的前提。

子进程实现保留作 fallback：PyAV 装不上时（源码编译失败等）
仍能用系统 ffmpeg 工作。

``trace_headers`` 是唯一无法用 PyAV 替代的功能（它是 ffmpeg CLI 的
bsf 特性），但那只在 SC-004 的测试里用，不影响分发。
"""

from __future__ import annotations

from enum import Enum


class Backend(str, Enum):
    PYAV = "pyav"
    SUBPROCESS = "subprocess"


def _pyav_ok() -> bool:
    try:
        import av  # noqa: F401
    except ImportError:
        return False
    return True


def select_backend(prefer: Backend | None = None) -> Backend:
    """选择后端。

    :param prefer: 强制指定（测试与诊断用）；None 表示自动
    """
    if prefer is Backend.SUBPROCESS:
        return Backend.SUBPROCESS
    if prefer is Backend.PYAV:
        return Backend.PYAV
    return Backend.PYAV if _pyav_ok() else Backend.SUBPROCESS


# ---------------------------------------------------------------- 探测


def probe_media(path, *, backend: Backend | None = None, cancel=None):
    if select_backend(backend) is Backend.PYAV:
        from video_analyzer.adapters.pyav.probe import ProbeError, probe_media as fn

        try:
            return fn(path)
        except ProbeError as exc:
            # **真回退到 ffprobe**，而非把错误直接抛给调用方。
            # PyAV 对某些容器/编码组合拿不到 codec（实测 Matroska
            # 里的 VVC），而 ffprobe 认得 —— 原实现在此处放弃，
            # 用户会看到一个本可避免的「不支持」。
            from video_analyzer.adapters.ffmpeg.probe import probe_media as ff
            from video_analyzer.adapters.ffmpeg.runner import ExternalToolError

            try:
                return ff(path, cancel=cancel)
            except ExternalToolError:
                # 两个后端都失败：报 PyAV 的原因（更具体）
                raise ExternalToolError(exc.message_zh, argv=["pyav"]) from exc

    from video_analyzer.adapters.ffmpeg.probe import probe_media as fn

    return fn(path, cancel=cancel)


def probe_frame_timestamps(
    path, *, track_index: int = 0, backend: Backend | None = None, cancel=None
):
    if select_backend(backend) is Backend.PYAV:
        from video_analyzer.adapters.pyav.probe import probe_frame_timestamps as fn

        return fn(path, track_index=track_index)

    from video_analyzer.adapters.ffmpeg.probe import probe_frame_timestamps as fn

    return fn(path, track_index=track_index, cancel=cancel)


# ---------------------------------------------------------------- 抽取


def supported_codecs(*, backend: Backend | None = None) -> frozenset[str]:
    if select_backend(backend) is Backend.PYAV:
        from video_analyzer.adapters.pyav.extract import supported_codecs as fn
    else:
        from video_analyzer.adapters.ffmpeg.extract import supported_codecs as fn
    return fn()


def extract_annexb(
    source_path,
    track_index: int,
    codec: str,
    out_path,
    *,
    backend: Backend | None = None,
    cancel=None,
) -> None:
    if select_backend(backend) is Backend.PYAV:
        from video_analyzer.adapters.pyav.extract import (
            ExtractError,
            extract_annexb as fn,
        )

        try:
            fn(source_path, track_index, codec, out_path, cancel=cancel)
            return
        except ExtractError as exc:
            # 真回退到 ffmpeg 子进程，同 probe_media 的理由 ——
            # PyAV 处理不了某些容器/编码组合（实测 Matroska + VVC
            # 报 Errno 22），而 ffmpeg CLI 能正常抽取。
            from video_analyzer.adapters.ffmpeg.extract import (
                extract_annexb as ff,
            )
            from video_analyzer.adapters.ffmpeg.runner import ExternalToolError

            try:
                ff(source_path, track_index, codec, out_path, cancel=cancel)
                return
            except ExternalToolError:
                raise ExternalToolError(exc.message_zh, argv=["pyav"]) from exc

    from video_analyzer.adapters.ffmpeg.extract import extract_annexb as fn

    fn(source_path, track_index, codec, out_path, cancel=cancel)


# ---------------------------------------------------------------- 解码


def decode_range(
    es_path,
    *,
    start_frame: int,
    count: int,
    width: int,
    height: int,
    pix_fmt: str = "yuv420p",
    backend: Backend | None = None,
    cancel=None,
):
    if select_backend(backend) is Backend.PYAV:
        from video_analyzer.adapters.pyav.decode import decode_range as fn
    else:
        from video_analyzer.adapters.ffmpeg.decode import decode_range as fn

    return fn(
        es_path,
        start_frame=start_frame,
        count=count,
        width=width,
        height=height,
        pix_fmt=pix_fmt,
        cancel=cancel,
    )
