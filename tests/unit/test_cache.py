"""LRU 缓存（T067、FR-043、章程 VI.3）。"""

from __future__ import annotations

import pytest

from video_analyzer.models.cache import LruCache


def test_get_returns_none_on_miss():
    c: LruCache[int, str] = LruCache(max_items=4)
    assert c.get(1) is None
    assert c.stats.misses == 1


def test_put_then_get_hits():
    c: LruCache[int, str] = LruCache(max_items=4)
    c.put(1, "a")
    assert c.get(1) == "a"
    assert c.stats.hits == 1


def test_item_limit_evicts_oldest():
    c: LruCache[int, str] = LruCache(max_items=3)
    for i in range(4):
        c.put(i, str(i))
    assert len(c) == 3
    assert c.get(0) is None, "最旧项未被淘汰"
    assert c.get(3) == "3"
    assert c.stats.evictions == 1


def test_access_refreshes_recency():
    """访问过的项不应先被淘汰 —— 这是 LRU 而非 FIFO。"""
    c: LruCache[int, str] = LruCache(max_items=3)
    for i in range(3):
        c.put(i, str(i))
    c.get(0)  # 刷新 0
    c.put(3, "3")
    assert c.get(0) == "0", "刚访问过的项被误淘汰"
    assert c.get(1) is None, "应淘汰最久未访问的 1"


def test_byte_limit_evicts():
    c: LruCache[int, bytes] = LruCache(
        max_items=100, max_bytes=300, sizeof=len
    )
    for i in range(5):
        c.put(i, b"x" * 100)
    assert c.current_bytes <= 300
    assert len(c) <= 3


def test_byte_limit_keeps_at_least_one_oversized_item():
    """单项超过总上限时仍要保留它 —— 否则会陷入空缓存反复重算。"""
    c: LruCache[int, bytes] = LruCache(max_items=10, max_bytes=100, sizeof=len)
    c.put(1, b"x" * 500)
    assert len(c) == 1
    assert c.get(1) is not None


def test_overwrite_updates_bytes():
    c: LruCache[int, bytes] = LruCache(max_items=10, max_bytes=1000, sizeof=len)
    c.put(1, b"x" * 100)
    c.put(1, b"x" * 10)
    assert len(c) == 1
    assert c.current_bytes == 10


def test_get_or_compute_calls_factory_once():
    c: LruCache[int, str] = LruCache(max_items=4)
    calls = []

    def factory():
        calls.append(1)
        return "v"

    assert c.get_or_compute(1, factory) == "v"
    assert c.get_or_compute(1, factory) == "v"
    assert len(calls) == 1


def test_clear_resets_bytes():
    c: LruCache[int, bytes] = LruCache(max_items=10, sizeof=len)
    c.put(1, b"xxx")
    c.clear()
    assert len(c) == 0
    assert c.current_bytes == 0


def test_keys_in_lru_order():
    c: LruCache[int, str] = LruCache(max_items=4)
    for i in range(3):
        c.put(i, str(i))
    c.get(0)
    assert c.keys() == [1, 2, 0]


def test_hit_rate():
    c: LruCache[int, str] = LruCache(max_items=4)
    c.put(1, "a")
    c.get(1)
    c.get(2)
    assert c.stats.hit_rate == 0.5


def test_rejects_zero_capacity():
    with pytest.raises(ValueError):
        LruCache(max_items=0)


def test_contains():
    c: LruCache[int, str] = LruCache(max_items=4)
    c.put(1, "a")
    assert 1 in c
    assert 2 not in c
    # __contains__ 不应计入命中统计
    assert c.stats.hits == 0


# ------------------------------------------- 按分辨率缩放（v0.5）


def test_scale_keeps_small_resolution_unchanged():
    """配置值之和未超总预算时原样返回。"""
    from video_analyzer.models.cache import scale_for_resolution

    f, b = scale_for_resolution(
        256 * 1024**2, 256 * 1024**2, width=320, height=240
    )
    assert (f, b) == (256 * 1024**2, 256 * 1024**2)


def test_scale_caps_total_budget():
    """超总预算时按配置比例缩放，合计不超上限。"""
    from video_analyzer.models.cache import TOTAL_CACHE_BUDGET, scale_for_resolution

    f, b = scale_for_resolution(
        640 * 1024**2, 512 * 1024**2, width=1920, height=1080
    )
    assert f + b <= TOTAL_CACHE_BUDGET
    # 保持配置比例（帧 > 逐块）
    assert f > b


def test_scale_guarantees_minimum_frames():
    """**不得缩到缓存失能** —— UHD 也要装得下 MIN_CACHED_FRAMES 帧。

    v0.5 期间因常数估错，UHD 一度只能缓存 1 帧，
    而少于 2 帧「前后帧对比」就失效 —— 那是本工具的核心交互。
    """
    from video_analyzer.models.cache import (
        BLOCK_INFO_BYTES,
        MIN_CACHED_FRAMES,
        scale_for_resolution,
    )

    w, h = 3840, 2160
    f, b = scale_for_resolution(64 * 1024**2, 64 * 1024**2, width=w, height=h)
    one_frame = w * h * 3 // 2
    one_block_set = (w * h // 256) * BLOCK_INFO_BYTES
    assert f >= one_frame * MIN_CACHED_FRAMES
    assert b >= one_block_set * MIN_CACHED_FRAMES


def test_scale_without_dimensions_returns_config():
    """尺寸未知时不猜（章程 I.1）。"""
    from video_analyzer.models.cache import scale_for_resolution

    assert scale_for_resolution(1, 2, width=None, height=None) == (1, 2)
    assert scale_for_resolution(1, 2, width=1920, height=None) == (1, 2)
