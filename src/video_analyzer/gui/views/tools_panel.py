"""编码工具面板（T081、FR-014–016）。

varies 项可展开查看各取值分布 —— 用树而非表，
因为「变化」的工具项本质上是层级数据。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QLineEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from video_analyzer.gui.i18n import labels
from video_analyzer.models.enums import ToolState
from video_analyzer.models.tools import CodingToolReport, CodingToolSet

STATE_COLORS = {
    ToolState.ENABLED: QColor(90, 190, 110),
    ToolState.DISABLED: QColor(150, 150, 150),
    ToolState.VARIES: QColor(230, 180, 60),
    ToolState.NOT_APPLICABLE: QColor(140, 160, 190),
    ToolState.UNKNOWN: QColor(200, 100, 100),
}


class ToolsPanel(QWidget):
    """工具清单。带搜索框 —— VVC 有 40+ 项时必需（v0.4 复用）。"""

    evidence_clicked = Signal(object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.search = QLineEdit(self)
        self.search.setPlaceholderText("搜索工具名或语法元素…")
        self.search.textChanged.connect(self._apply_filter)

        self.tree = QTreeWidget(self)
        self.tree.setHeaderLabels(labels.TOOLS_TABLE_HEADERS)
        self.tree.setAlternatingRowColors(True)
        self.tree.setColumnWidth(0, 70)
        self.tree.setColumnWidth(1, 190)
        self.tree.setColumnWidth(2, 60)
        self.tree.setColumnWidth(3, 130)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.addWidget(self.search)
        layout.addWidget(self.tree)

        self._tool_set: CodingToolSet | None = None

    def set_tools(self, tool_set: CodingToolSet | None) -> None:
        self._tool_set = tool_set
        self.tree.clear()
        if tool_set is None or not tool_set.tools:
            placeholder = QTreeWidgetItem(["", "（无可用工具信息）", "", "", ""])
            self.tree.addTopLevelItem(placeholder)
            return
        for tool in tool_set.tools:
            self.tree.addTopLevelItem(self._make_item(tool))
        self._apply_filter(self.search.text())

    def _make_item(self, tool: CodingToolReport) -> QTreeWidgetItem:
        item = QTreeWidgetItem(
            [
                labels.TOOL_CATEGORY_LABELS.get(
                    tool.category.value, tool.category.value
                ),
                tool.name_zh,
                tool.state_zh,
                tool.value_display,
                tool.evidence_zh(),
            ]
        )
        item.setForeground(2, STATE_COLORS.get(tool.state, QColor(200, 200, 200)))
        item.setToolTip(1, tool.name_std)
        if tool.notes_zh:
            item.setToolTip(3, tool.notes_zh)
        item.setData(0, Qt.ItemDataRole.UserRole, tool)

        # varies 项展开各取值（FR-016）
        for var in tool.variations:
            count = f"（{var.frame_count} 帧）" if var.frame_count else ""
            child = QTreeWidgetItem(
                ["", f"└ {var.value_display}{count}", "", var.scope,
                 ", ".join(e.describe_zh() for e in var.evidence[:3])]
            )
            child.setForeground(1, QColor(200, 180, 120))
            item.addChild(child)
        return item

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            tool = item.data(0, Qt.ItemDataRole.UserRole)
            if not needle or tool is None:
                item.setHidden(False)
                continue
            haystack = " ".join(
                [tool.name_zh, tool.name_std, tool.tool_id, tool.value_display]
            ).lower()
            item.setHidden(needle not in haystack)

    def clear(self) -> None:
        self.tree.clear()
        self._tool_set = None
