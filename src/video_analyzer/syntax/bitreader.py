"""RBSP 提取与比特级读取。

两件事：

1. **EPB 去除** —— Annex-B 的 NAL 载荷里插入了 emulation prevention byte
   （``00 00 03`` 的那个 ``03``）以避免与起始码冲突。解析语法前须去掉。
2. **比特读取** —— ``u(n)`` / ``ue(v)`` / ``se(v)`` / ``f(n)``，
   且**每次读取都要能报出该元素的比特偏移与长度**（FR-009）。
   这是 SC-004（与 trace_headers 逐元素比对）能成立的前提。

偏移语义：``BitReader.pos`` 是 **RBSP 内**的比特偏移。
转成 ES 内的绝对偏移由调用方用 ``rbsp_to_es_bit_offset`` 换算 ——
因为 EPB 去除后两个坐标系不再线性对应。
"""

from __future__ import annotations

from dataclasses import dataclass

MAX_UE_BITS = 32
"""ue(v) 前导零上限。超过即认为码流损坏 —— 合法 H.264 不会出现。"""


class BitstreamError(Exception):
    """比特流读取错误。携带比特偏移以便定位（FR-011）。"""

    def __init__(self, message_zh: str, *, bit_offset: int, code: str) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh
        self.bit_offset = bit_offset
        self.code = code


class UnexpectedEnd(BitstreamError):
    def __init__(self, bit_offset: int, need: int, have: int) -> None:
        super().__init__(
            f"读取越界：需要 {need} 比特，剩余 {have} 比特",
            bit_offset=bit_offset,
            code="UNEXPECTED_END",
        )


@dataclass(frozen=True)
class Rbsp:
    """去除 EPB 后的 RBSP，附带到原始字节的位置映射。"""

    data: bytes
    epb_positions: tuple[int, ...]
    """被移除的 EPB 在**原始 NAL 载荷**中的字节下标（升序）。"""

    def to_source_byte(self, rbsp_byte: int) -> int:
        """RBSP 字节下标 → 原始 NAL 载荷字节下标。"""
        offset = 0
        for epb in self.epb_positions:
            # epb - offset 是该 EPB 在 RBSP 坐标系中的「插入点」
            if epb - offset <= rbsp_byte:
                offset += 1
            else:
                break
        return rbsp_byte + offset

    def to_source_bit(self, rbsp_bit: int) -> int:
        """RBSP 比特偏移 → 原始 NAL 载荷比特偏移。"""
        byte, rem = divmod(rbsp_bit, 8)
        return self.to_source_byte(byte) * 8 + rem


def extract_rbsp(payload: bytes) -> Rbsp:
    """去除 emulation prevention bytes。

    规则（H.264 §7.4.1.1）：序列 ``00 00 03`` 中的 ``03`` 是 EPB，须移除。
    移除后紧跟的字节可以是 00/01/02/03 之一。

    实现上按「连续两个零字节后遇到 03」判定，且移除后零计数归零 ——
    这使 ``00 00 03 00 00 03`` 两个 EPB 都被正确识别。
    """
    out = bytearray()
    removed: list[int] = []
    zeros = 0
    for i, b in enumerate(payload):
        if zeros >= 2 and b == 0x03:
            removed.append(i)
            zeros = 0
            continue
        out.append(b)
        zeros = zeros + 1 if b == 0x00 else 0
    return Rbsp(data=bytes(out), epb_positions=tuple(removed))


class BitReader:
    """按位读取 RBSP。所有读取方法都推进 ``pos``。"""

    __slots__ = ("_data", "_nbits", "pos")

    def __init__(self, data: bytes, *, start_bit: int = 0) -> None:
        self._data = data
        self._nbits = len(data) * 8
        self.pos = start_bit

    # ---------------------------------------------------------------- 状态

    @property
    def total_bits(self) -> int:
        return self._nbits

    @property
    def remaining(self) -> int:
        return max(0, self._nbits - self.pos)

    @property
    def byte_pos(self) -> int:
        return self.pos // 8

    def is_byte_aligned(self) -> bool:
        return self.pos % 8 == 0

    def peek_bits(self, n: int) -> int:
        saved = self.pos
        try:
            return self.u(n)
        finally:
            self.pos = saved

    # ---------------------------------------------------------- 基本读取

    def u(self, n: int) -> int:
        """无符号 n 比特整数，MSB first（描述符 ``u(n)``）。"""
        if n == 0:
            return 0
        if n < 0:
            raise ValueError(f"位数不能为负：{n}")
        if self.pos + n > self._nbits:
            raise UnexpectedEnd(self.pos, n, self.remaining)

        value = 0
        pos = self.pos
        data = self._data
        remaining = n
        while remaining:
            byte_idx, bit_idx = divmod(pos, 8)
            avail = 8 - bit_idx
            take = avail if avail < remaining else remaining
            # 取当前字节中 [bit_idx, bit_idx+take) 这几位
            shift = avail - take
            mask = (1 << take) - 1
            chunk = (data[byte_idx] >> shift) & mask
            value = (value << take) | chunk
            pos += take
            remaining -= take
        self.pos = pos
        return value

    def f(self, n: int) -> int:
        """固定模式比特串（描述符 ``f(n)``）。读法同 u(n)。"""
        return self.u(n)

    def flag(self) -> int:
        """单比特标志（``u(1)``）。"""
        return self.u(1)

    def ue(self) -> int:
        """无符号指数哥伦布码（描述符 ``ue(v)``）。

        编码：leadingZeroBits 个 0，一个 1，然后同样多的比特。
        值 = 2^lzb - 1 + read(lzb)
        """
        start = self.pos
        lzb = 0
        while True:
            if self.pos >= self._nbits:
                raise UnexpectedEnd(start, lzb + 1, self.remaining)
            if self.u(1):
                break
            lzb += 1
            if lzb > MAX_UE_BITS:
                raise BitstreamError(
                    f"ue(v) 前导零过多（>{MAX_UE_BITS}），码流可能损坏",
                    bit_offset=start,
                    code="INVALID_UE",
                )
        if lzb == 0:
            return 0
        if self.pos + lzb > self._nbits:
            raise UnexpectedEnd(start, lzb, self.remaining)
        return (1 << lzb) - 1 + self.u(lzb)

    def se(self) -> int:
        """有符号指数哥伦布码（描述符 ``se(v)``）。

        由 ue(v) 值 k 映射：k=0→0, 1→1, 2→-1, 3→2, 4→-2 ...
        即 (-1)^(k+1) * ceil(k/2)
        """
        k = self.ue()
        if k == 0:
            return 0
        magnitude = (k + 1) // 2
        return magnitude if k % 2 else -magnitude

    # ---------------------------------------------------- RBSP 尾部处理

    def more_rbsp_data(self) -> bool:
        """是否还有语法数据（H.264 §7.2）。

        尾部是 rbsp_stop_one_bit(1) + 若干对齐零位。
        故「还有数据」等价于：剩余比特中最后一个 1 之后的位置尚未到达。
        """
        if self.remaining <= 0:
            return False
        # 找最后一个置 1 的比特位置
        data = self._data
        last_one = -1
        for byte_idx in range(len(data) - 1, -1, -1):
            b = data[byte_idx]
            if b:
                # b 的最低置位
                low = (b & -b).bit_length() - 1
                last_one = byte_idx * 8 + (7 - low)
                break
        if last_one < 0:
            return False
        return self.pos < last_one

    def rbsp_trailing_bits(self) -> None:
        """消费 rbsp_stop_one_bit 与对齐零位。"""
        stop = self.u(1)
        if stop != 1:
            raise BitstreamError(
                "rbsp_stop_one_bit 不为 1",
                bit_offset=self.pos - 1,
                code="BAD_TRAILING_BITS",
            )
        while not self.is_byte_aligned():
            if self.u(1) != 0:
                raise BitstreamError(
                    "rbsp_alignment_zero_bit 不为 0",
                    bit_offset=self.pos - 1,
                    code="BAD_TRAILING_BITS",
                )

    def byte_align(self) -> None:
        while not self.is_byte_aligned():
            self.u(1)
