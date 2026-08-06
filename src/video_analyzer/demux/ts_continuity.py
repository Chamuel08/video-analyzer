"""MPEG-2 TS continuity_counter 检查（T033、FR-006）。

直接读 188 字节包头，不经 ffmpeg —— 这是纯结构检查，无需解码，
且 ffmpeg 只在 loglevel warning 里以文本形式报这类问题，
按章程 IV.4 不能作为主数据通路。
"""

from __future__ import annotations

from pathlib import Path

from video_analyzer.models.enums import Severity
from video_analyzer.models.issues import AnalysisIssue

TS_PACKET_SIZE = 188
SYNC_BYTE = 0x47
MAX_ISSUES = 200
"""上报上限 —— 严重损坏的流可能有上万个不连续，没必要全列。"""


def check_continuity(path: Path, *, max_issues: int = MAX_ISSUES) -> list[AnalysisIssue]:
    """检查各 PID 的 continuity_counter 是否连续。

    规则（ISO/IEC 13818-1 §2.4.3.3）：
    * 每个 PID 独立计数，0–15 循环
    * 仅当 adaptation_field_control 表明有载荷时才递增
    * 重复包（cc 与上一个相同且载荷相同）是合法的
    """
    issues: list[AnalysisIssue] = []
    last_cc: dict[int, int] = {}
    data = path.read_bytes()

    if len(data) < TS_PACKET_SIZE or data[0] != SYNC_BYTE:
        return [
            AnalysisIssue(
                severity=Severity.WARNING,
                code="TS_SYNC_NOT_FOUND",
                message_zh="未在文件起始找到 TS 同步字节 0x47",
                byte_offset=0,
            )
        ]

    for offset in range(0, len(data) - TS_PACKET_SIZE + 1, TS_PACKET_SIZE):
        pkt = data[offset : offset + TS_PACKET_SIZE]
        if pkt[0] != SYNC_BYTE:
            if len(issues) < max_issues:
                issues.append(
                    AnalysisIssue(
                        severity=Severity.ERROR,
                        code="TS_SYNC_LOST",
                        message_zh=f"TS 包同步丢失（偏移 {offset}）",
                        byte_offset=offset,
                    )
                )
            continue

        pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
        if pid == 0x1FFF:  # 填充包不参与计数
            continue

        afc = (pkt[3] >> 4) & 0x03
        has_payload = afc in (1, 3)
        cc = pkt[3] & 0x0F

        if not has_payload:
            continue

        prev = last_cc.get(pid)
        if prev is not None:
            expected = (prev + 1) & 0x0F
            if cc != expected and cc != prev:  # cc == prev 是合法重复包
                if len(issues) < max_issues:
                    issues.append(
                        AnalysisIssue(
                            severity=Severity.WARNING,
                            code="TS_CONTINUITY_BREAK",
                            message_zh=(
                                f"PID 0x{pid:04X} 连续计数跳变："
                                f"期望 {expected}，实际 {cc}"
                            ),
                            byte_offset=offset,
                        )
                    )
        last_cc[pid] = cc

    return issues
