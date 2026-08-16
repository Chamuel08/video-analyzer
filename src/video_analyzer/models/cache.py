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


BLOCK_INFO_BYTES = 3300
"""单个 ``BlockInfo``（含其 ``MotionVector``）的内存估算。

pydantic 的每个实例带一个 `__dict__`（464 B）和一个
`__pydantic_fields_set__` 集合（216 B）——**光容器开销就 752 B**。
1080p 的块平均带 1.4 个 MV，故实测每块 3228 B，取 3300 B。

⚠️ **量法很容易搞错，v0.5 期间错了三次**：

| 量法 | 得数 | 问题 |
|---|---|---|
| `pickle.dumps` | 2600 B | ❌ 序列化尺寸不含对象开销 |
| (RSS − 基线) ÷ 块数 | 15512 B | ❌ 高 5 倍 —— 把别处的内存算进了对象头上 |
| **`tracemalloc` 增量 ÷ 块数** | **3228 B** | ✅ 只算 Python 真正持有的 |

**RSS 不能用来标定这个常数**：浏览 240 帧后 RSS 达 3155MB 而
Python 实际只持有 214MB。当时以为差额是 macOS 分配器碎片，
v0.6 查明真因是 PyAV 的 frame ↔ side_data 引用环
（见 `adapters/ffmpeg/blockdata.GC_EVERY_FRAMES`）。
无论哪种，结论相同：**那部分内存与本常数无关**，
用 RSS 标定会让常数虚高 5 倍，进而把缓存上限压到
「UHD 只能存 1 帧」（v0.5 真实发生过）。

估算而非精确测量是有意的：`sys.getsizeof` 不递归，
真实递归遍历每次 put 都要走一遍全部块，代价比省下的内存更大。
"""


TOTAL_CACHE_BUDGET = 1024 * 1024 * 1024
"""两层缓存（像素 + 逐块）的合计上限。

**上限必须按分辨率缩放**，固定值对 UHD 不成立（v0.5 实测）：
逐块 512MB + 像素 640MB 的固定配置下，1080p 只用到 606MB，
而 UHD 达 1140MB —— UHD 的单帧就 102MB（逐块）+ 12MB（像素），
「最坏情形不会发生」这个假设对 1080p 成立、对 UHD 不成立。

1GB 的取法：SC-009 的 2GB 减去索引与解析的常驻
（UHD 3000 帧实测约 440MB）再留余量。
"""

MIN_CACHED_FRAMES = 3
"""每层缓存至少要装下的帧数。

低于 2 帧「前后帧对比」就失效，而那是本工具的核心交互；
取 3 留一帧余量。这条**优先于** `TOTAL_CACHE_BUDGET` ——
宁可超预算也不能让缓存失能（v0.5 期间因常数估错，
UHD 一度只能缓存 1 帧，等于缓存白设）。
"""


def scale_for_resolution(
    frame_bytes: int,
    block_bytes: int,
    *,
    width: int | None,
    height: int | None,
) -> tuple[int, int]:
    """把两层缓存的字节上限按分辨率缩放，使合计不超总预算。

    :returns: (帧缓存上限, 逐块缓存上限)

    尺寸未知时按配置原值返回 —— 不猜（章程 I.1）。

    缩放只在「配置值之和超总预算」时生效，且按两者的**配置比例**
    分配，保持用户在 config.toml 里表达的偏好。
    最后用 `MIN_CACHED_FRAMES` 兜底，避免缩到缓存失能。
    """
    if not width or not height:
        return frame_bytes, block_bytes

    total = frame_bytes + block_bytes
    if total > TOTAL_CACHE_BUDGET:
        ratio = TOTAL_CACHE_BUDGET / total
        frame_bytes = int(frame_bytes * ratio)
        block_bytes = int(block_bytes * ratio)

    # 兜底：至少装得下 MIN_CACHED_FRAMES 帧。
    # **在缩放之外也要查** —— 用户可能把配置值设得比一帧还小，
    # 那时不走缩放分支但仍会导致缓存失能。
    pixels = width * height
    one_frame = pixels * 3 // 2  # yuv420p
    one_block_set = _estimate_block_set_bytes(pixels)
    return (
        max(frame_bytes, one_frame * MIN_CACHED_FRAMES),
        max(block_bytes, one_block_set * MIN_CACHED_FRAMES),
    )


def _estimate_block_set_bytes(pixels: int) -> int:
    """按像素数估一帧逐块数据的字节数。

    以 H.264 的 16x16 宏块为基准 —— 它的块数最多，故估值偏保守。
    VVC 的 CU 更大、块数更少，实际占用低于此。
    """
    return (pixels // 256) * BLOCK_INFO_BYTES


def block_set_sizeof(blocks) -> int:
    """``BlockInfoSet`` 的字节数。

    **v0.5 的核心修复**：此前 `_block_cache` 的 `sizeof` 是返回 0 的
    lambda 且 `max_bytes=None`，故 96 项无论多大都不淘汰 ——
    实测 1080p 浏览 150 帧后该缓存独占 2.1GB（清空即释放）。

    **v0.6 起优先用数组的精确 `nbytes`**（30 字节/块），
    不再依赖 `BLOCK_INFO_BYTES` 那个估算常数 ——
    它在 v0.5 期间用错方法量了三次。旁路的变长字段
    （MV / extra / GPM）仍是 Python 对象，故按常数补算一份。
    """
    seq = getattr(blocks, "blocks", ()) or ()
    n = len(seq)
    array = getattr(seq, "array", None)
    if array is not None:
        # 主数组精确 + 变长旁路估算（后者只有真正拥有的块才有条目）
        return array.nbytes + array.extra_bytes()
    return n * BLOCK_INFO_BYTES
