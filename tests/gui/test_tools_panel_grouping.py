"""工具面板的分类折叠与搜索（v0.4 P5、SC-405）。

**SC-405 要的是「40+ 项下仍可用」**，不是形式上有分组。
故这组测试量的是：分组后能否快速定位一项、搜索能否按多种线索命中、
空组是否消失、折叠的组里的匹配项会不会被藏住。
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("PySide6")
pytestmark = [pytest.mark.needs_gui, pytest.mark.needs_ffmpeg]

from PySide6.QtCore import Qt  # noqa: E402

from video_analyzer.gui.views.tools_panel import (  # noqa: E402
    GROUP_THRESHOLD,
    ToolsPanel,
)
from video_analyzer.models.enums import ToolCategory  # noqa: E402


def _vvc_tools(fixture_path):
    from video_analyzer.syntax.vvc.parser import parse_stream
    from video_analyzer.syntax.vvc.tools import analyze_tools

    return analyze_tools(parse_stream(fixture_path("vvc_basic.266").read_bytes()))


def _panel(qtbot, tool_set) -> ToolsPanel:
    panel = ToolsPanel()
    qtbot.addWidget(panel)
    panel.set_tools(tool_set)
    return panel


def _visible_tools(panel: ToolsPanel) -> list[str]:
    """当前可见的工具项名称（跨分组/平铺两种形态）。"""
    out: list[str] = []
    for i in range(panel.tree.topLevelItemCount()):
        top = panel.tree.topLevelItem(i)
        if top.isHidden():
            continue
        if top.data(0, Qt.ItemDataRole.UserRole) is not None:
            out.append(top.text(1))
            continue
        for j in range(top.childCount()):
            child = top.child(j)
            if child.isHidden():
                continue
            if child.data(0, Qt.ItemDataRole.UserRole) is not None:
                out.append(child.text(1))
    return out


# ============================================ 分组


def test_vvc_tools_are_grouped(qtbot, fixture_path):
    """VVC 的 54 项须分组 —— 平铺时要滚动才能找到一项。"""
    tool_set = _vvc_tools(fixture_path)
    assert len(tool_set.tools) > GROUP_THRESHOLD

    panel = _panel(qtbot, tool_set)
    assert panel._grouped
    # 顶层全是类别节点，不含工具
    for i in range(panel.tree.topLevelItemCount()):
        top = panel.tree.topLevelItem(i)
        assert top.data(0, Qt.ItemDataRole.UserRole) is None
        assert top.childCount() > 0, f"类别 {top.text(0)} 是空组"


def test_group_count_matches_categories(qtbot, fixture_path):
    tool_set = _vvc_tools(fixture_path)
    used = {t.category.value for t in tool_set.tools}
    panel = _panel(qtbot, tool_set)
    assert panel.tree.topLevelItemCount() == len(used)


def test_groups_follow_enum_order(qtbot, fixture_path):
    """类别顺序须跟 ToolCategory 的声明顺序（从宏观到细节）。

    按出现顺序或字母序排会让「档次」跑到中间，不合读码流的直觉。
    """
    from video_analyzer.gui.i18n import labels

    tool_set = _vvc_tools(fixture_path)
    panel = _panel(qtbot, tool_set)
    used = {t.category.value for t in tool_set.tools}

    expected = [
        labels.TOOL_CATEGORY_LABELS.get(c.value, c.value)
        for c in ToolCategory
        if c.value in used
    ]
    actual = [
        panel.tree.topLevelItem(i).text(0)
        for i in range(panel.tree.topLevelItemCount())
    ]
    assert actual == expected


def test_group_header_shows_counts(qtbot, fixture_path):
    """组标题须给出项数与启用数 —— 折叠状态下也能看出重点。"""
    panel = _panel(qtbot, _vvc_tools(fixture_path))
    for i in range(panel.tree.topLevelItemCount()):
        text = panel.tree.topLevelItem(i).text(1)
        assert "项" in text and "启用" in text, f"组标题信息不足：{text}"


def test_all_tools_present_after_grouping(qtbot, fixture_path):
    """分组不得丢项 —— 54 项进去，54 项出来。"""
    tool_set = _vvc_tools(fixture_path)
    panel = _panel(qtbot, tool_set)
    assert len(_visible_tools(panel)) == len(tool_set.tools)


def test_category_column_blank_in_groups(qtbot, fixture_path):
    """分组时子项第一列留空 —— 类别已在父节点，重复是噪声。"""
    panel = _panel(qtbot, _vvc_tools(fixture_path))
    top = panel.tree.topLevelItem(0)
    assert top.child(0).text(0) == ""


def test_few_tools_stay_flat(qtbot):
    """项数少时不分组 —— 那时分组只是多一层点击。

    对应坏流只解出少数几项的降级场景。
    """
    from video_analyzer.models.tools import CodingToolSet

    tool_set = _vvc_tools_subset(GROUP_THRESHOLD - 2)
    panel = _panel(qtbot, tool_set)
    assert not panel._grouped
    assert panel.tree.topLevelItemCount() == len(tool_set.tools)


# ============================================ 搜索


@pytest.mark.parametrize(
    ("needle", "expect_contains"),
    [
        ("alf", "自适应环路滤波 (ALF)"),      # 英文缩写
        ("几何", "几何划分模式 (GPM)"),        # 中文名
        ("sps_gpm", "几何划分模式 (GPM)"),     # 标准元素名
        ("ctu_size", "CTU 尺寸"),             # tool_id
    ],
)
def test_search_by_multiple_clues(needle, expect_contains, qtbot, fixture_path):
    """搜索须支持中文名 / 英文缩写 / 标准元素名 / tool_id。

    读码流的人可能记得任一种 —— 只支持中文名会让「我记得那个
    sps_ 什么标志」无法定位。
    """
    panel = _panel(qtbot, _vvc_tools(fixture_path))
    panel.search.setText(needle)
    visible = _visible_tools(panel)
    assert expect_contains in visible, f"搜 {needle!r} 未命中，得到 {visible[:5]}"


def test_search_hides_empty_groups(qtbot, fixture_path):
    """组内全被过滤时组也隐藏 —— 否则留下一堆空类别标题。"""
    panel = _panel(qtbot, _vvc_tools(fixture_path))
    panel.search.setText("alf")

    for i in range(panel.tree.topLevelItemCount()):
        top = panel.tree.topLevelItem(i)
        if top.isHidden():
            continue
        visible_children = sum(
            1 for j in range(top.childCount()) if not top.child(j).isHidden()
        )
        assert visible_children > 0, f"类别 {top.text(0)} 可见但无可见子项"


def test_search_expands_groups(qtbot, fixture_path):
    """搜索时须展开组 —— 匹配项藏在折叠的组里等于没搜到。"""
    panel = _panel(qtbot, _vvc_tools(fixture_path))
    for i in range(panel.tree.topLevelItemCount()):
        panel.tree.topLevelItem(i).setExpanded(False)

    panel.search.setText("alf")
    for i in range(panel.tree.topLevelItemCount()):
        top = panel.tree.topLevelItem(i)
        if not top.isHidden():
            assert top.isExpanded(), f"类别 {top.text(0)} 未展开"


def test_clearing_search_restores_all(qtbot, fixture_path):
    tool_set = _vvc_tools(fixture_path)
    panel = _panel(qtbot, tool_set)
    panel.search.setText("alf")
    assert len(_visible_tools(panel)) < len(tool_set.tools)

    panel.search.setText("")
    assert len(_visible_tools(panel)) == len(tool_set.tools)


def test_search_no_match_shows_nothing(qtbot, fixture_path):
    panel = _panel(qtbot, _vvc_tools(fixture_path))
    panel.search.setText("绝不存在的工具名")
    assert _visible_tools(panel) == []


def test_clear_resets_grouping(qtbot, fixture_path):
    panel = _panel(qtbot, _vvc_tools(fixture_path))
    assert panel._grouped
    panel.clear()
    assert not panel._grouped
    assert panel.tree.topLevelItemCount() == 0


def test_empty_tool_set_shows_placeholder(qtbot):
    from video_analyzer.models.tools import CodingToolSet

    panel = _panel(qtbot, CodingToolSet(tools=()))
    assert panel.tree.topLevelItemCount() == 1
    assert "无可用工具" in panel.tree.topLevelItem(0).text(1)


# ============================================ 辅助


def _vvc_tools_subset(count: int):
    """构造少量工具的 CodingToolSet（测阈值行为）。"""
    from video_analyzer.models.enums import SourceKind, ToolState
    from video_analyzer.models.tools import (
        CodingToolReport,
        CodingToolSet,
        ToolEvidence,
    )

    tools = tuple(
        CodingToolReport(
            tool_id=f"t{i}",
            name_zh=f"工具{i}",
            name_std=f"element_{i}",
            category=ToolCategory.PREDICTION,
            state=ToolState.ENABLED,
            value_display="是",
            evidence=(
                ToolEvidence(
                    element_name=f"element_{i}",
                    element_value=1,
                    structure="sps",
                ),
            ),
            source=SourceKind.INTERNAL,
        )
        for i in range(count)
    )
    return CodingToolSet(tools=tools)
