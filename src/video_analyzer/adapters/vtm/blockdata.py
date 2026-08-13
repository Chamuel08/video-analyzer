"""VTM 逐块数据 provider（v0.4 P6、SC-403）。

形态：**子进程 + 文本解析**（同 v0.1 的 FFmpeg 与 v0.3 的 libaom inspect，
与 v0.2 的 libde265 ctypes 不同）。这是 adapter 协议能容纳多种形态的
第三次检验。

⚠️ **VTM 的统计设施遇到 IBC/Palette 会抛异常**（research §8.1）——
`dtrace_blockstatistics.cpp` 的 switch 只覆盖 MODE_INTRA/MODE_INTER。
本 provider 检测该情形并给出指向真正原因的错误信息，
而非笼统的「解码失败」。截断的输出**不当完整数据用**（章程 I.1）。
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from video_analyzer.adapters.vtm.vtmbms import (
    BlockRecord,
    VtmbmsError,
    VtmbmsHeader,
    complete_pocs,
    group_by_block,
    parse_file,
)
from video_analyzer.models.cache import LruCache, block_set_sizeof
from video_analyzer.models.blocks import (
    AffineMotion,
    BlockInfo,
    BlockInfoSet,
    ExtraStat,
    GeoPartition,
    MotionVector,
)
from video_analyzer.models.enums import (
    AvailabilityState,
    MbType,
    QpGranularity,
    SourceKind,
)

DECODE_TIMEOUT = 300.0
"""VTM 比 FFmpeg 慢得多，给足预算但不无限等。"""

CHANNEL = "D_BLOCK_STATISTICS_CODED"
"""默认通道：只写实际编码用到的数据，体积小于 _ALL。"""

CHANNEL_ALL = "D_BLOCK_STATISTICS_ALL"
"""全量通道。**GPM 的划分线与多边形只在这条通道输出**
（`dtrace_blockstatistics.cpp:828`、`:848`），故 P7 的 GPM 图元
必须用它取数。

两条通道**不可同时用** —— VTM 在 `getAndStoreBlockStatistics`
里有 CHECK 断言。故要 GPM 就得单独跑一次。

实测代价（320x240 / 10 帧）：体积 1.99MB → 6.96MB（3.5 倍）、
耗时 101ms → 207ms（2 倍）。故**不默认开** ——
上层需要 GPM/Affine 图元时显式取（见 `get_geometry`）。
"""

_IBC_ERROR_MARKER = "Invalid prediction mode"
"""VTM 遇到 IBC/Palette 时抛的异常文本（research §8.1）。"""


class VtmUnavailable(Exception):
    def __init__(self, message_zh: str) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh


def default_decoder_path() -> Path:
    name = "DecoderApp.exe" if platform.system() == "Windows" else "DecoderApp"
    root = Path(__file__).resolve().parents[3].parent
    return root / "vendor" / "vtm" / name


def candidate_paths() -> list[Path]:
    out: list[Path] = []
    env = os.environ.get("VIDEO_ANALYZER_VTM_DECODER")
    if env:
        out.append(Path(env))
    out.append(default_decoder_path())
    found = shutil.which("DecoderApp")
    if found:
        out.append(Path(found))
    return out


def find_decoder(path: Path | None = None) -> Path:
    for cand in [path] if path else candidate_paths():
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return Path(cand)
    raise VtmUnavailable(
        "未找到 VTM 的 DecoderApp（运行 scripts/build_vtm.sh 构建）。"
        "VVC 的语法层与工具识别不受影响，仅逐块分析不可用。"
    )


def available(path: Path | None = None) -> bool:
    try:
        find_decoder(path)
    except VtmUnavailable:
        return False
    return True


@dataclass
class _DecodeRun:
    stats_path: Path
    output: str
    returncode: int

    @property
    def clean(self) -> bool:
        """解码器正常退出 —— 统计输出完整的前提。"""
        return self.returncode == 0


def _run_decoder(
    decoder: Path,
    es_path: Path,
    poc: int | None,
    tmpdir: Path,
    channel: str = CHANNEL,
) -> _DecodeRun:
    """跑 VTM 取统计输出。

    :param poc: 只取该 POC；None 取全部。
        按帧取数是实测可行的（research §8.2）—— UHD 全流会产出 GB 级文本。
    :param tmpdir: 调用方管理生命周期（用完要删 —— 单帧 UHD 约 25MB）
    :param channel: `CHANNEL`（默认）或 `CHANNEL_ALL`（GPM 需要）
    """
    stats = tmpdir / "stats.txt"
    rule = f"{channel}:poc>=0" if poc is None else f"{channel}:poc=={poc}"

    proc = subprocess.run(
        [
            str(decoder), "-b", str(es_path), "-o", os.devnull,
            f"--TraceFile={stats}", f"--TraceRule={rule}",
        ],
        capture_output=True, text=True, timeout=DECODE_TIMEOUT, check=False,
    )
    return _DecodeRun(
        stats_path=stats,
        output=(proc.stdout or "") + (proc.stderr or ""),
        returncode=proc.returncode,
    )


def _diagnose(output: str) -> str | None:
    """从 VTM 的输出里识别已知的失败原因。

    返回中文说明，或 None（无已知问题）。
    """
    if _IBC_ERROR_MARKER in output:
        return (
            "该码流含 IBC 或 Palette 编码的块，VTM 的 block statistics "
            "设施不支持（其 switch 只覆盖 MODE_INTRA/MODE_INTER，"
            "遇到 MODE_IBC/MODE_PLT 会抛异常）。"
            "这是 VTM 自身的限制，非本工具的缺陷。"
            "用 --IBC=0 编码的流可正常取数。"
        )
    return None


TRUNCATION_NOTE = (
    "VTM 的统计输出在此帧中断，故本帧数据不完整 —— 不作为有效数据用。"
)

PROVIDER_CACHE_ITEMS = 32
PROVIDER_CACHE_BYTES = 384 * 1024 * 1024
"""provider 侧二级缓存的上限（v0.5）。

比 session 的 512MB 小 —— provider 是二级缓存，
session 的 LRU 才是主缓存，两层都放满会重复占用。
"""


def _block_lru() -> "LruCache[int, BlockInfoSet]":
    return LruCache(
        max_items=PROVIDER_CACHE_ITEMS,
        max_bytes=PROVIDER_CACHE_BYTES,
        sizeof=block_set_sizeof,
    )


class VtmBlockDataProvider:
    """VVC 逐块数据来源（VTM 的 VTMBMS trace）。"""

    codec = "vvc"

    def __init__(self, es_path: Path, decoder: Path | None = None) -> None:
        self.es_path = Path(es_path)
        self._decoder_override = decoder
        # **有界 LRU 而非无界 dict**（v0.5）：此前一次全流解码会把
        # 全部帧的 BlockInfoSet 永久留住，内存随**流长度**增长
        # （与分辨率无关，长流必爆）。字节上限按 session 的一半给 ——
        # provider 只是二级缓存，session 的 LRU 才是主缓存。
        self._cache: LruCache[int, BlockInfoSet] = _block_lru()
        self._chroma_cache: LruCache[int, BlockInfoSet] = _block_lru()
        """色度树的块（双树时与亮度划分不同）。见 get_chroma_blocks。"""
        self._geo_cache: LruCache[int, BlockInfoSet] = _block_lru()
        """`_ALL` 通道的块（含 GPM 图元）。见 get_geometry。

        与 `_cache` 分开：两条通道互斥，是两次独立解码的产物。
        混用会让「默认浏览」也背上 ALL 的 3.5 倍体积。
        """

    def get_blocks(self, es, frame_number: int) -> BlockInfoSet:
        hit = self._cache.get(frame_number)
        if hit is not None:
            return hit
        try:
            result = self._extract(frame_number)
        except VtmUnavailable as exc:
            return BlockInfoSet.unavailable(
                frame_number,
                AvailabilityState.UNAVAILABLE_TOOL_MISSING,
                exc.message_zh,
            )
        except subprocess.TimeoutExpired:
            return BlockInfoSet.unavailable(
                frame_number,
                AvailabilityState.UNAVAILABLE_DECODE_FAILED,
                f"VTM 解码超时（{DECODE_TIMEOUT:.0f}s）",
            )
        except Exception as exc:  # noqa: BLE001 — 取数失败不得崩溃
            return BlockInfoSet.unavailable(
                frame_number,
                AvailabilityState.UNAVAILABLE_DECODE_FAILED,
                f"逐块提取失败：{exc}",
            )
        self._cache.put(frame_number, result)
        return result

    def get_chroma_blocks(self, es, frame_number: int) -> BlockInfoSet:
        """取色度树的块（VVC 双树特有）。

        **不在 BlockDataProvider 协议里** —— 那是 VVC 独有的概念，
        加进协议会让其余三个标准背上一个空实现（SC-206：
        协议不得为某个标准改动）。上层按 codec 判断是否调用。

        帧内切片启用双树时（`sps_qtbtt_dual_tree_intra_flag=1`），
        色度的划分与亮度不同；帧间切片共用一棵树，此时返回空集。
        """
        hit = self._chroma_cache.get(frame_number)
        if hit is None:
            self.get_blocks(es, frame_number)  # 一次提取填两个缓存
            hit = self._chroma_cache.get(frame_number)
        return hit or BlockInfoSet.unavailable(
            frame_number,
            AvailabilityState.UNAVAILABLE_NOT_LOADED,
            "该帧无色度树数据（未启用双树，或提取失败）",
        )

    def get_geometry(self, es, frame_number: int) -> BlockInfoSet:
        """取含 GPM 与 Affine 图元的块（P7）。

        **不在 BlockDataProvider 协议里**，理由同 `get_chroma_blocks`。

        与 `get_blocks` 的区别是**通道**：GPM 的划分线与多边形只在
        `D_BLOCK_STATISTICS_ALL` 输出，而两条通道互斥（VTM 内有 CHECK
        断言），故这里要单独跑一次解码。实测体积 3.5 倍、耗时 2 倍
        （见 CHANNEL_ALL）—— 所以不合并到默认路径，
        上层只在用户开启 GPM/Affine 叠加层时调。

        Affine 在两条通道都有输出，故只要 Affine 的话 `get_blocks`
        就够了 —— 本方法是为 GPM 而存在。
        """
        hit = self._geo_cache.get(frame_number)
        if hit is not None:
            return hit
        try:
            result = self._extract(frame_number, channel=CHANNEL_ALL)
        except VtmUnavailable as exc:
            return BlockInfoSet.unavailable(
                frame_number,
                AvailabilityState.UNAVAILABLE_TOOL_MISSING,
                exc.message_zh,
            )
        except subprocess.TimeoutExpired:
            return BlockInfoSet.unavailable(
                frame_number,
                AvailabilityState.UNAVAILABLE_DECODE_FAILED,
                f"VTM 解码超时（{DECODE_TIMEOUT:.0f}s）",
            )
        except Exception as exc:  # noqa: BLE001 — 取数失败不得崩溃
            return BlockInfoSet.unavailable(
                frame_number,
                AvailabilityState.UNAVAILABLE_DECODE_FAILED,
                f"几何图元提取失败：{exc}",
            )
        self._geo_cache.put(frame_number, result)
        return result

    def _extract(self, frame_number: int, *, channel: str = CHANNEL) -> BlockInfoSet:
        """提取该帧，并把同一次解码里的其余帧一并填进缓存。

        VTM 是全流解码 —— 一次跑就产出全部帧的统计。故按帧丢弃其余
        结果会让「浏览 10 帧」跑 10 次解码。缓存全部帧后只跑一次。

        代价是内存：全部帧的 BlockInfoSet 常驻。320x240/10 帧实测
        2874 条记录尚可；UHD 长流需要按帧调用（`--TraceRule` 的
        `poc==N` 支持，research §8.2）—— 那是后续按需优化的接口，
        当前流规模下先取一次解码的收益。
        """
        decoder = find_decoder(self._decoder_override)
        tmpdir = Path(tempfile.mkdtemp(prefix="va_vtm_"))
        try:
            return self._extract_in(decoder, frame_number, tmpdir, channel)
        finally:
            # 单帧 UHD 约 25MB，全流可达 GB 级 —— 必须清理
            shutil.rmtree(tmpdir, ignore_errors=True)

    def _extract_in(
        self, decoder: Path, frame_number: int, tmpdir: Path, channel: str = CHANNEL
    ) -> BlockInfoSet:
        run = _run_decoder(decoder, self.es_path, None, tmpdir, channel)
        reason = _diagnose(run.output)

        if not run.stats_path.exists():
            return BlockInfoSet.unavailable(
                frame_number,
                AvailabilityState.UNAVAILABLE_DECODE_FAILED,
                reason or f"VTM 未产出统计输出（退出码 {run.returncode}）",
            )

        try:
            header, by_poc = parse_file(run.stats_path)
        except VtmbmsError as exc:
            return BlockInfoSet.unavailable(
                frame_number,
                AvailabilityState.UNAVAILABLE_DECODE_FAILED,
                reason or exc.message_zh,
            )

        # VTMBMS 按 POC 索引。POC 的出现顺序即解码顺序 ——
        # trace 是解码期写出的，故第 n 个出现的 POC 就是第 n 个解码帧。
        pocs = list(by_poc)
        if frame_number >= len(pocs):
            detail = reason or (
                f"该帧无统计数据（流中只有 {len(pocs)} 帧的输出）"
            )
            return BlockInfoSet.unavailable(
                frame_number, AvailabilityState.UNAVAILABLE_NOT_LOADED, detail
            )

        # **解码器异常退出时最后一帧是截断的**（research §8.1）——
        # 前面的帧完整，最后一帧不得当有效数据用（章程 I.1）。
        # 原实现把截断帧标成「本帧数据完整」，那是在伪装数据完整性。
        intact = set(pocs) if run.clean else complete_pocs(by_poc)
        if pocs[frame_number] not in intact:
            return BlockInfoSet.unavailable(
                frame_number,
                AvailabilityState.UNAVAILABLE_DECODE_FAILED,
                f"{reason + ' ' if reason else ''}{TRUNCATION_NOTE}",
            )

        # 一次解码填全部帧的缓存（截断的最后一帧除外，理由同上）。
        # 两条通道各填各的缓存 —— 混用会让默认路径背上 ALL 的体积。
        luma_cache = self._geo_cache if channel == CHANNEL_ALL else self._cache
        result: BlockInfoSet | None = None
        for idx, poc in enumerate(pocs):
            if poc not in intact:
                continue
            records = group_by_block(by_poc[poc])
            # 默认给亮度树 —— 协议的 get_blocks 没有分量参数（SC-206：
            # 协议不得为某个标准改动）。色度树经 get_chroma_blocks 取，
            # 供 P7 的双树分量切换用。
            if channel != CHANNEL_ALL:
                self._chroma_cache.put(
                    idx, _to_block_info_set(idx, poc, header, records, chroma=True)
                )
            luma = _to_block_info_set(idx, poc, header, records, chroma=False)
            if idx == frame_number:
                result = luma
            else:
                luma_cache.put(idx, luma)

        if result is None:  # 不该发生（前面已查过范围与截断）
            return BlockInfoSet.unavailable(
                frame_number,
                AvailabilityState.UNAVAILABLE_NOT_LOADED,
                reason or "该帧无统计数据",
            )

        if reason:
            # 本帧在中断点之前，数据完整；同时说明流的限制，
            # 让用户知道后续帧为何不可用。
            return result.model_copy(
                update={"unavailable_reason_zh": f"{reason}（本帧在中断点之前，数据完整）"}
            )
        return result


# ---------------------------------------------------------------- 转换

# VVC 的 PredMode（TypeDef.h:537）
_MODE_INTER, _MODE_INTRA, _MODE_IBC, _MODE_PLT = 0, 1, 2, 3


def _mb_type_of(rec: dict, *, chroma: bool = False) -> MbType:
    """VVC 的 PredMode + CU 尺寸 → 本仓库 MbType。

    **MbType 是 H.264 语汇**（INTER_16X16 等），而 VVC 的 CU 到 128x128。
    故按「帧内/帧间 + 尺寸档位」映射到最接近的取值，
    原始 PredMode 保留在 `mb_type_raw`（章程 I：不丢信息）。
    """
    mode = rec.get("PredMode")
    if mode is None:
        # 色度树的记录不含 PredMode —— 双树只在帧内切片启用，
        # 故色度 CU 必是帧内。这不是推测，是双树的定义
        # （sps_qtbtt_dual_tree_intra_flag 只作用于 I 切片）。
        if chroma:
            return MbType.INTRA_16X16
        return MbType.UNKNOWN
    if rec.get("SkipFlag"):
        return MbType.SKIP
    if mode == _MODE_IBC:
        return MbType.INTRA_PCM  # 帧内块拷贝，最接近的分类
    if mode == _MODE_PLT:
        return MbType.INTRA_PCM  # 调色板同属屏幕内容工具
    if mode == _MODE_INTRA:
        return MbType.INTRA_16X16
    if mode == _MODE_INTER:
        if rec.get("MergeFlag"):
            return MbType.DIRECT
        return MbType.INTER_16X16
    return MbType.UNKNOWN


MV_QUARTER_PEL_SCALE = 4
"""MotionVector.mv_x/mv_y 的约定单位：1/4 像素（models/blocks.py）。"""


def _to_quarter_pel(value: int, scale: int) -> int:
    """把 `scale` 分之一像素的值换算成 1/4 像素。

    MVL0/MVL1 的声明是 `Scale: 4` —— VTM 在写出前已从内部的 1/16
    右移到 1/4（`MV_FRACTIONAL_BITS_DIFF`），故这两项无需换算。
    但 `MotionBufL0/L1` 声明的是 `Scale: 16`，故不能假定所有向量项
    都是 1/4（章程 I.1：按声明取值，不假定）。
    """
    if scale == MV_QUARTER_PEL_SCALE or scale <= 0:
        return value
    return round(value * MV_QUARTER_PEL_SCALE / scale)


def _motion_vectors(
    rec: dict, x: int, y: int, w: int, h: int, scales: dict[str, int]
) -> tuple[MotionVector, ...]:
    """从 MVL0/MVL1 构造运动矢量。

    分区就是整个 CU：`_CODED` 通道的 MV 是 PU 级的，而 VVC 取消了
    H.264 式的 CU 内多分区（PU 与 CU 同域，除 GPM/Affine 另有图元），
    故 part_* 用 CU 自身的位置与尺寸 —— MotionVector 要求
    part_w/h > 0，填 0 会被 pydantic 拒绝。
    """
    out: list[MotionVector] = []
    for name, list_idx in (("MVL0", 0), ("MVL1", 1)):
        mv = rec.get(name)
        if not isinstance(mv, tuple) or len(mv) != 2:
            continue
        scale = scales.get(name, MV_QUARTER_PEL_SCALE)
        ref_idx = rec.get(f"RefIdxL{list_idx}")
        out.append(
            MotionVector(
                part_x=x,
                part_y=y,
                part_w=max(w, 1),
                part_h=max(h, 1),
                list_idx=list_idx,
                ref_idx=ref_idx if isinstance(ref_idx, int) else None,
                mv_x=_to_quarter_pel(int(mv[0]), scale),
                mv_y=_to_quarter_pel(int(mv[1]), scale),
            )
        )
    return tuple(out)


def _geo_partitions(
    rec: BlockRecord, scales: dict[str, int]
) -> tuple[GeoPartition, ...]:
    """构造 GPM 的几何划分（P7）。

    数据来自两处，各自可能单独存在：

    * `GeoPartitioning`（CU 级，一条）—— 划分线端点。
      **坐标是 CU 相对的**：VTM 的 `retrieveGeoPolygons` 给多边形加了
      `TL` 偏移、给 `linePositions` 没加（源码 :471 的循环只遍历
      `geoPartitions`）。此处补上偏移使上层坐标系统一
      （章程 IV：工具的怪癖封在 adapter 内）。
    * `GeoMVL0`/`GeoMVL1`（分区级，每分区一条）—— 多边形角点
      （已是绝对坐标）与该分区的 MV。
    """
    line = rec.values.get("GeoPartitioning")
    line_abs: tuple[int, int, int, int] | None = None
    if isinstance(line, tuple) and len(line) == 4:
        line_abs = (
            line[0] + rec.x, line[1] + rec.y,
            line[2] + rec.x, line[3] + rec.y,
        )

    # 按出现顺序聚合分区：同一分区的 L0/L1 共享同一个多边形
    parts: list[tuple[tuple[tuple[int, int], ...], list[MotionVector]]] = []
    for stat in rec.polygons:
        if not stat.name.startswith("Geo"):
            continue
        entry = next((p for p in parts if p[0] == stat.polygon), None)
        if entry is None:
            entry = (stat.polygon, [])
            parts.append(entry)
        if stat.vector is None:
            continue
        scale = scales.get(stat.name, MV_QUARTER_PEL_SCALE)
        xs = [p[0] for p in stat.polygon]
        ys = [p[1] for p in stat.polygon]
        entry[1].append(
            MotionVector(
                part_x=min(xs), part_y=min(ys),
                part_w=max(max(xs) - min(xs), 1),
                part_h=max(max(ys) - min(ys), 1),
                list_idx=1 if stat.name.endswith("L1") else 0,
                mv_x=_to_quarter_pel(stat.vector[0], scale),
                mv_y=_to_quarter_pel(stat.vector[1], scale),
            )
        )

    if not parts:
        if line_abs is None:
            return ()
        # 只有划分线 —— 如实给线，不编造多边形（章程 I.1）
        return (
            GeoPartition(
                line_x0=line_abs[0], line_y0=line_abs[1],
                line_x1=line_abs[2], line_y1=line_abs[3],
            ),
        )

    # 划分线是 CU 级的，两个分区共用一条 —— 只挂在第一个分区上，
    # 免得渲染时重复画同一条线
    return tuple(
        GeoPartition(
            polygon=polygon,
            line_x0=line_abs[0] if line_abs and idx == 0 else None,
            line_y0=line_abs[1] if line_abs and idx == 0 else None,
            line_x1=line_abs[2] if line_abs and idx == 0 else None,
            line_y1=line_abs[3] if line_abs and idx == 0 else None,
            motion_vectors=tuple(mvs),
        )
        for idx, (polygon, mvs) in enumerate(parts)
    )


def _affine_motions(
    rec: BlockRecord, scales: dict[str, int]
) -> tuple[AffineMotion, ...]:
    """构造仿射控制点 MV（P7）。

    VTM 恒写三个控制点（左上、右上、左下），4 参数模型下第三点是
    导出的 —— **不判断哪个是导出的**，如实全给
    （`AffineType` 已在 extra 里说明是 4 还是 6 参数）。
    """
    out: list[AffineMotion] = []
    for name, list_idx in (("AffineMVL0", 0), ("AffineMVL1", 1)):
        pts = rec.values.get(name)
        if not isinstance(pts, tuple) or len(pts) < 2:
            continue
        scale = scales.get(name, MV_QUARTER_PEL_SCALE)
        out.append(
            AffineMotion(
                list_idx=list_idx,
                control_points=tuple(
                    (_to_quarter_pel(p[0], scale), _to_quarter_pel(p[1], scale))
                    for p in pts
                ),
                block_x=rec.x,
                block_y=rec.y,
                block_w=max(rec.width, 1),
                block_h=max(rec.height, 1),
            )
        )
    return tuple(out)


def _mv_scales(header: VtmbmsHeader) -> dict[str, int]:
    """从头部声明取各向量项的 Scale。"""
    out: dict[str, int] = {}
    for name in (
        "MVL0", "MVL1", "GeoMVL0", "GeoMVL1", "AffineMVL0", "AffineMVL1",
    ):
        decl = header.by_name(name)
        out[name] = decl.scale if decl and decl.scale else MV_QUARTER_PEL_SCALE
    return out


def _to_block_info_set(
    frame_number: int,
    poc: int,
    header: VtmbmsHeader,
    records: list[BlockRecord],
    *,
    chroma: bool = False,
) -> BlockInfoSet:
    """VTMBMS 的块记录 → BlockInfoSet。

    :param chroma: 取色度树而非亮度树（双树时两者划分不同）。
        P7 的「双树分量切换」由上层选择传哪个。

    色度树只在帧内切片启用双树时才有记录，帧间帧取 chroma=True
    会得到空集 —— 那不是错误，是「该帧两分量共用一棵树」。
    """
    picked = [r for r in records if r.is_chroma_tree == chroma]
    scales = _mv_scales(header)

    infos: list[BlockInfo] = []
    for rec in sorted(picked, key=lambda r: (r.y, r.x)):
        vals = rec.values
        qp = vals.get("QP_Chroma" if chroma else "QP")
        pred_mode = vals.get("PredMode")
        infos.append(
            BlockInfo(
                x=rec.x,
                y=rec.y,
                width=rec.width,
                height=rec.height,
                mb_addr=len(infos),
                mb_type=_mb_type_of(vals, chroma=chroma),
                mb_type_raw=pred_mode if isinstance(pred_mode, int) else None,
                qp=qp if isinstance(qp, int) else None,
                qp_granularity=(
                    QpGranularity.BLOCK if isinstance(qp, int)
                    else QpGranularity.UNAVAILABLE
                ),
                motion_vectors=_motion_vectors(
                    vals, rec.x, rec.y, rec.width, rec.height, scales
                ),
                geo_partitions=_geo_partitions(rec, scales),
                affine_mvs=_affine_motions(rec, scales),
                source=SourceKind.VTM_TRACE,
                extra=_extra_of(vals, header),
            )
        )

    # CTU 尺寸未知时用最大块尺寸推断 —— VTMBMS 不直接给 CTU 尺寸。
    # 这只用于 block_at 的快速索引，命中不了会退化为线性扫描，故不必精确。
    block_size = max((r.width for r in picked), default=0)
    grid = max(block_size, 1)

    return BlockInfoSet(
        frame_decode_order=frame_number,
        poc=poc,
        availability=(
            AvailabilityState.AVAILABLE if infos
            else AvailabilityState.UNAVAILABLE_NOT_LOADED
        ),
        unavailable_reason_zh=(
            "" if infos else "该帧无双树色度记录（未启用双树或非帧内切片）"
        ),
        mb_width=(header.width + grid - 1) // grid,
        mb_height=(header.height + grid - 1) // grid,
        block_size=block_size,
        blocks=tuple(infos),
        source=SourceKind.VTM_TRACE,
    )


# QTMT 划分树与双树的字段 —— SC-403 的数据基础。
# 只挑与叠加层/块详情相关的项：VTMBMS 有 65 个声明项，全塞进 extra
# 会让块详情面板不可读。`SplitSeries` 的范围是 uint64
# （头部声明 [0, 18446744073709551615]），VTM 却按 int 写出 ——
# 保留原值不做解释，划分形态由 QT/BT/MT_Depth 表达。
_EXTRA_KEYS = (
    "Depth", "QT_Depth", "BT_Depth", "MT_Depth", "SplitSeries",
    "Depth_Chroma", "QT_Depth_Chroma", "BT_Depth_Chroma", "MT_Depth_Chroma",
    "SplitSeries_Chroma", "QP_Chroma", "ChromaQPAdj_Chroma",
    "Luma_IntraMode", "Chroma_IntraMode", "MergeFlag", "MergeIdx", "MergeType",
    "InterDir", "Cbf_Y", "Cbf_Cb", "Cbf_Cr", "MTS_Y", "MTS_Cb", "MTS_Cr",
    "ChromaQPAdj", "SkipFlag", "MultiRefIdx", "RootCbf",
    "AffineFlag", "AffineType", "MMVDMergeFlag", "MMVDSkipFlag", "BCWIndex",
    "MVPIdxL0", "MVPIdxL1", "MVDL0", "MVDL1",
    "LFNSTIdx", "JointCbCr", "BDPCM", "BDPCMChroma", "TileIdx",
)


def _extra_of(rec: dict, header: VtmbmsHeader) -> dict[str, ExtraStat]:
    """保留 QTMT 划分与工具标志到 extra。

    只挑与叠加层/块详情相关的项 —— VTMBMS 有 65 个统计项，
    全塞进 extra 会让块详情面板不可读。

    `ExtraStat.kind` 的取值**刻意对齐 VTMBMS 的类型体系**
    （models/blocks.py 的注释写明了这个设计），故直接从头部声明取：
    Flag→flag、Integer→range、Vector→vector。取值范围与缩放因子
    也一并带上 —— 那是渲染时决定色标区间与 MV 长度所需。
    """
    out: dict[str, ExtraStat] = {}
    for key in _EXTRA_KEYS:
        if key not in rec:
            continue
        decl = header.by_name(key)
        value = rec[key]
        # ExtraStat.value 只容纳 int 与 (x, y) —— line/affine/polygon
        # 是 P7 的图元，走 overlay 的专用通路而非 extra（塞进来会被
        # pydantic 拒绝，或退化成 None 丢掉数据）。
        if isinstance(value, int):
            kept: int | tuple[int, int] | None = value
        elif (
            isinstance(value, tuple)
            and len(value) == 2
            and all(isinstance(v, int) for v in value)
        ):
            kept = (value[0], value[1])
        else:
            continue
        out[key] = ExtraStat(
            name=key,
            value=kept,
            kind=_extra_kind(decl.kind if decl else "integer"),
            value_range=decl.value_range if decl else None,
            vector_scale=decl.scale if decl else None,
            source=SourceKind.VTM_TRACE,
        )
    return out


def _extra_kind(vtmbms_kind: str) -> str:
    """VTMBMS 类型 → ExtraStat.kind。"""
    if vtmbms_kind == "flag":
        return "flag"
    if vtmbms_kind in ("vector", "vector_polygon", "affine"):
        return "vector"
    return "range"
