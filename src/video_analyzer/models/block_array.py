"""逐块数据的数组式存储（v0.6、SC-601）。

## 为什么

`BlockInfo` 是 pydantic 模型，每实例带 `__dict__`（464 B）与
`__pydantic_fields_set__`（216 B）。1080p 一帧 8160 块，
**20 帧就占 404 MB**，且每帧上万个小对象交替分配释放会把
macOS libmalloc 的空闲块打散 —— v0.5 实测 RSS 涨到 3155 MB
而 Python 实际只持有 214 MB。

改成结构化数组后同样数据只占 **4 MB（1/113）**、RSS 零增长。

## 关键设计：数组是存储，`BlockInfo` 是按需构造的视图

v0.5 的实测给了这个设计的依据：**瞬时对象不产生碎片**，
只有被长期持有的才会（反复造/弃同样的对象，RSS 稳定不涨）。
故 `BlockInfo` 保留不动，只是不再被缓存持有 ——
遍历时按需构造、用完即弃。

于是消费方（`overlay_builder` / `export/` / GUI）**零改动**：
它们拿到的仍是「有 `.x`/`.y`/`.qp` 的东西」。

## 变长字段走旁路

`motion_vectors`（0–2 个）、`extra`（VVC 十几项）、
`geo_partitions`、`affine_mvs` 长度不定，塞不进定长数组。
它们存在旁路 dict 里，**只为真正拥有它们的块保留条目** ——
帧内块没有 MV、非 GPM 块没有多边形，故旁路通常远小于块数。
"""

from __future__ import annotations

import numpy as np

from video_analyzer.models.enums import MbType, QpGranularity, SourceKind

NULL_INT = -32768
"""可空整型字段的空值哨兵。

取 int16 的最小值：真实的 QP（0–63）、mb_addr、cbp、
intra_pred_mode、slice_index 都不可能取到它。
**不能用 0 或 -1** —— QP 可以是 0，MV 的 ref_idx 可以是 -1。
"""

BLOCK_DTYPE = np.dtype(
    [
        ("x", "<i4"),
        ("y", "<i4"),
        ("width", "<i2"),
        ("height", "<i2"),
        ("mb_addr", "<i4"),
        ("mb_type", "<i2"),
        ("mb_type_raw", "<i4"),
        ("qp", "<i2"),
        ("qp_granularity", "i1"),
        ("cbp", "<i4"),
        ("intra_pred_mode", "<i2"),
        ("slice_index", "<i4"),
        ("is_skip", "i1"),
        ("source", "i1"),
    ]
)
"""定长字段的内存布局，每块 30 字节。

枚举（`mb_type` / `qp_granularity` / `source`）存**索引**而非字符串，
由 `_ENUM_TABLES` 双向映射。
`is_skip` 是三态（True/False/None），故用 i1 + `NULL_INT` 语义：
1=True、0=False、-1=None。
"""

_SKIP_NULL = -1

VARLEN_ITEM_BYTES = 900
"""旁路里单个变长项（`MotionVector` / `ExtraStat` / …）的内存估算。

这些仍是 pydantic 对象。实测 `MotionVector` 每个约 850 B
（`__dict__` 464 + `fields_set` 216 + 字段值），取 900 略偏保守。

⚠️ **这是 v0.6 第一步的遗留** —— 变长字段进数组是第二步。
届时本常数与 `extra_bytes()` 一并删除。
"""


def _enum_tables(enum_cls) -> tuple[list, dict]:
    """枚举 ↔ 索引的双向表。按定义顺序编号。

    ⚠️ **索引只在进程内有效**，不得落盘或跨版本传递 ——
    枚举增删成员会让旧索引指向别的值。数组是内存存储，
    序列化一律走 `BlockInfo` 视图（那里是字符串值）。
    """
    members = list(enum_cls)
    return members, {m: i for i, m in enumerate(members)}


NULLABLE_FIELDS = frozenset(
    {"mb_addr", "mb_type_raw", "qp", "cbp", "intra_pred_mode", "slice_index"}
)
"""用 `NULL_INT` 表示 None 的字段。

按列批量读取时必须据此还原 None —— 否则消费方会拿到 -32768
当作真实值（QP 热力图会给「不可得」的块涂色）。
`is_skip` 不在此列：它用自己的 `_SKIP_NULL`（三态布尔）。
"""

_MB_TYPES, _MB_TYPE_IDX = _enum_tables(MbType)
_QP_GRANS, _QP_GRAN_IDX = _enum_tables(QpGranularity)
_SOURCES, _SOURCE_IDX = _enum_tables(SourceKind)

MV_DTYPE = np.dtype(
    [
        ("block", "<i4"),
        ("part_x", "<i4"),
        ("part_y", "<i4"),
        ("part_w", "<i2"),
        ("part_h", "<i2"),
        ("list_idx", "i1"),
        ("ref_idx", "<i2"),
        ("ref_poc", "<i4"),
        ("mv_x", "<i4"),
        ("mv_y", "<i4"),
    ]
)
"""运动矢量的数组布局，每个 28 字节（对比 pydantic 对象约 850 字节）。

**MV 是第一步之后的内存主体**：实测 1080p 一帧 8160 块带
14803 个 MV（1.8/块），主数组只占总量 2%、MV 对象占 98%。
故必须一并进数组，否则拿不到 v0.6 的收益。

`block` 列是所属块的序号 —— 一个块有 0–2 个 MV，
故用「按块号排序 + 起止偏移」而非定长槽位，避免为无 MV 的块留空。
"""


class BlockArray:
    """一帧逐块数据的数组式存储。

    不是 pydantic 模型 —— 它是内部存储，不参与校验与序列化。
    对外一律通过 `BlockInfoSet.blocks` 的视图访问。
    """

    __slots__ = (
        "_data", "_mv", "_mv_count", "_mv_index", "_pending_mv",
        "_partitions", "_extra", "_geo", "_affine",
    )

    def __init__(self, count: int) -> None:
        self._data = np.zeros(count, dtype=BLOCK_DTYPE)
        # MV 也进数组（第二步）—— 它占第一步之后内存的 98%。
        # 先累积进 list，`finish()` 时压成数组并建偏移索引。
        self._mv: np.ndarray | None = None
        self._mv_count = 0
        self._mv_index: np.ndarray | None = None
        self._pending_mv: list = []
        # 旁路：只为真正拥有该字段的块存条目（键是块序号）。
        # 这几项要么罕见（GPM / affine 只有 VVC 的少数块有），
        # 要么结构复杂（extra 是 name→ExtraStat 的字典），
        # 暂留对象形态 —— 实测它们不是内存主体。
        self._partitions: dict[int, tuple] = {}
        self._extra: dict[int, dict] = {}
        self._geo: dict[int, tuple] = {}
        self._affine: dict[int, tuple] = {}

    def __len__(self) -> int:
        return len(self._data)

    @property
    def nbytes(self) -> int:
        """精确字节数 —— 不再需要 v0.5 那个估算常数。

        只算主数组：旁路结构的对象仍是 Python 对象，
        由 `sizeof` 的调用方按需另计。
        """
        mv = 0 if self._mv is None else int(self._mv.nbytes)
        idx = 0 if self._mv_index is None else int(self._mv_index.nbytes)
        return int(self._data.nbytes) + mv + idx

    # 供叠加层批量取用的列视图（避免逐块构造视图对象）
    def column(self, name: str) -> np.ndarray:
        return self._data[name]

    def extra_bytes(self) -> int:
        """旁路变长字段的内存估算。

        它们仍是 Python 对象（`MotionVector` / `ExtraStat` / …），
        故按对象数乘以单个开销估。**只有真正拥有该字段的块才有条目** ——
        帧内块没有 MV、非 GPM 块没有多边形，故通常远小于块数。
        """
        n = (
            sum(len(v) for v in self._partitions.values())
            + sum(len(v) for v in self._extra.values())
            + sum(len(v) for v in self._geo.values())
            + sum(len(v) for v in self._affine.values())
        )
        return n * VARLEN_ITEM_BYTES

    # ------------------------------------------------------------ 写入

    def set_block(self, i: int, block) -> None:
        """把一个 `BlockInfo` 写进第 i 槽。

        构造期用：adapter 仍产出 `BlockInfo`，由本方法转存 ——
        故四个 adapter 的构造代码**不用改**（SC-602 的一半）。
        """
        row = self._data[i]
        row["x"] = block.x
        row["y"] = block.y
        row["width"] = block.width
        row["height"] = block.height
        row["mb_addr"] = _int_or_null(block.mb_addr)
        row["mb_type"] = _MB_TYPE_IDX[block.mb_type]
        row["mb_type_raw"] = _int_or_null(block.mb_type_raw)
        row["qp"] = _int_or_null(block.qp)
        row["qp_granularity"] = _QP_GRAN_IDX[block.qp_granularity]
        row["cbp"] = _int_or_null(block.cbp)
        row["intra_pred_mode"] = _int_or_null(block.intra_pred_mode)
        row["slice_index"] = _int_or_null(block.slice_index)
        row["is_skip"] = (
            _SKIP_NULL if block.is_skip is None else int(block.is_skip)
        )
        row["source"] = _SOURCE_IDX[block.source]

        # MV 累积待压缩 —— 不在此建对象引用，否则等于没搬进数组
        for mv in block.motion_vectors:
            self._pending_mv.append(
                (
                    i, mv.part_x, mv.part_y, mv.part_w, mv.part_h,
                    mv.list_idx,
                    _int_or_null(mv.ref_idx), _int_or_null(mv.ref_poc),
                    mv.mv_x, mv.mv_y,
                )
            )
        # 其余变长字段只在非空时进旁路 —— 非 GPM 块无多边形，
        # 故条目数通常远小于块数
        if block.partitions:
            self._partitions[i] = block.partitions
        if block.extra:
            self._extra[i] = block.extra
        if block.geo_partitions:
            self._geo[i] = block.geo_partitions
        if block.affine_mvs:
            self._affine[i] = block.affine_mvs

    def finish(self) -> "BlockArray":
        """把累积的 MV 压成数组并建每块的起止偏移索引。

        必须在全部 `set_block` 之后调用一次。分两阶段是因为
        MV 总数事先未知（每块 0–2 个），预分配会浪费或不够。

        `_mv_index` 长度是块数 + 1，`_mv_index[i]:_mv_index[i+1]`
        即第 i 块的 MV 区间 —— 与 CSR 稀疏矩阵同一套索引法。
        """
        n = len(self._data)
        if not self._pending_mv:
            self._mv = np.zeros(0, dtype=MV_DTYPE)
            self._mv_index = np.zeros(n + 1, dtype=np.int64)
            return self

        # set_block 按块序递增调用，故 _pending_mv 天然按 block 有序
        self._mv = np.array(self._pending_mv, dtype=MV_DTYPE)
        self._mv_count = len(self._mv)
        counts = np.bincount(self._mv["block"], minlength=n)
        self._mv_index = np.zeros(n + 1, dtype=np.int64)
        np.cumsum(counts, out=self._mv_index[1:])
        self._pending_mv = []
        return self

    # ------------------------------------------------------------ 读取

    def motion_vectors(self, i: int) -> tuple:
        """构造第 i 块的 `MotionVector` 视图元组（按需，用完即弃）。"""
        if self._mv is None or self._mv_index is None:
            return ()
        start, stop = int(self._mv_index[i]), int(self._mv_index[i + 1])
        if start == stop:
            return ()

        from video_analyzer.models.blocks import MotionVector

        return tuple(
            MotionVector(
                part_x=int(r["part_x"]),
                part_y=int(r["part_y"]),
                part_w=int(r["part_w"]),
                part_h=int(r["part_h"]),
                list_idx=int(r["list_idx"]),
                ref_idx=_null_or_int(r["ref_idx"]),
                ref_poc=_null_or_int(r["ref_poc"]),
                mv_x=int(r["mv_x"]),
                mv_y=int(r["mv_y"]),
            )
            for r in self._mv[start:stop]
        )

    def mv_column(self, name: str) -> np.ndarray:
        """MV 的列视图 —— 供 MV 叠加层批量取用。"""
        if self._mv is None:
            return np.zeros(0)
        return self._mv[name]

    def view(self, i: int):
        """构造第 i 块的 `BlockInfo` 视图（按需，用完即弃）。

        **不缓存返回值** —— 缓存就退回到了 v0.6 之前的内存形态。
        """
        from video_analyzer.models.blocks import BlockInfo

        row = self._data[i]
        skip = int(row["is_skip"])
        return BlockInfo(
            x=int(row["x"]),
            y=int(row["y"]),
            width=int(row["width"]),
            height=int(row["height"]),
            mb_addr=_null_or_int(row["mb_addr"]),
            mb_type=_MB_TYPES[int(row["mb_type"])],
            mb_type_raw=_null_or_int(row["mb_type_raw"]),
            qp=_null_or_int(row["qp"]),
            qp_granularity=_QP_GRANS[int(row["qp_granularity"])],
            cbp=_null_or_int(row["cbp"]),
            intra_pred_mode=_null_or_int(row["intra_pred_mode"]),
            slice_index=_null_or_int(row["slice_index"]),
            is_skip=None if skip == _SKIP_NULL else bool(skip),
            partitions=self._partitions.get(i, ()),
            motion_vectors=self.motion_vectors(i),
            extra=self._extra.get(i, {}),
            source=_SOURCES[int(row["source"])],
            geo_partitions=self._geo.get(i, ()),
            affine_mvs=self._affine.get(i, ()),
        )

    def index_at(self, px: int, py: int) -> int | None:
        """按像素坐标找块序号。**向量化** —— 不构造任何视图。

        这是 `block_at()` 的热路径：GUI 每次鼠标移动都会调。
        逐块构造视图再比较会让 8160 块的帧产生 8160 个临时对象。
        """
        d = self._data
        hit = (
            (d["x"] <= px)
            & (px < d["x"] + d["width"])
            & (d["y"] <= py)
            & (py < d["y"] + d["height"])
        )
        found = np.flatnonzero(hit)
        return int(found[0]) if len(found) else None


def _int_or_null(value) -> int:
    return NULL_INT if value is None else int(value)


def _null_or_int(raw) -> int | None:
    v = int(raw)
    return None if v == NULL_INT else v
