"""显示顺序推导（跨标准共用）。

POC 的**计算**是标准特有的（见 syntax/h264/poc.py、syntax/hevc/poc.py），
但「按 POC 排出显示顺序」的逻辑四个标准一致，故留在 core/。
"""

from __future__ import annotations


def assign_display_order(
    pocs: list[int | None], idr_flags: list[bool] | None = None
) -> list[int | None]:
    """按 POC 排序得出显示顺序序号。

    **必须按 IDR 分段排序**：IDR 处 POC 重置回 0，若全局排序，
    不同 GOP 的 POC 区间会重叠交错（第 2 个 GOP 的 poc=0 会排到
    第 1 个 GOP 的 poc=2 之前）。每个 IDR 开启一个独立的 POC 域，
    段内按 POC 排序，段间按解码顺序拼接。

    POC 不可得的帧（解析失败）显示顺序为 None —— 不猜（章程 I.1）。
    相同 POC 时按解码顺序稳定排序。
    """
    n = len(pocs)
    if idr_flags is None:
        # 无 IDR 信息时退化为全局排序（单 GOP 流或纯 P 帧流仍正确）
        idr_flags = [False] * n

    # 切分 POC 域：每个 IDR 起一段
    segments: list[list[int]] = []
    current: list[int] = []
    for i in range(n):
        if idr_flags[i] and current:
            segments.append(current)
            current = []
        current.append(i)
    if current:
        segments.append(current)

    out: list[int | None] = [None] * n
    next_display = 0
    for seg in segments:
        indexed = [(pocs[i], i) for i in seg if pocs[i] is not None]
        indexed.sort(key=lambda p: (p[0], p[1]))
        for _poc, decode_idx in indexed:
            out[decode_idx] = next_display
            next_display += 1
    return out
