"""语法树构建辅助（T045）。

``TreeBuilder`` 把「读一个语法元素」与「记录它的名称/值/比特偏移」合成一步，
使解析器代码读起来接近标准里的伪代码，同时自动满足 FR-009。

比特偏移的坐标系：``base_bit_offset`` 是该 RBSP 在 ES 中的起始绝对比特偏移，
读取时用 ``Rbsp.to_source_bit`` 换算（EPB 去除后两坐标系非线性对应）。
"""

from __future__ import annotations

from contextlib import contextmanager

from video_analyzer.models.enums import SourceKind
from video_analyzer.models.syntax import SyntaxNode
from video_analyzer.syntax.bitreader import BitReader, Rbsp


class TreeBuilder:
    """边读边建树。

    用法::

        tb = TreeBuilder(reader, rbsp, base_bit_offset)
        with tb.structure("seq_parameter_set_data"):
            profile = tb.u("profile_idc", 8)
            ...
        root = tb.root()
    """

    def __init__(self, reader: BitReader, rbsp: Rbsp, base_bit_offset: int) -> None:
        self._reader = reader
        self._rbsp = rbsp
        self._base = base_bit_offset
        self._stack: list[SyntaxNode] = []
        self._root: SyntaxNode | None = None

    # ------------------------------------------------------------ 坐标换算

    def _abs_bit(self, rbsp_bit: int) -> int:
        return self._base + self._rbsp.to_source_bit(rbsp_bit)

    # ------------------------------------------------------------ 结构节点

    @contextmanager
    def structure(self, name: str):
        """开一个结构节点。退出时按实际消费的比特数回填 bit_length。"""
        start = self._reader.pos
        node = SyntaxNode(
            name=name,
            value=None,
            bit_offset=self._abs_bit(start),
            bit_length=0,
            children=[],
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
            end = self._reader.pos
            # pydantic frozen=False 默认可改；SyntaxNode 未冻结正是为此
            node.bit_length = self._abs_bit(end) - node.bit_offset

    # ------------------------------------------------------------ 叶节点

    def _emit(
        self,
        name: str,
        value: int | list[int] | bytes | None,
        start: int,
        descriptor: str,
    ) -> None:
        # bit_length 用 **RBSP 坐标**的差值 —— 那是元素的真实位宽。
        # 若用 ES 坐标相减，跨越 EPB 的字段长度会虚增 8 比特
        # （0x03 占了原始流的一个字节但不属于该元素）。
        # bit_offset 仍用 ES 绝对坐标，供 UI 定位到文件字节（章程 I.3）。
        node = SyntaxNode(
            name=name,
            value=value,
            bit_offset=self._abs_bit(start),
            bit_length=self._reader.pos - start,
            rbsp_bit_offset=start,
            descriptor=descriptor,
            source=SourceKind.INTERNAL,
        )
        if self._stack:
            self._stack[-1].children.append(node)
        elif self._root is None:
            self._root = node

    def u(self, name: str, bits: int) -> int:
        start = self._reader.pos
        value = self._reader.u(bits)
        self._emit(name, value, start, f"u({bits})")
        return value

    def f(self, name: str, bits: int) -> int:
        start = self._reader.pos
        value = self._reader.f(bits)
        self._emit(name, value, start, f"f({bits})")
        return value

    def flag(self, name: str) -> int:
        start = self._reader.pos
        value = self._reader.u(1)
        self._emit(name, value, start, "u(1)")
        return value

    def ue(self, name: str) -> int:
        start = self._reader.pos
        value = self._reader.ue()
        self._emit(name, value, start, "ue(v)")
        return value

    def se(self, name: str) -> int:
        start = self._reader.pos
        value = self._reader.se()
        self._emit(name, value, start, "se(v)")
        return value

    def raw_bytes(self, name: str, count: int) -> bytes:
        """读 count 字节原始数据（未识别的 SEI payload 等）。"""
        start = self._reader.pos
        out = bytearray()
        for _ in range(count):
            out.append(self._reader.u(8))
        data = bytes(out)
        self._emit(name, data, start, "b(8)")
        return data

    def rbsp_trailing_bits(self) -> None:
        """消费并记录 RBSP 尾部（stop bit + 对齐零位）。

        记录到语法树里有两个作用：用户能看到 NAL 在哪结束；
        以及位数校验 —— 前面若少读/多读，stop bit 就对不上。
        """
        self.flag("rbsp_stop_one_bit")
        while not self._reader.is_byte_aligned():
            self.flag("rbsp_alignment_zero_bit")

    def note(self, name: str, value: int) -> None:
        """记录一个推导值（非码流直读），bit_length 为 0。

        用于 ``PicWidthInMbs`` 这类标准里的推导变量 ——
        它们对用户有意义，但不占比特。descriptor 标为 derived 以示区分。
        """
        node = SyntaxNode(
            name=name,
            value=value,
            bit_offset=self._abs_bit(self._reader.pos),
            bit_length=0,
            descriptor="derived",
            source=SourceKind.DERIVED,
        )
        if self._stack:
            self._stack[-1].children.append(node)

    # ------------------------------------------------------------ 结果

    def root(self) -> SyntaxNode:
        if self._root is None:
            raise RuntimeError("尚未构建任何节点")
        return self._root

    @property
    def reader(self) -> BitReader:
        return self._reader
