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
from video_analyzer.models.enums import ToolCategory, ToolState
from video_analyzer.models.tools import CodingToolReport, CodingToolSet

STATE_COLORS = {
    ToolState.ENABLED: QColor(90, 190, 110),
    ToolState.DISABLED: QColor(150, 150, 150),
    ToolState.VARIES: QColor(230, 180, 60),
    ToolState.NOT_APPLICABLE: QColor(140, 160, 190),
    ToolState.UNKNOWN: QColor(200, 100, 100),
}


GROUP_THRESHOLD = 12
"""超过这个项数就按类别分组折叠。

原本设 20，想让少量工具时保持平铺 —— 但实测四个标准的工具数都远超：
H.264 25 项、AV1 24 项、HEVC 41 项、VVC 54 项，阈值等于恒真，
是个假的可配置性。

改为 12 并保留该常量：分组后每类 2–22 项（VVC 的「预测」最多），
分布合理；而 12 这个值仍能让「只解出少数几项」的降级场景
（如坏流只解出 profile 与分辨率）保持平铺，那时分组只是多一层点击。
"""


class ToolsPanel(QWidget):
    """工具清单。

    项数多时（VVC 54 项）按类别分组折叠 + 搜索过滤（SC-405）。
    分类数据来自 `models/tools.py` 的 `category` 字段 ——
    GUI 只做展示，不自己判断哪个工具属于哪类（章程 V）。
    """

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
        self._grouped = False
        """当前是否按类别分组 —— 决定过滤时遍历顶层还是子项。"""

    def set_tools(self, tool_set: CodingToolSet | None) -> None:
        self._tool_set = tool_set
        self.tree.clear()
        self._grouped = False
        if tool_set is None or not tool_set.tools:
            placeholder = QTreeWidgetItem(["", "（无可用工具信息）", "", "", ""])
            self.tree.addTopLevelItem(placeholder)
            return

        if len(tool_set.tools) > GROUP_THRESHOLD:
            self._grouped = True
            self._populate_grouped(tool_set)
        else:
            for tool in tool_set.tools:
                self.tree.addTopLevelItem(self._make_item(tool))
        self._apply_filter(self.search.text())

    def _populate_grouped(self, tool_set: CodingToolSet) -> None:
        """按类别分组。类别顺序取自 ToolCategory 的声明顺序 ——
        那是「从宏观到细节」的排列，比字母序或出现顺序更合读码流的直觉。
        """
        by_cat: dict[str, list[CodingToolReport]] = {}
        for tool in tool_set.tools:
            by_cat.setdefault(tool.category.value, []).append(tool)

        for cat in ToolCategory:
            tools = by_cat.get(cat.value)
            if not tools:
                continue
            enabled = sum(1 for t in tools if t.state is ToolState.ENABLED)
            label = labels.TOOL_CATEGORY_LABELS.get(cat.value, cat.value)
            group = QTreeWidgetItem(
                [label, f"{len(tools)} 项，{enabled} 项启用", "", "", ""]
            )
            group.setForeground(1, QColor(150, 165, 185))
            for tool in tools:
                group.addChild(self._make_item(tool, in_group=True))
            self.tree.addTopLevelItem(group)
            group.setExpanded(True)

    def _make_item(
        self, tool: CodingToolReport, *, in_group: bool = False
    ) -> QTreeWidgetItem:
        # 分组时第一列留空 —— 类别已在父节点上，重复显示是噪声
        category = (
            ""
            if in_group
            else labels.TOOL_CATEGORY_LABELS.get(
                tool.category.value, tool.category.value
            )
        )
        item = QTreeWidgetItem(
            [
                category,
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
        """过滤工具项。分组模式下同时处理组节点的显隐。

        组内全部被过滤掉时组也隐藏 —— 否则会留下一堆空的类别标题。
        搜索时自动展开所有组，否则匹配项藏在折叠的组里等于没搜到。
        """
        needle = text.strip().lower()

        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            tool = top.data(0, Qt.ItemDataRole.UserRole)

            if tool is not None or not self._grouped:
                # 未分组（或占位项）：顶层就是工具项
                top.setHidden(bool(needle) and not self._matches(tool, needle))
                continue

            # 分组模式：顶层是类别节点，逐个过滤其子项
            visible = 0
            for j in range(top.childCount()):
                child = top.child(j)
                child_tool = child.data(0, Qt.ItemDataRole.UserRole)
                if child_tool is None:
                    continue  # varies 的取值子项，跟随父项显隐
                hit = not needle or self._matches(child_tool, needle)
                child.setHidden(not hit)
                visible += int(hit)
            top.setHidden(visible == 0)
            if needle:
                top.setExpanded(True)

    @staticmethod
    def _matches(tool: CodingToolReport | None, needle: str) -> bool:
        """工具是否匹配搜索词。

        搜索范围含中文名、标准元素名、tool_id 与取值 ——
        读码流的人可能记得任一种（如搜 "sps_alf" 或 "环路滤波"）。
        """
        if tool is None:
            return False
        haystack = " ".join(
            [tool.name_zh, tool.name_std, tool.tool_id, tool.value_display]
        ).lower()
        return needle in haystack

    def clear(self) -> None:
        self.tree.clear()
        self._tool_set = None
        self._grouped = False
