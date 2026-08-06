"""adapter 协议（T029b）。

**签名里不得出现子进程概念**（命令行/超时/临时目录）——
v0.2 的 HEVC adapter 是 ctypes 绑定 C API 而非子进程，
协议若泄漏进程假设就得重构。由 test_import_boundaries 断言。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from video_analyzer.models.blocks import BlockInfoSet
from video_analyzer.models.frame import DecodedFrame
from video_analyzer.models.stream import ElementaryStream


@runtime_checkable
class BlockDataProvider(Protocol):
    """逐块数据来源。每个标准一个实现。"""

    codec: str

    def get_blocks(self, es: ElementaryStream, frame_number: int) -> BlockInfoSet:
        """取指定帧的逐块信息。

        不可用时返回 ``BlockInfoSet.unavailable(...)`` 而非抛异常 ——
        「数据拿不到」是正常状态，不是错误（章程 I.1、FR-031）。
        """
        ...


@runtime_checkable
class FrameDecoder(Protocol):
    """像素解码来源。"""

    codec: str

    def decode_frame(self, es: ElementaryStream, frame_number: int) -> DecodedFrame:
        """解码指定帧。失败时返回 ``DecodedFrame.failed(...)``。"""
        ...
