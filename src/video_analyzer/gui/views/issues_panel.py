"""问题列表（T082、FR-011）。

点击可跳转到对应帧/NAL —— issue 带定位信息正是为此。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableWidget, QTableWidgetItem, QWidget

from video_analyzer.gui.i18n import labels
from video_analyzer.models.issues import AnalysisIssue


class IssuesPanel(QTableWidget):
    """问题表。信号 ``issue_activated(issue)``。"""

    issue_activated = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(0, 4, parent)
        self.setHorizontalHeaderLabels(labels.ISSUES_TABLE_HEADERS)
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setVisible(False)
        self.setColumnWidth(0, 50)
        self.setColumnWidth(1, 170)
        self.setColumnWidth(2, 170)
        self.horizontalHeader().setStretchLastSection(True)
        self.itemDoubleClicked.connect(self._on_activated)

    def set_issues(self, issues: list[AnalysisIssue]) -> None:
        self.setRowCount(len(issues))
        for row, issue in enumerate(issues):
            sev = QTableWidgetItem(labels.SEVERITY_LABELS[issue.severity])
            r, g, b = labels.SEVERITY_COLORS[issue.severity]
            sev.setForeground(QColor(r, g, b))
            sev.setData(Qt.ItemDataRole.UserRole, issue)
            self.setItem(row, 0, sev)
            self.setItem(row, 1, QTableWidgetItem(issue.location_zh()))
            self.setItem(row, 2, QTableWidgetItem(issue.code))
            self.setItem(row, 3, QTableWidgetItem(issue.message_zh))

    def clear_issues(self) -> None:
        self.setRowCount(0)

    def _on_activated(self, item: QTableWidgetItem) -> None:
        first = self.item(item.row(), 0)
        if first is None:
            return
        issue = first.data(Qt.ItemDataRole.UserRole)
        if issue is not None:
            self.issue_activated.emit(issue)
