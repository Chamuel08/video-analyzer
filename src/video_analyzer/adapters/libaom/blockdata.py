"""AV1 逐块数据提取（libaom inspect）。

**策略：全量抓取 + 整帧缓存**（用户决策）。

首次访问某帧时用 `-A` 抓齐全部 16 层并缓存，代价是 UHD 下约 470ms
（v0.3 research §4 实测）；此后所有叠加层切换都是缓存命中（0ms），
且冷门层（palette / cfl_alpha / intrabc / seg_id）立即可用无需二次抓取。

对比按需选层：首帧 51–157ms 但每次切叠加层都要重新抓。
全量一次对「数据要全」这个目标更优，且 470ms 仍在 SC-002
的首帧预算（UHD ≤15s）内。

**自描述映射表**：inspect 输出 13 个 `<name>Map` 字段把符号名映射到整数，
故本模块**不硬编码 libaom 枚举** —— 直接读映射表反查。
这与 HEVC 形成对比（libde265 的位域含义只能读源码）。
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from video_analyzer.models.cache import LruCache, block_set_sizeof
from video_analyzer.models.blocks import (
    BlockInfo,
    BlockInfoSet,
    ExtraStat,
    MotionVector,
)
from video_analyzer.models.enums import (
    AvailabilityState,
    MbType,
    QpGranularity,
    SourceKind,
)

INSPECT_TIMEOUT = 120.0

# inspect 的 -A 会输出这些逐块数组（非 Map 后缀的 list 字段）
SCALAR_LAYERS = (
    "blockSize", "transformSize", "transformType", "mode", "uv_mode",
    "motion_mode", "compound_type", "skip", "intrabc", "palette",
    "uv_palette", "cdef_level", "cdef_strength", "delta_q", "seg_id",
    "cfl_alpha_idx", "cfl_alpha_sign", "dualFilterType",
)
PAIR_LAYERS = ("filter", "referenceFrame")
MV_LAYER = "motionVectors"

# 帧级标量
FRAME_SCALARS = (
    "frame", "showFrame", "frameType", "baseQIndex",
    "tileCols", "tileRows", "deltaQPresentFlag", "deltaQRes",
)

MV_SCALE = 8
"""AV1 的 MV 精度是 1/8 像素（H.264/HEVC 是 1/4）。

这直接影响 MV 箭头长度与 YUView CSV 的 scaleFactor —— 用错会让
运动矢量显示为实际值的两倍。
"""


class InspectUnavailable(Exception):
    def __init__(self, message_zh: str) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh


def default_inspect_path() -> Path:
    name = "inspect.exe" if platform.system() == "Windows" else "inspect"
    root = Path(__file__).resolve().parents[3].parent
    return root / "vendor" / "libaom" / name


def candidate_paths() -> list[Path]:
    out = []
    env = os.environ.get("VIDEO_ANALYZER_LIBAOM_INSPECT")
    if env:
        out.append(Path(env))
    out.append(default_inspect_path())
    return out


def find_inspect(path: Path | None = None) -> Path:
    for cand in [path] if path else candidate_paths():
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return Path(cand)
    raise InspectUnavailable(
        "未找到 libaom 的 inspect（运行 scripts/build_libaom.sh 构建）。"
        "AV1 的语法层与工具识别不受影响，仅逐块分析不可用。"
    )


def available(path: Path | None = None) -> bool:
    try:
        find_inspect(path)
    except InspectUnavailable:
        return False
    return True



@dataclass
class _FrameJson:
    """inspect 输出的单帧 JSON（已解析）。"""

    raw: dict
    maps: dict[str, dict[int, str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # 反转 <name>Map：inspect 给的是 名→值，我们要 值→名
        for key, value in self.raw.items():
            if key.endswith("Map") and isinstance(value, dict):
                base = key[:-3]
                self.maps[base] = {v: k for k, v in value.items()}

    def label(self, layer: str, value: int) -> str | None:
        """用自描述映射表反查符号名 —— 不硬编码 libaom 枚举。"""
        return self.maps.get(layer, {}).get(value)

    def grid(self) -> tuple[int, int]:
        bs = self.raw.get("blockSize") or []
        if not bs or not isinstance(bs[0], list):
            return 0, 0
        return len(bs), len(bs[0])  # (rows, cols)


def _run_inspect(inspect: Path, ivf_path: Path, limit: int) -> list[dict]:
    """跑 inspect 并解析 JSON。

    `-A` 抓全部层（用户决策：全量 + 缓存）。
    `--limit` 只能「从头解到第 n 帧」，libaom 无随机访问
    （research §2）—— 故顺带缓存途中所有帧。
    """
    proc = subprocess.run(
        [str(inspect), "-A", f"--limit={limit}", str(ivf_path)],
        capture_output=True, timeout=INSPECT_TIMEOUT, check=False,
    )
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf8", "replace").strip().splitlines()[-2:]
        raise InspectUnavailable(f"inspect 执行失败：{' '.join(tail)}")

    raw = proc.stdout.decode("utf8", "replace").strip()
    # inspect 输出形如 [{...},{...},] —— 尾部有多余逗号，JSON 不合法
    raw = raw.rstrip().rstrip(",").rstrip()
    if not raw.endswith("]"):
        raw += "]"
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise InspectUnavailable(f"inspect 输出不是合法 JSON：{exc}") from exc
    # inspect 在输出末尾会留一个 null 占位项（实测），须过滤 ——
    # 否则 _build 会拿到 None 并抛 AttributeError
    return [f for f in parsed if isinstance(f, dict)]


def _mb_type_of(fj: _FrameJson, mode_value: int, skip: int, intrabc: int) -> MbType:
    """AV1 的预测模式 → 本仓库 MbType。

    用**映射表反查符号名**再分类，不依赖枚举数值 ——
    libaom 升级调整枚举顺序也不会错。
    """
    if skip:
        return MbType.SKIP
    if intrabc:
        return MbType.INTRA_PCM  # 帧内块拷贝，最接近的分类
    name = fj.label("mode", mode_value) or ""
    # AV1 的帧内模式：DC/V/H/D45.../PAETH/SMOOTH/CFL
    intra_names = (
        "DC_PRED", "V_PRED", "H_PRED", "D45", "D135", "D113", "D157",
        "D203", "D67", "SMOOTH", "PAETH", "UV_CFL",
    )
    if any(name.startswith(p) for p in intra_names):
        return MbType.INTRA_16X16
    if name in ("NEARESTMV", "NEARMV", "GLOBALMV", "NEWMV"):
        return MbType.INTER_16X16
    if name.startswith(("NEAREST_", "NEAR_", "GLOBAL_", "NEW_")):
        return MbType.INTER_8X8  # 复合预测
    return MbType.UNKNOWN



def _block_size_px(fj: _FrameJson, value: int, mi_size: int) -> tuple[int, int]:
    """blockSize 枚举值 → 像素尺寸。

    从映射表反查符号名（如 "BLOCK_16X8"）再解析，不硬编码枚举顺序。
    解析失败时退化为一个 MI 单元 —— 不猜（章程 I.1）。
    """
    name = fj.label("blockSize", value)
    if not name or not name.startswith("BLOCK_"):
        return mi_size, mi_size
    dims = name[len("BLOCK_"):]
    if "X" not in dims:
        return mi_size, mi_size
    w_s, _, h_s = dims.partition("X")
    try:
        return int(w_s), int(h_s)
    except ValueError:
        return mi_size, mi_size


# ------------------------------------------------------------ Provider


class LibaomBlockDataProvider:
    """AV1 逐块数据来源。满足 adapters.base.BlockDataProvider 协议。

    协议签名未改（SC-206 保持）—— 「抓哪些层」是 adapter 内部决策，
    不泄漏到协议。
    """

    codec = "av1"

    def __init__(
        self,
        es_path: Path,
        *,
        inspect_path: Path | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> None:
        self._es_path = es_path
        self._inspect_path = inspect_path
        self._width = width
        self._height = height
        # 有界 LRU（v0.5）：此前是无界 dict，内存随**流长度**增长。
        # 见 models/cache.py 的 block_set_sizeof。
        self._cache: LruCache[int, BlockInfoSet] = LruCache(
            max_items=16, max_bytes=384 * 1024 * 1024, sizeof=block_set_sizeof
        )
        self._ivf_path: Path | None = None
        self._scanned_upto = -1

    def get_blocks(self, es, frame_number: int) -> BlockInfoSet:
        hit = self._cache.get(frame_number)
        if hit is not None:
            return hit
        try:
            self._extract_upto(frame_number)
        except InspectUnavailable as exc:
            return BlockInfoSet.unavailable(
                frame_number,
                AvailabilityState.UNAVAILABLE_TOOL_MISSING,
                exc.message_zh,
            )
        except Exception as exc:  # noqa: BLE001
            return BlockInfoSet.unavailable(
                frame_number,
                AvailabilityState.UNAVAILABLE_DECODE_FAILED,
                f"逐块提取失败：{exc}",
            )
        return self._cache.get(frame_number) or BlockInfoSet.unavailable(
            frame_number,
            AvailabilityState.UNAVAILABLE_NOT_LOADED,
            "该帧未产出逐块数据（可能超出流长度）",
        )

    # ------------------------------------------------------------ 内部

    def _ensure_ivf(self) -> Path:
        """OBU 流 → IVF。inspect 只吃 IVF（research §2 实测）。"""
        if self._ivf_path and self._ivf_path.exists():
            return self._ivf_path
        import tempfile

        from video_analyzer.adapters.libaom.ivf import is_ivf, obu_stream_to_ivf

        data = self._es_path.read_bytes()
        if is_ivf(data[:4]):
            self._ivf_path = self._es_path
            return self._ivf_path

        if not self._width or not self._height:
            raise InspectUnavailable(
                "OBU→IVF 封装需要图像尺寸 —— 应由序列头提供"
            )
        tmp = Path(tempfile.mkdtemp(prefix="va_av1_")) / "es.ivf"
        obu_stream_to_ivf(data, tmp, width=self._width, height=self._height)
        self._ivf_path = tmp
        return tmp

    def _extract_upto(self, target: int) -> None:
        """抓到目标帧（含），途中所有帧一并缓存。

        libaom 无随机访问（只有 --limit）—— 顺序解码是唯一选择，
        故顺带缓存是免费的（反正都解了）。
        """
        # ⚠️ 不再用 `_scanned_upto` 短路（v0.5）：缓存有界后，
        # 扫过的帧仍可能被淘汰 —— 那时必须重扫，否则会把
        # 「被淘汰」误报成「该帧无数据」。
        if target in self._cache:
            return
        inspect = find_inspect(self._inspect_path)
        ivf = self._ensure_ivf()
        frames = _run_inspect(inspect, ivf, target + 1)
        for i, raw in enumerate(frames):
            if i not in self._cache:
                self._cache.put(i, self._build(raw, i))
        self._scanned_upto = max(self._scanned_upto, len(frames) - 1)

    def _build(self, raw: dict, frame_no: int) -> BlockInfoSet:
        fj = _FrameJson(raw=raw)
        rows, cols = fj.grid()
        if not rows or not cols:
            return BlockInfoSet.unavailable(
                frame_no,
                AvailabilityState.UNAVAILABLE_UNSUPPORTED,
                "inspect 输出无 blockSize 层",
            )

        mi_size = (raw.get("config") or {}).get("MI_SIZE", 4)
        base_q = raw.get("baseQIndex")
        arrays = {k: raw[k] for k in SCALAR_LAYERS if isinstance(raw.get(k), list)}
        mvs = raw.get(MV_LAYER)
        refs = raw.get("referenceFrame")

        blocks: list[BlockInfo] = []
        # 占用图定块起点：blockSize 数组的每个 MI 单元都填了所属块的值，
        # 需要识别哪个单元是块的左上角。
        #
        # **不能用坐标对齐判断**（如 x % w == 0）—— AV1 的块不保证按
        # 自身尺寸对齐（32x16 的块起点 y 可以是 4 的倍数而非 16 的倍数），
        # 那样判会漏块，表现为面积覆盖不足。
        # 改用扫描顺序 + 占用标记：首个未被占用的单元即块起点。
        occupied = [[False] * cols for _ in range(rows)]
        for r in range(rows):
            for c in range(cols):
                if occupied[r][c]:
                    continue
                bs_value = arrays["blockSize"][r][c]
                w, h = _block_size_px(fj, bs_value, mi_size)
                x, y = c * mi_size, r * mi_size

                # 标记该块覆盖的单元，同时算出**实际**跨度 ——
                # 图像边缘的块会被裁剪（如声明 64x64 实占 64x48），
                # BlockInfo 须记裁剪后的尺寸，否则叠加层会画出图像外的框
                r_end = min(rows, r + max(1, h // mi_size))
                c_end = min(cols, c + max(1, w // mi_size))
                for rr in range(r, r_end):
                    for cc in range(c, c_end):
                        occupied[rr][cc] = True
                w = (c_end - c) * mi_size
                h = (r_end - r) * mi_size
                blocks.append(
                    self._make_block(
                        fj, arrays, mvs, refs, r, c, x, y, w, h, base_q
                    )
                )

        return BlockInfoSet(
            frame_decode_order=frame_no,
            availability=AvailabilityState.AVAILABLE,
            # 注意：inspect 的数组是 [row][col]，故 cols 是宽、rows 是高
            mb_width=cols,
            mb_height=rows,
            block_size=mi_size,
            blocks=tuple(blocks),
            source=SourceKind.LIBAOM_INSPECT,
        )

    def _make_block(
        self, fj, arrays, mvs, refs, r, c, x, y, w, h, base_q
    ) -> BlockInfo:
        def at(layer: str):
            a = arrays.get(layer)
            return a[r][c] if a else None

        skip = at("skip") or 0
        intrabc = at("intrabc") or 0
        mode_v = at("mode")
        delta_q = at("delta_q")

        # QP：AV1 的 base_q_idx + delta_q（0–255 的 q_index 而非 0–51 的 QP）
        qp = None
        gran = QpGranularity.UNAVAILABLE
        if base_q is not None:
            qp = base_q + (delta_q or 0)
            gran = QpGranularity.BLOCK if delta_q is not None else QpGranularity.SLICE

        motion: list[MotionVector] = []
        if mvs and refs:
            motion = self._motion_at(mvs, refs, r, c, x, y, w, h)

        # 动态统计项：AV1 特有的层放进 extra（v0.1 预留的机制）
        extra: dict[str, ExtraStat] = {}
        for layer in (
            "transformSize", "transformType", "motion_mode", "compound_type",
            "cdef_level", "cdef_strength", "seg_id", "palette", "uv_palette",
            "cfl_alpha_idx", "cfl_alpha_sign", "dualFilterType", "uv_mode",
        ):
            value = at(layer)
            if value is None:
                continue
            extra[layer] = ExtraStat(
                name=fj.label(layer, value) or str(value),
                value=value,
                kind="range",
                source=SourceKind.LIBAOM_INSPECT,
            )

        return BlockInfo(
            x=x, y=y, width=w, height=h,
            mb_type=_mb_type_of(fj, mode_v or 0, skip, intrabc),
            mb_type_raw=mode_v,
            qp=qp,
            qp_granularity=gran,
            intra_pred_mode=mode_v if not skip else None,
            is_skip=bool(skip),
            motion_vectors=tuple(motion),
            extra=extra,
            source=SourceKind.LIBAOM_INSPECT,
        )

    def _motion_at(self, mvs, refs, r, c, x, y, w, h) -> list[MotionVector]:
        """取该块的运动矢量。

        motionVectors 每项 4 值：mv[0].row, mv[0].col, mv[1].row, mv[1].col
        referenceFrame 每项 2 值：ref[0], ref[1]（-1 或 INTRA_FRAME 表示未用）

        **AV1 的 MV 精度是 1/8 像素**（H.264/HEVC 是 1/4）——
        mv_x/mv_y 存原始整数，渲染时按 MV_SCALE 换算。
        """
        try:
            quad = mvs[r][c]
            ref_pair = refs[r][c]
        except (IndexError, TypeError):
            return []
        out = []
        for idx in range(2):
            ref = ref_pair[idx] if len(ref_pair) > idx else -1
            if ref is None or ref <= 0:
                continue  # 0=INTRA_FRAME，负值=未用
            row = quad[idx * 2] if len(quad) > idx * 2 else 0
            col = quad[idx * 2 + 1] if len(quad) > idx * 2 + 1 else 0
            if row == 0 and col == 0:
                continue
            out.append(
                MotionVector(
                    part_x=x, part_y=y, part_w=w, part_h=h,
                    list_idx=idx, ref_idx=None, ref_poc=ref,
                    mv_x=col, mv_y=row,   # 注意 AV1 是 (row, col) 顺序
                )
            )
        return out
