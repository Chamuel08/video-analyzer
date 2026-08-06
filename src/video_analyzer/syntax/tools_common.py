"""工具识别的跨标准共用部分。

从 v0.1 的 `syntax/h264/tools.py` 抽出 —— HEVC 与后续标准的工具识别
逻辑（观测 → 判定 enabled/disabled/varies → 构造 evidence）完全一致，
只有「从哪个参数集读哪个字段」不同。

抽出的收益：FR-016 的 varies 判定逻辑只有一处实现，
四个标准共享同一行为。
"""

from __future__ import annotations

from dataclasses import dataclass

from video_analyzer.models.enums import SourceKind, ToolCategory, ToolState
from video_analyzer.models.tools import (
    CodingToolReport,
    ToolEvidence,
    ToolVariation,
)


@dataclass
class Observation:
    """某工具在某个参数集/slice 中的一次观测。"""

    value_display: str
    scope: str
    evidence: ToolEvidence


def build_tool(
    tool_id: str,
    name_zh: str,
    name_std: str,
    category: ToolCategory,
    observations: list[Observation],
    *,
    enabled_when: str | None = None,
    frame_counts: dict[str, int] | None = None,
    source: SourceKind = SourceKind.INTERNAL,
    notes_zh: str | None = None,
) -> CodingToolReport | None:
    """从观测列表构造工具项，自动判定 enabled/disabled/varies。

    :param enabled_when: 取值等于此字符串时判为「启用」；
        None 表示该工具无启用概念（如 Profile、初始 QP），报 not_applicable
    :param frame_counts: varies 时各取值影响的帧数
    """
    if not observations:
        return None

    distinct = {o.value_display for o in observations}
    if len(distinct) > 1:
        # FR-016：取值不一致 → varies + 列出各取值分布
        by_value: dict[str, list[Observation]] = {}
        for o in observations:
            by_value.setdefault(o.value_display, []).append(o)
        variations = tuple(
            ToolVariation(
                value_display=value,
                scope="、".join(sorted({o.scope for o in obs})),
                frame_count=(frame_counts or {}).get(value),
                evidence=tuple(o.evidence for o in obs),
            )
            for value, obs in sorted(by_value.items())
        )
        return CodingToolReport(
            tool_id=tool_id,
            name_zh=name_zh,
            name_std=name_std,
            category=category,
            state=ToolState.VARIES,
            value_display="变化",
            evidence=tuple(o.evidence for o in observations),
            variations=variations,
            source=source,
            notes_zh=notes_zh,
        )

    value = observations[0].value_display
    if enabled_when is None:
        state = ToolState.NOT_APPLICABLE
    elif value == enabled_when:
        state = ToolState.ENABLED
    else:
        state = ToolState.DISABLED

    return CodingToolReport(
        tool_id=tool_id,
        name_zh=name_zh,
        name_std=name_std,
        category=category,
        state=state,
        value_display=value,
        evidence=tuple(o.evidence for o in observations),
        source=source,
        notes_zh=notes_zh,
    )


def flag_state(value: int | None) -> str:
    """标志位 → 中文取值。None 表示字段在码流中不存在（章程 I.1）。"""
    if value is None:
        return "不适用（字段不存在）"
    return "是" if value else "否"


def dedup_observations(observations: list[Observation]) -> list[Observation]:
    """同取值只保留首个观测 —— 否则 evidence 会有上千条重复项。"""
    seen: set[str] = set()
    out: list[Observation] = []
    for o in observations:
        if o.value_display in seen:
            continue
        seen.add(o.value_display)
        out.append(o)
    return out


def evidence_from(
    root,
    element: str,
    value,
    *,
    structure: str,
    ps_id: int | None = None,
    ps_version: int | None = None,
) -> ToolEvidence:
    """构造 evidence，比特偏移从语法树里查。

    查不到时 bit_offset 为 None —— 那说明该字段在此码流中不存在
    （如 Main profile 无 RExt 字段），不猜一个位置（章程 I.1）。
    """
    node = root.find(element) if root is not None else None
    return ToolEvidence(
        element_name=element,
        element_value=value,
        structure=structure,
        ps_id=ps_id,
        ps_version=ps_version,
        bit_offset=node.bit_offset if node else None,
    )
