"""宏块详情（T093、FR-030）。

点击宏块显示其完整属性。**不可得字段显示「不可用」而非 0**，
且 QP 若只有 slice 级则明确标注粒度（章程 I）。
"""

from __future__ import annotations

from PySide6.QtWidgets import QTableWidget, QTableWidgetItem, QWidget

from video_analyzer.gui.i18n import labels
from video_analyzer.models.blocks import BlockInfo
from video_analyzer.models.enums import QpGranularity

UNAVAILABLE = "不可用"

QP_GRANULARITY_LABELS = {
    QpGranularity.BLOCK: "块级",
    QpGranularity.SLICE: "切片级（非块级）",
    QpGranularity.UNAVAILABLE: UNAVAILABLE,
}


class BlockDetailPanel(QTableWidget):
    """宏块属性表。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(0, 2, parent)
        self.setHorizontalHeaderLabels(labels.BLOCK_DETAIL_HEADERS)
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.verticalHeader().setVisible(False)
        self.setColumnWidth(0, 150)
        self.horizontalHeader().setStretchLastSection(True)
        self.setAlternatingRowColors(True)

    def show_block(self, block: BlockInfo | None, *, reason_zh: str = "") -> None:
        if block is None:
            self.setRowCount(1)
            self.setItem(0, 0, QTableWidgetItem("状态"))
            self.setItem(
                0, 1, QTableWidgetItem(reason_zh or "未选中宏块")
            )
            return

        rows: list[tuple[str, str]] = [
            ("位置", f"({block.x}, {block.y})"),
            ("尺寸", f"{block.width}x{block.height}"),
            ("宏块地址", _or_unavailable(block.mb_addr)),
            ("类型", labels.mb_type_label(block.mb_type)),
            ("原始 mb_type", _or_unavailable(block.mb_type_raw)),
            ("QP", _or_unavailable(block.qp)),
            ("QP 粒度", QP_GRANULARITY_LABELS[block.qp_granularity]),
            ("CBP", _or_unavailable(block.cbp)),
            ("帧内预测方向", _or_unavailable(block.intra_pred_mode)),
            ("切片索引", _or_unavailable(block.slice_index)),
            ("Skip", _bool_or_unavailable(block.is_skip)),
            ("分区数", str(len(block.partitions)) if block.partitions else "0"),
            ("运动矢量数", str(len(block.motion_vectors))),
            ("数据来源", block.source.value),
        ]

        for i, mv in enumerate(block.motion_vectors[:8]):
            direction = "前向 L0" if mv.list_idx == 0 else "后向 L1"
            ref = "" if mv.ref_idx is None else f" ref={mv.ref_idx}"
            rows.append(
                (
                    f"MV[{i}] {direction}",
                    f"({mv.pixel_dx:+.2f}, {mv.pixel_dy:+.2f}) px  "
                    f"[原始 {mv.mv_x},{mv.mv_y} 1/4px]  "
                    f"分区 {mv.part_w}x{mv.part_h}{ref}",
                )
            )
        if len(block.motion_vectors) > 8:
            rows.append(("…", f"另有 {len(block.motion_vectors) - 8} 个矢量"))

        for name, stat in sorted(block.extra.items()):
            rows.append((f"[扩展] {name}", _extra_value(stat)))

        self.setRowCount(len(rows))
        for r, (k, v) in enumerate(rows):
            self.setItem(r, 0, QTableWidgetItem(k))
            self.setItem(r, 1, QTableWidgetItem(v))

    def clear_block(self) -> None:
        self.setRowCount(0)


def _or_unavailable(value) -> str:
    return UNAVAILABLE if value is None else str(value)


def _bool_or_unavailable(value: bool | None) -> str:
    if value is None:
        return UNAVAILABLE
    return "是" if value else "否"


def _extra_value(stat) -> str:
    if stat.value is None:
        return UNAVAILABLE
    if isinstance(stat.value, tuple):
        return f"({stat.value[0]}, {stat.value[1]})"
    return str(stat.value)
