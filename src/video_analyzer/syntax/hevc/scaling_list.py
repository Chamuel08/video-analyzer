"""HEVC 缩放列表（§7.3.4）。

与 H.264 的缩放矩阵**结构不同** —— HEVC 用 4 个 sizeId 各 6 个 matrixId，
且支持从前一个列表预测（scaling_list_pred_mode_flag）。故独立实现，
不复用 v0.1 的 h264/scaling_list.py。
"""

from __future__ import annotations

from video_analyzer.syntax.tree import TreeBuilder


def parse_scaling_list_data(tb: TreeBuilder) -> None:
    """scaling_list_data（§7.3.4）。"""
    with tb.structure("scaling_list_data"):
        for size_id in range(4):
            matrix_count = 6 if size_id != 3 else 2
            step = 3 if size_id == 3 else 1
            for matrix_id in range(0, 6, step) if size_id == 3 else range(6):
                pred_mode = tb.flag(
                    f"scaling_list_pred_mode_flag[{size_id}][{matrix_id}]"
                )
                if not pred_mode:
                    tb.ue(f"scaling_list_pred_matrix_id_delta[{size_id}][{matrix_id}]")
                else:
                    coef_num = min(64, 1 << (4 + (size_id << 1)))
                    if size_id > 1:
                        tb.se(f"scaling_list_dc_coef_minus8[{size_id - 2}][{matrix_id}]")
                    for i in range(coef_num):
                        tb.se(f"scaling_list_delta_coef[{size_id}][{matrix_id}][{i}]")
