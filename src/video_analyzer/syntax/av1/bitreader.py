"""AV1 比特读取（§4.10）。

与 H.26x 的 `bitreader` 并列而非复用，因为描述符体系不同：

| | H.26x | AV1 |
|---|---|---|
| EPB 去除 | 需要 | **不需要**（无起始码冲突） |
| 无符号变长 | `ue(v)` 指数哥伦布 | `uvlc()` 与 `leb128()` |
| 有符号 | `se(v)` | `su(n)` 补码 |
| 小端整数 | 无 | `le(n)` |
| 非对齐读 | 无 | `ns(n)` |

复用 H.26x 的 reader 会让两边都塞满 if —— 分开写更清楚。
"""

from __future__ import annotations


class Av1BitstreamError(Exception):
    """AV1 比特流读取错误。携带比特偏移以便定位（FR-011）。"""

    def __init__(self, message_zh: str, *, bit_offset: int, code: str) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh
        self.bit_offset = bit_offset
        self.code = code


MAX_UVLC_LEADING_ZEROS = 32
"""uvlc 前导零上限。超过即认为损坏（合法 AV1 不会出现）。"""


class Av1BitReader:
    """按位读取 AV1 载荷。**无 EPB 处理** —— AV1 不需要。"""

    __slots__ = ("_data", "_nbits", "pos")

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._nbits = len(data) * 8
        self.pos = 0

    # ------------------------------------------------------------ 基础

    @property
    def remaining(self) -> int:
        return self._nbits - self.pos

    def is_byte_aligned(self) -> bool:
        return self.pos % 8 == 0

    def _need(self, n: int) -> None:
        if self.pos + n > self._nbits:
            raise Av1BitstreamError(
                f"读取越界：需要 {n} 比特，剩余 {self.remaining} 比特",
                bit_offset=self.pos,
                code="UNEXPECTED_END",
            )

    def f(self, n: int) -> int:
        """f(n)：读 n 比特无符号整数，MSB 优先（§4.10.2）。"""
        if n == 0:
            return 0
        self._need(n)
        value = 0
        for _ in range(n):
            byte = self._data[self.pos >> 3]
            bit = (byte >> (7 - (self.pos & 7))) & 1
            value = (value << 1) | bit
            self.pos += 1
        return value

    # AV1 规范里 f(n) 与 u(n) 同义，提供别名便于对照标准文本
    u = f

    def flag(self) -> int:
        return self.f(1)

    # ------------------------------------------------------------ 变长

    def uvlc(self) -> int:
        """uvlc()：变长无符号（§4.10.3）。

        前导零计数 + 等长后缀，与指数哥伦布相似但不完全相同。
        """
        leading = 0
        while True:
            if self.remaining == 0:
                raise Av1BitstreamError(
                    "uvlc 读取越界", bit_offset=self.pos, code="UNEXPECTED_END"
                )
            if self.f(1):
                break
            leading += 1
            if leading > MAX_UVLC_LEADING_ZEROS:
                raise Av1BitstreamError(
                    f"uvlc 前导零超过 {MAX_UVLC_LEADING_ZEROS}，码流损坏",
                    bit_offset=self.pos,
                    code="INVALID_UVLC",
                )
        if leading >= 32:
            return (1 << 32) - 1
        return self.f(leading) + (1 << leading) - 1

    def le(self, n: int) -> int:
        """le(n)：n 字节小端整数（§4.10.4）。要求字节对齐。"""
        value = 0
        for i in range(n):
            value |= self.f(8) << (i * 8)
        return value

    def leb128(self) -> tuple[int, int]:
        """leb128()：变长字节整数（§4.10.5）。返回 (值, 字节数)。"""
        value = 0
        for i in range(8):
            byte = self.f(8)
            value |= (byte & 0x7F) << (i * 7)
            if not (byte & 0x80):
                return value, i + 1
        raise Av1BitstreamError(
            "leb128 超过 8 字节上限", bit_offset=self.pos, code="INVALID_LEB128"
        )

    def su(self, n: int) -> int:
        """su(n)：n 比特有符号补码（§4.10.6）。"""
        value = self.f(n)
        sign_mask = 1 << (n - 1)
        if value & sign_mask:
            value -= 1 << n
        return value

    def ns(self, n: int) -> int:
        """ns(n)：非对称无符号（§4.10.7）。

        用于取值范围不是 2 的幂的字段，比 f(n) 省比特。
        """
        if n <= 1:
            return 0
        w = n.bit_length() - 1 if (n & (n - 1)) == 0 else n.bit_length()
        m = (1 << w) - n
        v = self.f(w - 1)
        if v < m:
            return v
        extra = self.f(1)
        return (v << 1) - m + extra

    def byte_alignment(self) -> None:
        """跳到字节边界（§5.3.5）。"""
        while not self.is_byte_aligned():
            self.f(1)
