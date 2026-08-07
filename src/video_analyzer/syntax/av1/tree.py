"""AV1 语法树构建。

与 H.26x 的 `syntax/tree.py` 结构相同，但底层是 `Av1BitReader`
且**无 RBSP 坐标换算** —— AV1 没有 EPB，载荷偏移与流偏移线性对应。

这简化了偏移记账：H.26x 需要 `rbsp_bit_offset` 与 `bit_offset` 两套坐标
（EPB 让二者非线性），AV1 只需一套。
"""

from __future__ import annotations

from contextlib import contextmanager

from video_analyzer.models.enums import SourceKind
from video_analyzer.models.syntax import SyntaxNode
from video_analyzer.syntax.av1.bitreader import Av1BitReader


class Av1TreeBuilder:
    """边读边建树。

    :param base_bit_offset: 载荷起始的绝对比特偏移（章程 I.3 的定位基准）
    """

    def __init__(self, reader: Av1BitReader, base_bit_offset: int) -> None:
        self._reader = reader
        self._base = base_bit_offset
        self._stack: list[SyntaxNode] = []
        self._root: SyntaxNode | None = None

    @property
    def reader(self) -> Av1BitReader:
        return self._reader

    # ------------------------------------------------------------ 结构

    @contextmanager
    def structure(self, name: str):
        start = self._reader.pos
        node = SyntaxNode(
            name=name, value=None,
            bit_offset=self._base + start,
            rbsp_bit_offset=start,
            bit_length=0, children=[],
        )
        if self._stack:
            self._stack[-1].children.append(node)
        elif self._root is None:
            self._root = node
        self._stack.append(node)
        try:
            yield node
        finally:
            self._stack.pop()
            node.bit_length = self._reader.pos - start

    # ------------------------------------------------------------ 叶节点

    def _emit(self, name: str, value, start: int, descriptor: str) -> None:
        node = SyntaxNode(
            name=name, value=value,
            bit_offset=self._base + start,
            rbsp_bit_offset=start,
            bit_length=self._reader.pos - start,
            descriptor=descriptor,
            source=SourceKind.INTERNAL,
        )
        if self._stack:
            self._stack[-1].children.append(node)
        elif self._root is None:
            self._root = node

    def f(self, name: str, n: int) -> int:
        start = self._reader.pos
        value = self._reader.f(n)
        self._emit(name, value, start, f"f({n})")
        return value

    # AV1 规范混用 f(n) 与 u(n)
    u = f

    def flag(self, name: str) -> int:
        start = self._reader.pos
        value = self._reader.f(1)
        self._emit(name, value, start, "f(1)")
        return value

    def uvlc(self, name: str) -> int:
        start = self._reader.pos
        value = self._reader.uvlc()
        self._emit(name, value, start, "uvlc()")
        return value

    def le(self, name: str, n: int) -> int:
        start = self._reader.pos
        value = self._reader.le(n)
        self._emit(name, value, start, f"le({n})")
        return value

    def leb128(self, name: str) -> int:
        start = self._reader.pos
        value = self._reader.leb128()
        self._emit(name, value, start, "leb128()")
        return value

    def su(self, name: str, n: int) -> int:
        start = self._reader.pos
        value = self._reader.su(n)
        self._emit(name, value, start, f"su({n})")
        return value

    def ns(self, name: str, n: int) -> int:
        start = self._reader.pos
        value = self._reader.ns(n)
        self._emit(name, value, start, f"ns({n})")
        return value

    def note(self, name: str, value: int) -> None:
        """推导值 —— 不占比特，descriptor 标 derived 以便 SC-301 比对时排除。"""
        node = SyntaxNode(
            name=name, value=value,
            bit_offset=self._base + self._reader.pos,
            rbsp_bit_offset=self._reader.pos,
            bit_length=0, descriptor="derived",
            source=SourceKind.DERIVED,
        )
        if self._stack:
            self._stack[-1].children.append(node)

    def byte_alignment(self) -> None:
        """跳到字节边界，记录每一位（§5.3.5）。"""
        while not self._reader.is_byte_aligned():
            self.flag("byte_alignment_bit")

    def trailing_bits(self) -> None:
        """OBU 尾部（§5.3.4）：一个 1 位加零填充。"""
        self.flag("trailing_one_bit")
        while not self._reader.is_byte_aligned():
            self.flag("trailing_zero_bit")

    def root(self) -> SyntaxNode:
        if self._root is None:
            raise RuntimeError("语法树为空 —— 未调用任何 structure()")
        return self._root
