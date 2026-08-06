"""LRU 缓存（T061、FR-043、章程 VI.3）。

**容量必须有显式上限**，否则浏览长流时内存随帧数线性增长。
按「项数」和「字节数」双上限管理 —— 帧数据大小差异很大
（UHD 单帧 12MB vs 320x240 的 115KB），只限项数会失控。
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Generic, TypeVar

K = TypeVar("K")
V = TypeVar("V")


@dataclass
class CacheStats:
    hits: int = 0
    misses: int = 0
    evictions: int = 0

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.misses
        return self.hits / total if total else 0.0

    def summary_zh(self) -> str:
        return (
            f"命中 {self.hits} / 未命中 {self.misses} "
            f"（命中率 {self.hit_rate:.0%}），淘汰 {self.evictions}"
        )


class LruCache(Generic[K, V]):
    """带容量上限的 LRU 缓存。

    :param max_items: 最多保留多少项
    :param max_bytes: 字节上限；None 表示不限
    :param sizeof: 计算单项字节数的函数
    """

    def __init__(
        self,
        *,
        max_items: int = 64,
        max_bytes: int | None = None,
        sizeof: Callable[[V], int] | None = None,
    ) -> None:
        if max_items < 1:
            raise ValueError("max_items 至少为 1")
        self._data: OrderedDict[K, V] = OrderedDict()
        self._max_items = max_items
        self._max_bytes = max_bytes
        self._sizeof = sizeof or (lambda _v: 0)
        self._bytes = 0
        self.stats = CacheStats()

    def __len__(self) -> int:
        return len(self._data)

    def __contains__(self, key: K) -> bool:
        return key in self._data

    @property
    def current_bytes(self) -> int:
        return self._bytes

    def get(self, key: K) -> V | None:
        if key in self._data:
            self._data.move_to_end(key)
            self.stats.hits += 1
            return self._data[key]
        self.stats.misses += 1
        return None

    def put(self, key: K, value: V) -> None:
        if key in self._data:
            self._bytes -= self._sizeof(self._data[key])
            del self._data[key]
        self._data[key] = value
        self._bytes += self._sizeof(value)
        self._evict_as_needed()

    def get_or_compute(self, key: K, factory: Callable[[], V]) -> V:
        """取值，未命中则计算并存入。"""
        found = self.get(key)
        if found is not None:
            return found
        value = factory()
        self.put(key, value)
        return value

    def _evict_as_needed(self) -> None:
        while len(self._data) > self._max_items:
            self._pop_oldest()
        if self._max_bytes is not None:
            # 至少保留一项 —— 否则单帧超限时会陷入空缓存反复重算
            while self._bytes > self._max_bytes and len(self._data) > 1:
                self._pop_oldest()

    def _pop_oldest(self) -> None:
        _key, value = self._data.popitem(last=False)
        self._bytes -= self._sizeof(value)
        self.stats.evictions += 1

    def clear(self) -> None:
        self._data.clear()
        self._bytes = 0

    def keys(self) -> list[K]:
        """按 LRU 顺序（最旧在前）返回键。"""
        return list(self._data)


def numpy_frame_sizeof(frame) -> int:
    """DecodedFrame 的字节数估算 —— 各平面 nbytes 之和。"""
    return sum(int(p.nbytes) for p in getattr(frame, "planes", ()) or ())
