"""性能与内存（T069、SC-002/003/009）。

小流上的测试无标记，随全量跑；大流测试标 ``large``，需先
``python scripts/gen_fixtures.py --large``。
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

import pytest

from video_analyzer.core.session import AnalysisSession

pytestmark = pytest.mark.needs_ffmpeg


_live_sessions: list[AnalysisSession] = []
"""本测试文件建过的 session，由 _release_session_caches 收尾。"""


def _session(path: Path) -> AnalysisSession:
    s = AnalysisSession.open(
        path, es_out=Path(tempfile.mkdtemp(prefix="va_perf_")) / "es.h264"
    )
    _live_sessions.append(s)
    return s


@pytest.fixture(autouse=True)
def _release_session_caches():
    """每个测试结束后释放它建的 session 缓存。

    不释放的话，大流测试（UHD 首帧、1080p 跳转）的帧缓存会留到进程
    结束，成为后续测试的内存基线 —— `test_memory_bounded_over_500_frames`
    量的是进程 RSS，于是测到前面测试的残留而误报。

    实测差额：该测试单独跑 500 帧后 RSS 为 622MB（缓存稳定在 142MB /
    48 项，淘汰正常），全套跑却到 2.14GB 而超过 SC-009 的 2GB 上限。

    做成 autouse 而非把 `_session` 改为 fixture，是为了不动那 19 处
    既有调用的签名。
    """
    yield
    for s in _live_sessions:
        s.clear_caches()
    _live_sessions.clear()


# ------------------------------------------------------- SC-002 首帧


def test_first_frame_latency_small_stream(fixture_path):
    """小流首帧应远快于 SC-002 的 5s 上限。"""
    start = time.monotonic()
    s = _session(fixture_path("basic.mp4"))
    s.build_index()
    frame = s.frame(0)
    elapsed = time.monotonic() - start
    assert frame.ok
    assert elapsed < 5.0, f"首帧耗时 {elapsed:.2f}s"


@pytest.mark.large
@pytest.mark.serial
def test_first_frame_latency_1080p(fixture_path):
    """SC-002：1080p / 3000 帧 ≤ 5s。

    标 `serial`（v0.6 补）：这是挂钟延迟测试，与机器负载强相关 ——
    单独跑 15s 内通过，全套同进程跑实测涨到 22.4s。
    与 `test_seek_latency_1080p` 同类，那个从一开始就标了 serial，
    本测试与 UHD 版漏标了。阈值不放宽（那会让 SC-002 失效），
    改为默认 skip，用 `pytest --serial -m serial` 在空闲机器上跑。
    """
    start = time.monotonic()
    s = _session(fixture_path("large_1080p.h264"))
    s.build_index()
    frame = s.frame(0)
    elapsed = time.monotonic() - start
    assert frame.ok
    assert elapsed <= 5.0, f"1080p 首帧耗时 {elapsed:.2f}s（上限 5s）"


@pytest.mark.large
@pytest.mark.serial
def test_first_frame_latency_uhd(fixture_path):
    """SC-002：3840x2160 / 3000 帧 ≤ 15s。

    标 `serial` 的理由同 1080p 版 —— 挂钟延迟受负载影响。
    """
    start = time.monotonic()
    s = _session(fixture_path("large_uhd.h264"))
    s.build_index()
    frame = s.frame(0)
    elapsed = time.monotonic() - start
    assert frame.ok
    assert elapsed <= 15.0, f"UHD 首帧耗时 {elapsed:.2f}s（上限 15s）"


# ------------------------------------------------------- SC-003 跳转


def test_same_gop_seek_is_fast(fixture_path):
    """SC-003：同 GOP 内跳转 ≤ 0.5s（应命中缓存）。"""
    s = _session(fixture_path("basic.mp4"))
    s.build_index()
    s.frame(0)  # 预热该 GOP

    start = time.monotonic()
    frame = s.frame(5)
    elapsed = time.monotonic() - start
    assert frame.ok
    assert elapsed <= 0.5, f"同 GOP 跳转耗时 {elapsed:.3f}s"


def test_cross_gop_seek_within_budget(fixture_path):
    """SC-003：跨 GOP 跳转 ≤ 2s。"""
    s = _session(fixture_path("basic.mp4"))
    s.build_index()
    s.frame(0)

    start = time.monotonic()
    frame = s.frame(45)
    elapsed = time.monotonic() - start
    assert frame.ok
    assert elapsed <= 2.0, f"跨 GOP 跳转耗时 {elapsed:.3f}s"


def test_sequential_browsing_hits_cache(fixture_path):
    """顺序浏览应大量命中缓存 —— 这是批量解码的收益。"""
    s = _session(fixture_path("basic.mp4"))
    s.build_index()
    for i in range(12):
        assert s.frame(i).ok
    # 批量解码 16 帧，前 12 帧顺序访问应有较高命中率
    assert s._frame_cache.stats.hit_rate > 0.5, s.cache_summary_zh()


@pytest.mark.large
@pytest.mark.serial
def test_seek_latency_1080p(fixture_path):
    """SC-002：1080p 跨 GOP 跳转 ≤ 2s（挂钟）。

    空闲实测 0.47s，三轮一致，对 2s 阈值有 4 倍余量。

    **标 serial**：与其他 600+ 个测试同进程跑时 CPU 被抢占，实测涨到
    7.4s 而误报。默认 skip，用 `pytest --serial -m serial` 在空闲机器上
    单独跑。阈值刻意不放宽 —— 那会让这条验收形同失效。

    也不能改用 `time.process_time()` 规避 —— PyAV 在进程内多线程解码，
    它把各线程 CPU 累加，实测 5.03s 反而大于挂钟 0.51s。
    """
    s = _session(fixture_path("large_1080p.h264"))
    s.build_index()
    s.frame(0)

    start = time.monotonic()
    assert s.frame(1500).ok
    elapsed = time.monotonic() - start
    assert elapsed <= 2.0, (
        f"跳转耗时 {elapsed:.2f}s（上限 2s）。若本测试单独跑通过，"
        f"则为并发负载导致，非代码退化"
    )


# ------------------------------------------------------- SC-009 内存


def test_cache_respects_item_limit(fixture_path):
    """缓存项数不得超过配置上限（章程 VI.3）。"""
    s = _session(fixture_path("basic.mp4"))
    s.build_index()
    for i in range(s.frame_count):
        s.frame(i)
    assert len(s._frame_cache) <= s.config.cache.max_frames


def test_provider_cache_is_bounded(fixture_path):
    """逐块 provider 的缓存必须有界（v0.5 修复，SC-009）。

    此前四个 adapter 都各自持有无界的 `dict[int, ...]`，
    内存随**流长度**增长 —— 与分辨率无关，长流必爆。
    现在都换成有界 LRU（`models/cache.LruCache`）。

    注意本测试量的是 **provider 侧**的上界，与 session 的
    `max_block_sets` 无关 —— 两层是独立的缓存，
    provider 是二级缓存（上限 32 项 / 256MB）。
    """
    from video_analyzer.core.config import CacheConfig, Config

    cfg = Config(cache=CacheConfig(max_block_sets=2))
    s = AnalysisSession.open(
        fixture_path("basic.mp4"),
        config=cfg,
        es_out=Path(tempfile.mkdtemp()) / "e.h264",
    )
    s.build_index()
    for i in range(min(8, s.frame_count)):
        s.blocks(i)

    from video_analyzer.models.cache import LruCache

    provider = s._blocks_provider
    caches = [
        (k, v)
        for k, v in vars(provider or object()).items()
        if k.endswith("cache")
    ]
    assert caches, "provider 应当有缓存字段"
    for name, cache in caches:
        assert isinstance(cache, LruCache), (
            f"{name} 是 {type(cache).__name__} 而非有界 LruCache —— "
            "无界 dict 会让内存随流长度增长（v0.5 已修，勿回退）"
        )
        assert cache._max_bytes is not None, f"{name} 缺字节上限"


def test_cache_respects_byte_limit(fixture_path):
    """字节上限生效 —— 这是 SC-009 的机制保证。"""
    from video_analyzer.core.config import CacheConfig, Config

    cfg = Config(cache=CacheConfig(max_frames=1000, max_frame_bytes=8 * 1024 * 1024))
    s = AnalysisSession.open(
        fixture_path("basic.mp4"),
        config=cfg,
        es_out=Path(tempfile.mkdtemp()) / "e.h264",
    )
    s.build_index()
    for i in range(40):
        s.frame(i)
    assert s._frame_cache.current_bytes <= 8 * 1024 * 1024, s.cache_summary_zh()


@pytest.mark.large
@pytest.mark.serial
def test_memory_bounded_over_500_frames(fixture_path):
    """SC-009：浏览 500 帧的内存增量有界，且后半段增长不失控。

    **量增量而非绝对 RSS**：绝对值在共享测试进程里不可靠 ——
    进程内跑着 600+ 个测试，GUI、HEVC、大流各自的残留都算进 RSS。
    实测该值随同进程测试数量漂移：单独跑 622MB，全套跑 2.67GB，
    而这个 session 自身的行为并无区别。

    增量以「索引建完」为基线，量的正是浏览 500 帧带来的涨幅 ——
    这才是 SC-009 关心的量，也不受邻居影响。

    绝对上限保留为宽松哨兵（4GB），用来兜住真正的失控泄漏。

    **本测试仍用 RSS 增量，与逐块那个测试不同** —— 不是遗漏：
    像素帧是少量大块 numpy 数组（1080p 单帧 3MB 连续内存），
    分配器能整块归还，故 RSS 增量在这里仍能反映真实持有量。

    **标 `serial`（v0.6 补）—— 理由与那三个延迟测试不同。**
    它们标 serial 是因为量挂钟延迟、受 CPU 抢占影响；
    本测试量的是 RSS，问题是**同进程邻居的内存残留**：
    本文件的 autouse fixture 只清本文件建的 session，
    而 GUI、HEVC、VVC 等测试的残留仍在基线里。
    实测同一次全套跑，本测试时而报「后 250 帧涨 537MB」（缓存明明
    只 142MB、淘汰 463 次），时而撞 300s 超时；单独跑与整文件跑都稳过。
    阈值不放宽 —— 那会让 SC-009 失效。
    """
    import psutil

    proc = psutil.Process()
    s = _session(fixture_path("large_1080p.h264"))
    s.build_index()
    baseline = proc.memory_info().rss

    for i in range(250):
        s.frame(i)
    mid = proc.memory_info().rss
    for i in range(250, 500):
        s.frame(i)
    end = proc.memory_info().rss

    growth = end - baseline
    assert growth <= 1536 * 1024**2, (
        f"浏览 500 帧增长 {growth / 1024**2:.0f} MB（上限 1536MB）"
        f"—— {s.cache_summary_zh()}"
    )
    assert end <= 4 * 1024**3, (
        f"RSS {end / 1024**3:.2f} GB —— 疑似失控泄漏"
    )

    # 后半段的增长必须有界。不与前半段比例挂钩 —— Python 可能在前半段
    # 就向 OS 归还内存导致差值为负，那时任何比例断言都不成立。
    # 真正要防的是「无上限单调增长」，故直接断绝对增量。
    second_growth = end - mid
    assert second_growth <= 256 * 1024**2, (
        f"后 250 帧 RSS 增长 {second_growth / 1024**2:.0f} MB，"
        f"缓存淘汰可能未生效（{s.cache_summary_zh()}）"
    )
    # 缓存本身必须守住上限
    assert len(s._frame_cache) <= s.config.cache.max_frames
    assert s._frame_cache.current_bytes <= s.config.cache.max_frame_bytes


@pytest.mark.large
@pytest.mark.serial
def test_block_memory_bounded_over_500_frames(fixture_path):
    """SC-501：**逐块**浏览长流的内存有界（v0.5 新增）。

    上一个测试只浏览 `frame()`（像素），漏掉了逐块 —— 而实测
    **逐块比像素更耗内存**（1080p 每帧 26MB vs 11MB）。

    ## 判据经过一次反复，现在两个都查（SC-605）

    v0.5 曾断言「RSS 在 macOS 上量不出有界性」，依据是浏览 240 帧
    RSS 达 3155MB 而 Python 只持有 214MB，并把差额归为分配器碎片。

    **那个归因是错的。** v0.6 查明真因是 PyAV 15.1.0 的
    frame ↔ side_data 引用环：访问 `frame.side_data` 会把该帧的整幅
    像素缓冲留到下次 GC（240 帧恰好 ≈ 712MB 原始像素）。
    当时的判据「重访旧帧 RSS 不涨」区分不开两者 ——
    因为这条环**只在解新帧时**产生。

    加了定期 `gc.collect()` 后（见 `blockdata.GC_EVERY_FRAMES`），
    RSS 重新与持有量同量级：前 120 帧 +274MB / 持有 +128MB，
    后 120 帧 +19MB / 持有 +0MB。

    **标 `serial`（v0.6 补）**：本测试开 `tracemalloc`，它跟踪每次分配、
    让取数慢 6.5 倍（60 帧 6s → 39s）。全套跑时 CPU 再被抢占就会撞
    300s 进程超时（实测撞了三次）。单独跑 68s 稳过。

    故现在**两个都查**：持有量是精确判据，RSS 兜住原生侧的问题
    （那正是 v0.5 漏掉的那类）。
    """
    import gc
    import tracemalloc

    import psutil

    proc = psutil.Process()
    s = _session(fixture_path("large_1080p.h264"))
    s.build_index()
    gc.collect()
    tracemalloc.start()
    try:
        _run_block_memory_checks(s, proc)
    finally:
        tracemalloc.stop()


def _run_block_memory_checks(s, proc) -> None:
    import gc
    import tracemalloc

    held0 = tracemalloc.get_traced_memory()[0]
    rss0 = proc.memory_info().rss

    # ⚠️ 只到 120 帧而非 500。`FfmpegBlockDataProvider._scan` 每次都从
    # 第 0 帧顺序解码（PyAV 无随机访问），故取第 n 帧是 O(n) ——
    # 累计 O(n²)。实测 1080p 前 60 帧 11s、再 60 帧 25s，
    # 到 500 帧要十几分钟。**这不是 v0.5 引入的**，v0.4 原版同样如此
    # （已用 git stash 对照验证：11.5s / 24.9s）。
    #
    # 内存上界与帧数无关（LRU 到上限后即稳定），故 120 帧足以验证；
    # O(n²) 的取数性能是另一个问题，记在 v0.5 spec 的非目标里。
    # 2×40 = 80 帧。帧数由**tracemalloc 的开销**决定，不是解码：
    # 它跟踪每次分配，实测让逐块取数慢 6.5 倍（60 帧 6s → 39s）。
    # 80 帧约 55s，对 300s 的进程超时有 5 倍余量。
    #
    # （曾因 `_scan` 的 O(n²) 被迫压到 2×20：那时每次取数都从第 0 帧
    # 重解，60 帧要 12s 且全套跑撞超时。v0.6 把解码器改为跨调用常驻后
    # 变成 O(N)、每 60 帧恒约 6s —— 瓶颈这才换成了 tracemalloc。）
    #
    # 80 帧内 LRU 到不了上限（1080p 每帧约 0.7MB），故本测试量的是
    # **线性系数**；淘汰由 `test_provider_cache_is_bounded` 与
    # `tests/unit/test_cache.py` 覆盖。
    half = 40
    for i in range(half):
        s.blocks(i)
    gc.collect()
    mid = tracemalloc.get_traced_memory()[0]
    for i in range(half, half * 2):
        s.blocks(i)
    gc.collect()
    end = tracemalloc.get_traced_memory()[0]

    growth = end - held0
    assert growth <= 1024 * 1024**2, (
        f"逐块浏览 {half * 2} 帧后 Python 持有增长 "
        f"{growth / 1024**2:.0f} MB（上限 1024MB）—— {s.cache_summary_zh()}"
    )
    # 后半段的增量不得超过前半段太多 —— 数组化后 LRU 在这个帧数内
    # 到不了上限，故持有量本就随帧数线性增长（实测每帧约 0.7MB）。
    # 要防的是「超线性」（如每帧都留下额外引用），故与前半段比而非断绝对值。
    first, second = mid - held0, end - mid
    assert second <= first * 2 + 32 * 1024**2, (
        f"后 {half} 帧持有量增长 {second / 1024**2:.0f} MB，"
        f"明显超过前 {half} 帧的 {first / 1024**2:.0f} MB —— "
        f"疑似超线性增长（{s.cache_summary_zh()}）"
    )
    # RSS 也查（SC-605）：PyAV 的引用环修掉后它重新可用。
    # 上限给 1.5GB —— 实测浏览 240 帧增量约 290MB，留 5 倍余量吸收
    # 同进程其它测试的残留（本文件的 autouse fixture 会清 session 缓存，
    # 但 GUI 等测试的残留仍在）。若这条失败而持有量通过，
    # 优先怀疑又出现了「原生侧持有」类问题，而非我们的缓存。
    rss_growth = proc.memory_info().rss - rss0
    assert rss_growth <= 1536 * 1024**2, (
        f"RSS 增长 {rss_growth / 1024**2:.0f} MB（上限 1536MB）—— "
        f"持有量正常但 RSS 涨，疑似原生侧持有（如 PyAV 引用环回归）"
    )
    # 两层缓存都必须守住上限
    assert s._block_cache.current_bytes <= s.config.cache.max_block_bytes
    assert len(s._block_cache) <= s.config.cache.max_block_sets


# --------------------------------------------------- 取消（T070、FR-042）


def test_index_cancellation_is_prompt(fixture_path):
    """索引可中断（FR-041）。"""
    from video_analyzer.adapters.ffmpeg.runner import CancelToken, Cancelled

    s = _session(fixture_path("basic.mp4"))
    token = CancelToken()
    token.cancel()

    with pytest.raises(Cancelled):
        for _ in s.iter_build_index(cancel=token):
            pass


def test_index_progress_reported(fixture_path):
    """进度必须有回报，否则 UI 无法显示进度条。"""
    s = _session(fixture_path("basic.mp4"))
    progresses = list(s.iter_build_index())
    assert progresses, "无进度回报"
    assert progresses[-1].fraction <= 1.0
    assert all(0 <= p.fraction <= 1.0 for p in progresses)
    assert any(p.stage_zh for p in progresses)


def test_light_mode_marks_unavailable_fields_as_none(fixture_path):
    """轻量索引：poc/slice_qp 为 None 而非 0（章程 I.1）。

    这条测试的意义在于：轻量模式是性能优化，但**不能以牺牲数据真实性
    为代价**。缺的字段必须显式为 None，让上层知道「这个值没有」，
    而不是拿 0 冒充。
    """
    from video_analyzer.core.index_builder import build_index

    s = _session(fixture_path("basic.mp4"))
    index = build_index(s.es, light=True)

    assert index.is_light
    assert index.frame_count == 60
    for e in index.entries:
        assert e.poc is None
        assert e.slice_qp is None
        assert e.display_order is None
        assert e.sps_ref is None
    # 但帧类型、大小、IDR 标志这些轻量模式能拿到的必须正确
    assert sum(1 for e in index.entries if e.is_idr) == 4
    assert all(e.size_bytes > 0 for e in index.entries)
    types = {e.frame_type.value for e in index.entries}
    assert types == {"I", "P", "B"}


def test_light_mode_is_much_faster(fixture_path):
    """轻量模式的存在理由 —— 必须真的更快。"""
    from video_analyzer.core.index_builder import build_index

    s = _session(fixture_path("basic.mp4"))

    t = time.monotonic()
    build_index(s.es, light=False)
    full = time.monotonic() - t

    t = time.monotonic()
    build_index(s.es, light=True)
    light = time.monotonic() - t

    assert light < full, f"轻量模式未更快：full={full:.3f}s light={light:.3f}s"


def test_auto_light_mode_threshold(fixture_path):
    """小流自动走完整模式（工具识别与 QP 立即可用）。"""
    from video_analyzer.core.index_builder import build_index

    s = _session(fixture_path("basic.mp4"))
    index = build_index(s.es)  # light=None → 自动
    assert not index.is_light, "60 帧的小流不应启用轻量模式"
    assert index.entries[0].slice_qp is not None


@pytest.mark.large
def test_auto_light_mode_on_large_stream(fixture_path):
    from video_analyzer.core.index_builder import build_index

    s = _session(fixture_path("large_1080p.h264"))
    index = build_index(s.es)
    assert index.is_light, "3000 帧的流应自动启用轻量模式"


def test_index_cancel_midway(fixture_path):
    """中途取消：已 yield 的进度有效，不留资源泄漏。"""
    from video_analyzer.adapters.ffmpeg.runner import CancelToken, Cancelled

    s = _session(fixture_path("basic.mp4"))
    token = CancelToken()
    seen = 0
    with pytest.raises(Cancelled):
        for _p in s.iter_build_index(cancel=token):
            seen += 1
            token.cancel()  # 第一次进度后立刻取消
    assert seen >= 1
