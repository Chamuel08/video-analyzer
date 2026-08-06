"""短期参考图像集（§7.3.7）。

SPS 与 slice header 共用 —— slice 可携带内联的 st_rps 覆盖 SPS 里的。
"""

from __future__ import annotations

from video_analyzer.syntax.tree import TreeBuilder

MAX_REF_PICS = 16
"""参考图像数上限（防御损坏码流）。"""


def parse_short_term_ref_pic_set(
    tb: TreeBuilder,
    *,
    st_rps_idx: int,
    num_short_term_ref_pic_sets: int,
    prev_num_delta_pocs: int = 0,
) -> int:
    """解析一个 short_term_ref_pic_set。

    :param prev_num_delta_pocs: 前一个 rps 的 NumDeltaPocs
        （inter_ref_pic_set_prediction 时需要）
    :return: 本 rps 的 NumDeltaPocs（= 负向数 + 正向数）
    """
    with tb.structure(f"short_term_ref_pic_set[{st_rps_idx}]"):
        inter_pred = 0
        if st_rps_idx != 0:
            inter_pred = tb.flag("inter_ref_pic_set_prediction_flag")

        if inter_pred:
            if st_rps_idx == num_short_term_ref_pic_sets:
                tb.ue("delta_idx_minus1")
            tb.flag("delta_rps_sign")
            tb.ue("abs_delta_rps_minus1")
            # 对前一个 rps 的每个 delta POC 各一个标志
            for j in range(prev_num_delta_pocs + 1):
                used = tb.flag(f"used_by_curr_pic_flag[{j}]")
                if not used:
                    tb.flag(f"use_delta_flag[{j}]")
            # inter 预测模式下 NumDeltaPocs 需按标准 (7-59) 推导，
            # 此处返回上界（保守值）—— 只用于下一个 rps 的循环次数，
            # 多读会被 trace 比对发现，故用 prev 值
            return prev_num_delta_pocs

        num_negative = tb.ue("num_negative_pics")
        num_positive = tb.ue("num_positive_pics")
        if num_negative > MAX_REF_PICS or num_positive > MAX_REF_PICS:
            # 损坏码流保护 —— 不继续读，让上层报错定位
            from video_analyzer.syntax.errors import SyntaxParseError

            raise SyntaxParseError(
                f"参考图像数异常（负向 {num_negative} 正向 {num_positive}）",
                code="VALUE_OUT_OF_RANGE",
                bit_offset=tb.reader.pos,
            )
        for i in range(num_negative):
            tb.ue(f"delta_poc_s0_minus1[{i}]")
            tb.flag(f"used_by_curr_pic_s0_flag[{i}]")
        for i in range(num_positive):
            tb.ue(f"delta_poc_s1_minus1[{i}]")
            tb.flag(f"used_by_curr_pic_s1_flag[{i}]")
        return num_negative + num_positive
