"""逐块数据提取（T088、FR-026、SC-007）。

数据来源（T087 spike 已验证）：

* **MV** —— ``AV_FRAME_DATA_MOTION_VECTORS``，``AVMotionVector`` 数组，
  ``motion_scale=4`` 即 1/4 像素精度
* **块级 QP** —— ``AV_FRAME_DATA_VIDEO_ENC_PARAMS``，
  ``h264dec.c`` 为每个宏块填 ``delta_qp = qscale_table[mb] - init_qp``，
  故 **实际 QP = par.qp + block.delta_qp**。这是逐宏块真值，
  不是 slice 级 —— 故 ``qp_granularity`` 为 BLOCK。

为什么用 PyAV 而非 ffprobe：ffprobe 8.0.1 只报 side data 类型，
不导出内容。这些数据只存在于 libavcodec 的 C 结构里。

**接口满足 plan 的前瞻性约束**：签名以帧为单位、返回本仓库模型、
不暴露子进程概念 —— v0.2 的 libde265 adapter 是 ctypes 绑定，
形态完全不同但满足同一协议。
"""

from __future__ import annotations

import gc
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from video_analyzer.models.cache import LruCache
from video_analyzer.models.blocks import (
    BlockInfo,
    BlockInfoSet,
    MotionVector,
)
from video_analyzer.models.enums import (
    AvailabilityState,
    MbType,
    QpGranularity,
    SourceKind,
)

# AVMotionVector（libavutil/motion_vector.h），align=True 匹配 C 结构对齐
MV_DTYPE = np.dtype(
    [
        ("source", "<i4"),
        ("w", "u1"),
        ("h", "u1"),
        ("src_x", "<i2"),
        ("src_y", "<i2"),
        ("dst_x", "<i2"),
        ("dst_y", "<i2"),
        ("flags", "<u8"),
        ("motion_x", "<i4"),
        ("motion_y", "<i4"),
        ("motion_scale", "<u2"),
    ],
    align=True,
)

# AVVideoBlockParams（libavutil/video_enc_params.h）
BLOCK_DTYPE = np.dtype(
    [
        ("src_x", "<i4"),
        ("src_y", "<i4"),
        ("w", "<i4"),
        ("h", "<i4"),
        ("delta_qp", "<i4"),
    ]
)

# AVVideoEncParams 头部字段偏移（64 位平台）
_ENC_NB_BLOCKS = (0, 4, "<u4")
_ENC_BLOCKS_OFFSET = (8, 16, "<u8")
_ENC_BLOCK_SIZE = (16, 24, "<u8")
_ENC_QP = (28, 32, "<i4")


class BlockDataUnavailable(Exception):
    """逐块数据不可得。携带中文原因。"""

    def __init__(self, message_zh: str, state: AvailabilityState) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh
        self.state = state


def pyav_available() -> bool:
    try:
        import av  # noqa: F401
    except ImportError:
        return False
    return True


@dataclass
class _FrameBlocks:
    """单帧的原始 side data 解析结果。"""

    qp_base: int | None = None
    blocks: np.ndarray | None = None
    mvs: np.ndarray | None = None
    mb_width: int | None = None
    mb_height: int | None = None


def _parse_enc_params(raw: bytes) -> tuple[int, np.ndarray]:
    """解析 AVVideoEncParams。返回 (基准 QP, 块数组)。"""
    def _u(spec):
        lo, hi, dt = spec
        return int(np.frombuffer(raw[lo:hi], dtype=dt)[0])

    nb_blocks = _u(_ENC_NB_BLOCKS)
    blocks_offset = _u(_ENC_BLOCKS_OFFSET)
    block_size = _u(_ENC_BLOCK_SIZE)
    qp = _u(_ENC_QP)

    if block_size < BLOCK_DTYPE.itemsize:
        raise BlockDataUnavailable(
            f"venc_params 块结构过小（{block_size} < {BLOCK_DTYPE.itemsize}），"
            "可能是 FFmpeg 版本不兼容",
            AvailabilityState.UNAVAILABLE_UNSUPPORTED,
        )

    end = blocks_offset + block_size * nb_blocks
    if end > len(raw):
        raise BlockDataUnavailable(
            "venc_params 数据不完整", AvailabilityState.UNAVAILABLE_DECODE_FAILED
        )

    if block_size == BLOCK_DTYPE.itemsize:
        arr = np.frombuffer(raw[blocks_offset:end], dtype=BLOCK_DTYPE)
    else:
        # block_size 大于已知结构 —— 按 stride 取前若干字节，
        # 兼容 FFmpeg 未来扩展 AVVideoBlockParams
        buf = np.frombuffer(raw[blocks_offset:end], dtype=np.uint8)
        strided = buf.reshape(nb_blocks, block_size)[:, : BLOCK_DTYPE.itemsize]
        arr = np.ascontiguousarray(strided).view(BLOCK_DTYPE).reshape(-1)
    return qp, arr


def _mb_type_from_mvs(has_mv: bool, is_intra_frame: bool) -> MbType:
    """由 MV 有无推断宏块类型分类。

    **这是有限的推断**：side data 不含 mb_type 原始值，
    只能区分「有 MV 的帧间块」与「无 MV 的块」。
    故 mb_type_raw 恒为 None，且不谎报具体的 intra/inter 子类型
    （章程 I.1：不猜）。
    """
    if is_intra_frame:
        return MbType.UNKNOWN
    return MbType.INTER_16X16 if has_mv else MbType.UNKNOWN


def _frame_blocks_sizeof(fb: "_FrameBlocks") -> int:
    """`_FrameBlocks` 的字节数 —— numpy 数组可精确实算。"""
    return sum(
        int(a.nbytes) for a in (fb.blocks, fb.mvs) if a is not None
    )


class FfmpegBlockDataProvider:
    """H.264 逐块数据来源。实现 adapters.base.BlockDataProvider 协议。"""

    codec = "h264"

    def __init__(self, es_path: Path) -> None:
        self._path = es_path
        # 有界 LRU（v0.5）。这里缓存的是**原始 numpy side data**
        # 而非 BlockInfoSet，故单帧远小于其余三个 adapter
        # （实测 1080p 300 帧仅 4MB），但仍随流长度增长，故一并设界。
        # 字节按 numpy 的 nbytes 实算 —— 不必用 block_set_sizeof 的估值。
        self._cache: LruCache[int, _FrameBlocks] = LruCache(
            max_items=256,
            max_bytes=64 * 1024 * 1024,
            sizeof=_frame_blocks_sizeof,
        )
        self._scanned_upto = -1

    def get_blocks(self, es, frame_number: int) -> BlockInfoSet:
        """取指定帧的逐块信息。不可用时返回 unavailable 而非抛异常。"""
        try:
            raw = self._frame_data(frame_number)
        except BlockDataUnavailable as exc:
            return BlockInfoSet.unavailable(frame_number, exc.state, exc.message_zh)
        except Exception as exc:  # noqa: BLE001
            return BlockInfoSet.unavailable(
                frame_number,
                AvailabilityState.UNAVAILABLE_DECODE_FAILED,
                f"逐块提取失败：{exc}",
            )

        if raw is None:
            return BlockInfoSet.unavailable(
                frame_number,
                AvailabilityState.UNAVAILABLE_NOT_LOADED,
                "该帧未产出逐块 side data",
            )
        return _build_set(frame_number, raw)

    # ------------------------------------------------------------ 内部

    def _frame_data(self, frame_number: int) -> _FrameBlocks | None:
        hit = self._cache.get(frame_number)
        if hit is not None:
            return hit
        self._scan(upto=frame_number)
        return self._cache.get(frame_number)

    def _scan(self, *, upto: int) -> None:
        """顺序解码到目标帧，缓存途中所有帧的 side data。

        PyAV 的解码是顺序的，故一次扫描顺便缓存前面的帧 ——
        与 decode.py 的批量策略一致。
        """
        try:
            import av
            from av.codec.context import Flags2
        except ImportError as exc:
            raise BlockDataUnavailable(
                "未安装 PyAV，逐块分析不可用（pip install av）",
                AvailabilityState.UNAVAILABLE_TOOL_MISSING,
            ) from exc

        container = av.open(str(self._path))
        try:
            stream = container.streams.video[0]
            ctx = stream.codec_context
            ctx.flags2 |= Flags2.export_mvs
            ctx.options = {"export_side_data": "venc_params"}

            for i, frame in enumerate(container.decode(stream)):
                if i in self._cache:
                    continue
                self._cache.put(i, _extract(frame))
                self._scanned_upto = max(self._scanned_upto, i)
                # 定期 gc：打破 PyAV 的 frame↔side_data 引用环
                # （见 GC_EVERY_FRAMES）。放在 break 之前 ——
                # 提前退出的扫描同样需要回收。
                if (i + 1) % GC_EVERY_FRAMES == 0:
                    gc.collect()
                if i >= upto:
                    break
        finally:
            container.close()
            gc.collect()


_SIDE_DATA_KEYS = ("MOTION_VECTORS", "VIDEO_ENC_PARAMS")
"""要取的 side data 键。按键取而非遍历 —— 少绕一层，与泄漏无关。"""

GC_EVERY_FRAMES = 8
"""每解多少帧强制一次 `gc.collect()`。

⚠️ **不是随手加的兜底，是 PyAV 15.1.0 的一个引用环的必要解药。**

`av/sidedata/sidedata.pyx` 里 `SideData.__init__` 执行
`self.frame = frame`，而 `Frame` 又持有 `_SideDataContainer`
（后者持有全部 `SideData`）—— 构成 frame ↔ side_data 引用环。
**环只能由 GC 回收，引用计数归零不了**，故每个访问过 `side_data`
的帧都会把自己的整幅像素缓冲留到下次 GC。

实测（1080p 解 240 帧，独立进程）：

| gc 间隔 | RSS 增量 | 耗时 |
|---|---|---|
| 不 gc | **+744 MB**（≈240 帧原始像素 712MB） | 0.7s |
| 每 8 帧 | **+48 MB** | 0.7s |
| 每 16 帧 | +72 MB | 0.7s |
| 每 64 帧 | +217 MB | 0.7s |

选 8：收益最大且**耗时完全不变**（0.7s，gc 的开销被解码掩盖）。

判定它是环而非真泄漏的依据：`gc.collect()` 能回收。
真泄漏（原生内存未 free）是 GC 碰不到的。
"""


def _extract(frame) -> _FrameBlocks:
    """从帧的 side data 取 MV 与逐块 QP。

    ⚠️ **访问 `frame.side_data` 会让该帧的整幅像素缓冲留到下次 GC**
    （PyAV 15.1.0 的 frame ↔ side_data 引用环）——
    解药是定期 `gc.collect()`，见 `GC_EVERY_FRAMES` 的实测表。
    与**怎么读**无关（遍历 / 下标 / `get()` 三种取法实测数字相同），
    只与「有没有访问过」有关，故本函数每帧只取一次 `container`。

    ⚠️ 量这类数时**必须每个变体开独立进程**：同一进程内连测多个变体，
    先跑的会把内存留给后跑的复用，得出「换个取法就不漏」的假象
    （v0.6 排查中我据此误判过一次，`get()` 一度看似只漏 1MB，
    真值与遍历相同）。
    """
    out = _FrameBlocks()
    container = frame.side_data  # 每帧只访问一次 —— 见上方说明
    for key in _SIDE_DATA_KEYS:
        sd = container.get(key)
        if sd is None:
            continue
        raw = bytes(sd)
        if key == "MOTION_VECTORS":
            out.mvs = np.frombuffer(raw, dtype=MV_DTYPE)
        else:
            out.qp_base, out.blocks = _parse_enc_params(raw)
    if out.blocks is not None and len(out.blocks):
        xs = out.blocks["src_x"]
        ys = out.blocks["src_y"]
        out.mb_width = int(xs.max() // 16) + 1
        out.mb_height = int(ys.max() // 16) + 1
    return out


def _build_set(frame_number: int, raw: _FrameBlocks) -> BlockInfoSet:
    """组装 BlockInfoSet。缺失的字段一律 None（章程 I.1）。"""
    if raw.blocks is None or raw.qp_base is None:
        # 只有 MV 没有 QP：仍然有价值，但 QP 必须标为不可用
        return _build_from_mv_only(frame_number, raw)

    mvs_by_mb: dict[tuple[int, int], list[MotionVector]] = {}
    if raw.mvs is not None:
        for mv in raw.mvs:
            key = (int(mv["dst_x"]) // 16, int(mv["dst_y"]) // 16)
            mvs_by_mb.setdefault(key, []).append(_to_mv(mv))

    is_intra = raw.mvs is None or len(raw.mvs) == 0
    blocks: list[BlockInfo] = []
    for b in raw.blocks:
        x, y = int(b["src_x"]), int(b["src_y"])
        mb_mvs = tuple(mvs_by_mb.get((x // 16, y // 16), ()))
        blocks.append(
            BlockInfo(
                x=x,
                y=y,
                width=int(b["w"]),
                height=int(b["h"]),
                mb_addr=len(blocks),
                mb_type=_mb_type_from_mvs(bool(mb_mvs), is_intra),
                mb_type_raw=None,  # side data 不含原始 mb_type，不猜
                qp=raw.qp_base + int(b["delta_qp"]),
                qp_granularity=QpGranularity.BLOCK,
                motion_vectors=mb_mvs,
                source=SourceKind.FFMPEG_DECODE,
            )
        )

    return BlockInfoSet(
        frame_decode_order=frame_number,
        availability=AvailabilityState.AVAILABLE,
        mb_width=raw.mb_width,
        mb_height=raw.mb_height,
        block_size=16,
        blocks=tuple(blocks),
        source=SourceKind.FFMPEG_DECODE,
    )


def _build_from_mv_only(frame_number: int, raw: _FrameBlocks) -> BlockInfoSet:
    """只有 MV 无 QP 的降级路径。QP 标为不可用，不伪装。"""
    if raw.mvs is None or not len(raw.mvs):
        return BlockInfoSet.unavailable(
            frame_number,
            AvailabilityState.UNAVAILABLE_NOT_LOADED,
            "该帧无逐块 side data（可能是纯帧内帧且未启用 venc_params）",
        )
    by_mb: dict[tuple[int, int], list[MotionVector]] = {}
    for mv in raw.mvs:
        key = (int(mv["dst_x"]) // 16, int(mv["dst_y"]) // 16)
        by_mb.setdefault(key, []).append(_to_mv(mv))

    blocks = [
        BlockInfo(
            x=mx * 16,
            y=my * 16,
            width=16,
            height=16,
            mb_type=MbType.INTER_16X16,
            qp=None,
            qp_granularity=QpGranularity.UNAVAILABLE,
            motion_vectors=tuple(mvs),
            source=SourceKind.FFMPEG_DECODE,
        )
        for (mx, my), mvs in sorted(by_mb.items(), key=lambda kv: (kv[0][1], kv[0][0]))
    ]
    return BlockInfoSet(
        frame_decode_order=frame_number,
        availability=AvailabilityState.AVAILABLE,
        blocks=tuple(blocks),
        source=SourceKind.FFMPEG_DECODE,
    )


def _to_mv(mv) -> MotionVector:
    """AVMotionVector → 本仓库模型。

    ``source`` 字段：负值表示前向（List0），正值表示后向（List1）。
    motion_x/y 已是 motion_scale 单位（H.264 为 4，即 1/4 像素），
    与 MotionVector.mv_x 的约定一致 —— 无需换算。
    """
    src = int(mv["source"])
    return MotionVector(
        part_x=int(mv["dst_x"]) - int(mv["w"]) // 2,
        part_y=int(mv["dst_y"]) - int(mv["h"]) // 2,
        part_w=int(mv["w"]),
        part_h=int(mv["h"]),
        list_idx=0 if src < 0 else 1,
        ref_idx=None,  # side data 不含参考索引
        mv_x=int(mv["motion_x"]),
        mv_y=int(mv["motion_y"]),
    )
