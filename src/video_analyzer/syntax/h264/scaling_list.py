"""缩放矩阵解析（T041、H.264 §7.3.2.1.1.1）。

SPS 与 PPS 共用，故独立成文件。
"""

from __future__ import annotations

from video_analyzer.syntax.tree import TreeBuilder


def parse_scaling_list(tb: TreeBuilder, size: int, index: int) -> list[int]:
    """解析一个缩放列表。

    返回解码后的列表值。``useDefaultScalingMatrixFlag`` 由
    delta 为 0 导致 nextScale 归零时置位（标准 §7.3.2.1.1.1）。
    """
    with tb.structure(f"scaling_list[{index}]"):
        last_scale = 8
        next_scale = 8
        values: list[int] = []
        use_default = False
        for j in range(size):
            if next_scale != 0:
                delta = tb.se(f"delta_scale[{j}]")
                next_scale = (last_scale + delta + 256) % 256
                if j == 0 and next_scale == 0:
                    use_default = True
            values.append(last_scale if next_scale == 0 else next_scale)
            last_scale = values[-1]
        if use_default:
            tb.note("useDefaultScalingMatrixFlag", 1)
        return values


def parse_scaling_matrices(
    tb: TreeBuilder,
    *,
    chroma_format_idc: int,
    count_8x8: int,
    prefix: str = "",
) -> None:
    """解析一组缩放矩阵（4 个 4x4 亮度/色度 + 若干 8x8）。

    :param count_8x8: 8x8 矩阵个数。4:4:4 为 6，其余为 2。
    """
    total = 6 + count_8x8
    for i in range(total):
        name = f"{prefix}seq_scaling_list_present_flag[{i}]" if prefix else (
            f"scaling_list_present_flag[{i}]"
        )
        present = tb.flag(name)
        if present:
            parse_scaling_list(tb, 16 if i < 6 else 64, i)
