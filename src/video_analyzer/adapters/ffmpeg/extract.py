"""ES 抽取的 ffmpeg 调用（章程 IV.1：命令行构造只在 adapters/ 内）。

demux 层负责「决定抽哪一路、产出什么契约」，
本模块负责「怎么让 ffmpeg 干这件事」。
"""

from __future__ import annotations

from pathlib import Path

from video_analyzer.adapters.ffmpeg.runner import CancelToken, run

_BSF_BY_CODEC = {
    "h264": "h264_mp4toannexb",
    "hevc": "hevc_mp4toannexb",
    # AV1 的 OBU 在容器里已是标准形式，无需 bsf 转换 ——
    # 但需要一个占位以通过 supported_codecs 检查
    "av1": None,
    "vvc": "vvc_mp4toannexb",
}

EXTRACT_TIMEOUT = 600.0
"""长流转封装可能耗时；给足预算但不无限等。"""


def supported_codecs() -> frozenset[str]:
    return frozenset(_BSF_BY_CODEC)


def extract_annexb(
    source_path: Path,
    track_index: int,
    codec: str,
    out_path: Path,
    *,
    cancel: CancelToken | None = None,
) -> None:
    """把指定轨道转封装为 Annex-B ES 文件。

    :raises KeyError: codec 无对应的 bsf
    :raises ExternalToolError: ffmpeg 执行失败
    """
    bsf = _BSF_BY_CODEC[codec]
    run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source_path),
            "-map",
            f"0:{track_index}",
            "-c",
            "copy",
            "-bsf:v",
            bsf,
            "-f",
            codec,
            str(out_path),
        ],
        cancel=cancel,
        timeout=EXTRACT_TIMEOUT,
    )
