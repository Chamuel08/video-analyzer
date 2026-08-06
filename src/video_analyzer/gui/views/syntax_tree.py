"""语法树视图（T080、FR-010/013、章程 VI.1）。

用 QAbstractItemModel 而非 QTreeWidget：语法树在长流上可能有数十万节点，
必须**惰性构造** —— QTreeWidget 会一次性建全部 item 对象。

树结构：AU → NAL → 语法结构 → 元素。
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QAbstractItemModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTreeView, QVBoxLayout, QWidget

from video_analyzer.gui.i18n import labels
from video_analyzer.models.enums import ParseState
from video_analyzer.models.syntax import NalUnit, SyntaxNode

COL_NAME, COL_VALUE, COL_OFFSET, COL_LENGTH, COL_DESC = range(5)


@dataclass
class _Row:
    """树中一行。惰性建 —— 只在父节点展开时创建子行。"""

    label: str
    value: str = ""
    bit_offset: int | None = None
    bit_length: int | None = None
    descriptor: str = ""
    nal_index: int | None = None
    node: SyntaxNode | None = None
    nal: NalUnit | None = None
    parent: "_Row | None" = None
    row_in_parent: int = 0
    _children: "list[_Row] | None" = None
    child_source: object = None

    def children(self) -> "list[_Row]":
        if self._children is None:
            self._children = self._build_children()
        return self._children

    def _build_children(self) -> "list[_Row]":
        out: list[_Row] = []
        if self.node is not None:
            for i, child in enumerate(self.node.children):
                out.append(_row_from_node(child, self, i))
        elif isinstance(self.child_source, list):
            for i, item in enumerate(self.child_source):
                if isinstance(item, NalUnit):
                    out.append(_row_from_nal(item, self, i))
        return out

    @property
    def has_children(self) -> bool:
        if self._children is not None:
            return bool(self._children)
        if self.node is not None:
            return bool(self.node.children)
        if isinstance(self.child_source, list):
            return bool(self.child_source)
        return False


def _format_value(node: SyntaxNode) -> str:
    if node.value is None:
        return ""
    if isinstance(node.value, bytes):
        head = node.value[:12].hex(" ")
        return f"{head}…" if len(node.value) > 12 else head
    if isinstance(node.value, list):
        return f"[{len(node.value)} 项]"
    return str(node.value)


def _row_from_node(node: SyntaxNode, parent: _Row, index: int) -> _Row:
    return _Row(
        label=node.name,
        value=_format_value(node),
        bit_offset=node.bit_offset,
        bit_length=node.bit_length,
        descriptor=node.descriptor or "",
        node=node,
        nal_index=parent.nal_index,
        parent=parent,
        row_in_parent=index,
    )


def _row_from_nal(nal: NalUnit, parent: _Row, index: int) -> _Row:
    state = ""
    if nal.parse_state is ParseState.FAILED:
        state = " [解析失败]"
    elif nal.parse_state is ParseState.PARTIAL:
        state = " [部分解析]"
    elif nal.parse_state is ParseState.SKIPPED_UNKNOWN:
        state = " [未解析]"
    row = _Row(
        label=f"NAL #{nal.index} {nal.label_zh}{state}",
        value=f"type={nal.nal_type}",
        bit_offset=nal.payload_offset * 8,
        bit_length=nal.length_bytes * 8,
        nal_index=nal.index,
        node=nal.syntax_root,
        nal=nal,
        parent=parent,
        row_in_parent=index,
    )
    return row


class SyntaxTreeModel(QAbstractItemModel):
    """按访问单元组织的语法树模型（FR-010）。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._roots: list[_Row] = []

    def set_nals(self, nals: list[NalUnit]) -> None:
        self.beginResetModel()
        by_au: dict[int, list[NalUnit]] = {}
        for nal in nals:
            by_au.setdefault(nal.au_index, []).append(nal)
        self._roots = []
        for i, au in enumerate(sorted(by_au)):
            group = by_au[au]
            issues = sum(len(n.issues) for n in group)
            suffix = f"  ⚠ {issues}" if issues else ""
            row = _Row(
                label=f"AU {au}" if au >= 0 else "未归属 NAL",
                value=f"{len(group)} NAL{suffix}",
                child_source=group,
                row_in_parent=i,
            )
            self._roots.append(row)
        self.endResetModel()

    def clear(self) -> None:
        self.beginResetModel()
        self._roots = []
        self.endResetModel()

    # -------------------------------------------------- QAbstractItemModel

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if not parent.isValid():
            return len(self._roots)
        row: _Row = parent.internalPointer()
        return len(row.children())

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 5

    def index(self, row: int, column: int, parent: QModelIndex = QModelIndex()):
        if not self.hasIndex(row, column, parent):
            return QModelIndex()
        if not parent.isValid():
            return self.createIndex(row, column, self._roots[row])
        parent_row: _Row = parent.internalPointer()
        children = parent_row.children()
        if row < len(children):
            return self.createIndex(row, column, children[row])
        return QModelIndex()

    def parent(self, index: QModelIndex) -> QModelIndex:
        if not index.isValid():
            return QModelIndex()
        row: _Row = index.internalPointer()
        if row.parent is None:
            return QModelIndex()
        return self.createIndex(row.parent.row_in_parent, 0, row.parent)

    def hasChildren(self, parent: QModelIndex = QModelIndex()) -> bool:
        if not parent.isValid():
            return bool(self._roots)
        row: _Row = parent.internalPointer()
        return row.has_children

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row: _Row = index.internalPointer()

        if role == Qt.ItemDataRole.DisplayRole:
            col = index.column()
            if col == COL_NAME:
                return row.label
            if col == COL_VALUE:
                return row.value
            if col == COL_OFFSET:
                return "" if row.bit_offset is None else str(row.bit_offset)
            if col == COL_LENGTH:
                return "" if row.bit_length is None else str(row.bit_length)
            if col == COL_DESC:
                return row.descriptor
            return None

        if role == Qt.ItemDataRole.ForegroundRole:
            if row.nal is not None and row.nal.issues:
                return QColor(220, 120, 90)
            if row.descriptor == "derived":
                # 推导值与码流直读值视觉上要能区分（章程 I.2）
                return QColor(150, 150, 190)
            return None

        if role == Qt.ItemDataRole.ToolTipRole:
            return self._tooltip(row)

        if role == Qt.ItemDataRole.UserRole:
            return row
        return None

    def _tooltip(self, row: _Row) -> str:
        parts = [row.label]
        if row.bit_offset is not None:
            byte = row.bit_offset // 8
            parts.append(f"比特偏移 {row.bit_offset}（字节 {byte}）")
        if row.bit_length:
            parts.append(f"长度 {row.bit_length} 比特")
        if row.descriptor == "derived":
            parts.append("推导值（不占码流比特）")
        if row.nal is not None and row.nal.issues:
            parts.extend(f"⚠ {i.message_zh}" for i in row.nal.issues[:3])
        return "\n".join(parts)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ):
        if (
            orientation is Qt.Orientation.Horizontal
            and role == Qt.ItemDataRole.DisplayRole
        ):
            return labels.SYNTAX_TREE_HEADERS[section]
        return None


class SyntaxTreePanel(QWidget):
    """语法树面板 —— 树 + 选中节点的十六进制上下文（FR-013）。"""

    node_selected = Signal(object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.model = SyntaxTreeModel(self)
        self.tree = QTreeView(self)
        self.tree.setModel(self.model)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)  # 大树的渲染优化
        self.tree.setColumnWidth(COL_NAME, 280)
        self.tree.setColumnWidth(COL_VALUE, 90)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.tree)

        self.tree.selectionModel().selectionChanged.connect(self._on_selection)

    def set_nals(self, nals: list[NalUnit]) -> None:
        self.model.set_nals(nals)

    def clear(self) -> None:
        self.model.clear()

    def _on_selection(self, *_args) -> None:
        indexes = self.tree.selectionModel().selectedIndexes()
        if not indexes:
            return
        row = indexes[0].internalPointer()
        self.node_selected.emit(row)
