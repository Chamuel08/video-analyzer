"""按 codec 分派语法层实现。

**存在理由**：v0.1 的 core/ 直接 import 了 `syntax.h264.*`，
接入 HEVC 时若在每处加 `if codec == "hevc"`，四个标准做完会有一堆分支。
此处集中分派，core/ 只依赖本模块。

新增标准 = 在 `_CODECS` 加一条，core/ 不动 —— 这是 v0.2 SC-204
（`gui/`+`core/` 改动 ≤ 200 行）能达成的关键。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Protocol


class SyntaxBackend(Protocol):
    """一个标准的语法层实现需提供的接口。"""

    def parse_stream(
        self, data: bytes, *, parse_slices: bool = True, slice_headers: bool = True
    ) -> Any: ...

    def analyze_tools(self, result: Any) -> Any: ...


@dataclass(frozen=True)
class CodecSyntax:
    """一个标准的语法层入口集合。"""

    codec: str
    parse_stream: Callable[..., Any]
    analyze_tools: Callable[[Any], Any]
    compute_poc: Callable[..., int | None]
    """POC 计算 —— 签名因标准而异，故用统一的关键字参数形式。"""
    poc_state_factory: Callable[[], Any]


def _h264() -> CodecSyntax:
    from video_analyzer.syntax.h264.parser import parse_stream
    from video_analyzer.syntax.h264.poc import PocState, compute_poc
    from video_analyzer.syntax.h264.tools import analyze_tools

    def _poc(*, header, sps, state, is_idr, nal_ref_idc, **_kw):
        return compute_poc(
            header, sps, state, is_idr=is_idr, nal_ref_idc=nal_ref_idc
        )

    return CodecSyntax(
        codec="h264",
        parse_stream=parse_stream,
        analyze_tools=analyze_tools,
        compute_poc=_poc,
        poc_state_factory=PocState,
    )


def _hevc() -> CodecSyntax:
    from video_analyzer.syntax.hevc.parser import parse_stream
    from video_analyzer.syntax.hevc.poc import HevcPocState, compute_poc
    from video_analyzer.syntax.hevc.tools import analyze_tools

    def _poc(*, header, sps, state, is_idr, nal_type=0, **_kw):
        return compute_poc(header, sps, state, nal_type=nal_type)

    return CodecSyntax(
        codec="hevc",
        parse_stream=parse_stream,
        analyze_tools=analyze_tools,
        compute_poc=_poc,
        poc_state_factory=HevcPocState,
    )


_CODECS: dict[str, Callable[[], CodecSyntax]] = {
    "h264": _h264,
    "hevc": _hevc,
}

_cache: dict[str, CodecSyntax] = {}


def supported_codecs() -> frozenset[str]:
    return frozenset(_CODECS)


def get(codec: str) -> CodecSyntax:
    """取指定标准的语法层入口。

    :raises UnsupportedCodec: 该标准尚未实现
    """
    if codec in _cache:
        return _cache[codec]
    factory = _CODECS.get(codec)
    if factory is None:
        raise UnsupportedCodec(
            f"暂不支持的编码：{codec}（已支持 {'、'.join(sorted(_CODECS))}）"
        )
    backend = factory()
    _cache[codec] = backend
    return backend


class UnsupportedCodec(Exception):
    def __init__(self, message_zh: str) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh
