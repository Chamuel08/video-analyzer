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
    is_irap: Callable[..., bool]
    """随机访问点判定。

    原先硬编码在 `core/index_builder.py`（H.264 看 nal_type==5、
    HEVC 看 16–23），AV1 接入时那套判定直接失效 —— AV1 的
    `nal_type` 返回 OBU_FRAME(6)，关键帧永远判不出来。

    判定依据因标准而异（NAL 类型 / OBU 帧类型），属语法层知识，
    故收进本协议。core/ 只调用，不再认识具体标准。
    """


def _h264() -> CodecSyntax:
    from video_analyzer.syntax.h264.parser import parse_stream
    from video_analyzer.syntax.h264.poc import PocState, compute_poc
    from video_analyzer.syntax.h264.tools import analyze_tools

    def _poc(*, header, sps, state, is_idr, nal_ref_idc, **_kw):
        return compute_poc(
            header, sps, state, is_idr=is_idr, nal_ref_idc=nal_ref_idc
        )

    def _irap(*, nal_type, **_kw) -> bool:
        """H.264：IDR 是 nal_unit_type == 5。"""
        return nal_type == 5

    return CodecSyntax(
        codec="h264",
        parse_stream=parse_stream,
        analyze_tools=analyze_tools,
        compute_poc=_poc,
        poc_state_factory=PocState,
        is_irap=_irap,
    )


def _hevc() -> CodecSyntax:
    from video_analyzer.syntax.hevc.parser import parse_stream
    from video_analyzer.syntax.hevc.poc import HevcPocState, compute_poc
    from video_analyzer.syntax.hevc.tools import analyze_tools

    def _poc(*, header, sps, state, is_idr, nal_type=0, **_kw):
        return compute_poc(header, sps, state, nal_type=nal_type)

    def _irap(*, nal_type, **_kw) -> bool:
        """HEVC：IRAP 是 nal_unit_type 16–23（BLA/IDR/CRA）。"""
        return 16 <= nal_type <= 23

    return CodecSyntax(
        codec="hevc",
        parse_stream=parse_stream,
        analyze_tools=analyze_tools,
        compute_poc=_poc,
        poc_state_factory=HevcPocState,
        is_irap=_irap,
    )


def _av1() -> CodecSyntax:
    from video_analyzer.syntax.av1.parser import KEY_FRAME, parse_stream
    from video_analyzer.syntax.av1.tools import analyze_tools

    class _Av1DisplayOrderState:
        """AV1 的「POC」= 时间单元序号。

        AV1 没有 POC 语法元素 —— 它的显示顺序**就是**时间单元在流中的
        出现顺序（含 show_existing_frame 的重显单元）。参考帧的重排序
        由 show_existing_frame 显式表达，而非像 H.26x 那样靠 POC 排序。

        故这里发递增序号：`assign_display_order` 按它排序后得到恒等映射，
        即「显示顺序 = 解码顺序」。这不是占位实现 ——
        对 AV1 而言这就是正确答案（SC-304）。
        """

        def __init__(self) -> None:
            self.counter = -1

        def next(self) -> int:
            self.counter += 1
            return self.counter

        def reset(self) -> None:
            """关键帧不重置计数器。

            H.26x 的 POC 在 IDR 处归零，故 assign_display_order 要按段排序。
            AV1 的时间单元序号是全流单调的，重置会让第二个 GOP 的序号
            与第一个重叠，显示顺序就错了。
            """

    def _poc(*, state, **_kw):
        return state.next()

    def _irap(*, header, **_kw) -> bool:
        """AV1：关键帧看 frame_type，不看 OBU 类型。

        `ParsedFrame.header` 返回自身，其 `frame_type_raw` 为 KEY_FRAME
        且非 show_existing_frame 时才是随机访问点 ——
        重显帧不含新数据，不能作跳转入口。
        """
        if getattr(header, "show_existing_frame", False):
            return False
        return getattr(header, "frame_type_raw", None) == KEY_FRAME

    return CodecSyntax(
        codec="av1",
        parse_stream=parse_stream,
        analyze_tools=analyze_tools,
        compute_poc=_poc,
        poc_state_factory=_Av1DisplayOrderState,
        is_irap=_irap,
    )


def _vvc() -> CodecSyntax:
    from video_analyzer.syntax.vvc.parser import parse_stream
    from video_analyzer.syntax.vvc.tools import analyze_tools

    class _VvcPocState:
        """VVC 的 POC 与 HEVC 同构：MSB 累积 + LSB。

        当前只解出 ph_pic_order_cnt_lsb（PH 内嵌形式），
        MSB 推导需要参考图像状态机 —— 尚未实现，故发 LSB 序号。
        """

        def __init__(self) -> None:
            self.prev_lsb = 0
            self.msb = 0

        def reset(self) -> None:
            self.prev_lsb = 0
            self.msb = 0

    def _poc(*, header, sps, state, **_kw):
        """POC = ph_pic_order_cnt_lsb（暂不推导 MSB）。

        **范围限定**：完整的 POC 推导需要 MSB 状态机
        （§8.3.1，依赖参考图像集）。当前流的 20 帧在单个 LSB 周期内，
        LSB 已足够唯一标识。超出一个周期的流会出现显示顺序错乱 ——
        届时补 MSB 推导。不假装已经正确（章程 I.1）。
        """
        return getattr(header, "ph_pic_order_cnt_lsb", None)

    def _irap(*, nal_type, **_kw) -> bool:
        """VVC：IDR_W_RADL(7) / IDR_N_LP(8) / CRA(9)。

        GDR(10) 不算 —— 见 nal_scanner.VVC_IRAP_TYPES。
        """
        return nal_type in (7, 8, 9)

    return CodecSyntax(
        codec="vvc",
        parse_stream=parse_stream,
        analyze_tools=analyze_tools,
        compute_poc=_poc,
        poc_state_factory=_VvcPocState,
        is_irap=_irap,
    )


_CODECS: dict[str, Callable[[], CodecSyntax]] = {
    "h264": _h264,
    "hevc": _hevc,
    "av1": _av1,
    "vvc": _vvc,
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
