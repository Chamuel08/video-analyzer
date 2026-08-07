"""VVC APS（自适应参数集）解析（§7.3.2.6）。

**APS 是 VVC 特有的难点**：ALF/CC-ALF 的滤波系数、LMCS 的映射曲线、
缩放矩阵都在 APS 里携带，而引用它的图像在 PH/SH 里只给一个 id。
故「某帧用了哪组 ALF 系数」需要跨 NAL 关联 —— 这是 SC-404 的实质。

关联键是 **(aps_params_type, aps_adaptation_parameter_set_id)** 二元组：
三种类型各有独立的 id 空间（ALF 的 id=0 与 LMCS 的 id=0 是不同的 APS）。
再加上「同 id 可被后续 APS 覆盖」，故实际用
`(type, id, version)` 三元组管理 —— 复用 v0.1 的参数集版本管理机制。

元素名与 ffmpeg CBS 对齐 —— SC-401 的前提。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from video_analyzer.models.syntax import SyntaxNode
from video_analyzer.syntax.bitreader import BitReader, extract_rbsp
from video_analyzer.syntax.tree import TreeBuilder

APS_TYPE_ALF = 0
APS_TYPE_LMCS = 1
APS_TYPE_SCALING = 2

APS_TYPE_NAMES_ZH: dict[int, str] = {
    APS_TYPE_ALF: "ALF 自适应环路滤波",
    APS_TYPE_LMCS: "LMCS 亮度映射与色度缩放",
    APS_TYPE_SCALING: "缩放矩阵",
}


def aps_type_label_zh(aps_type: int) -> str:
    return APS_TYPE_NAMES_ZH.get(aps_type, f"保留 ({aps_type})")


@dataclass(frozen=True)
class AlfData:
    """ALF/CC-ALF 的信号标志与滤波器数量。

    **不保留系数本身** —— 系数是数百个整数，对「工具是否启用」
    与「哪帧用了哪组」这两个用途无贡献。需要展示系数时再补。
    """

    alf_luma_filter_signal_flag: int
    alf_chroma_filter_signal_flag: int
    alf_cc_cb_filter_signal_flag: int
    alf_cc_cr_filter_signal_flag: int
    alf_luma_num_filters_signalled_minus1: int = 0
    alf_chroma_num_alt_filters_minus1: int = 0
    alf_cc_cb_filters_signalled_minus1: int = 0
    alf_cc_cr_filters_signalled_minus1: int = 0
    alf_luma_clip_flag: int = 0
    alf_chroma_clip_flag: int = 0

    @property
    def luma_filter_count(self) -> int:
        return self.alf_luma_num_filters_signalled_minus1 + 1

    @property
    def summary_zh(self) -> str:
        parts = []
        if self.alf_luma_filter_signal_flag:
            parts.append(f"亮度 {self.luma_filter_count} 组")
        if self.alf_chroma_filter_signal_flag:
            parts.append(f"色度 {self.alf_chroma_num_alt_filters_minus1 + 1} 组")
        if self.alf_cc_cb_filter_signal_flag:
            parts.append("CC-ALF Cb")
        if self.alf_cc_cr_filter_signal_flag:
            parts.append("CC-ALF Cr")
        return "、".join(parts) if parts else "无滤波器"


@dataclass(frozen=True)
class LmcsData:
    """LMCS 的映射区间与色度缩放。"""

    lmcs_min_bin_idx: int
    lmcs_delta_max_bin_idx: int
    lmcs_delta_cw_prec_minus1: int
    lmcs_chroma_residual_scale_flag: int

    @property
    def max_bin_idx(self) -> int:
        return 15 - self.lmcs_delta_max_bin_idx

    @property
    def summary_zh(self) -> str:
        chroma = "含色度缩放" if self.lmcs_chroma_residual_scale_flag else "仅亮度映射"
        return f"区间 [{self.lmcs_min_bin_idx}, {self.max_bin_idx}]，{chroma}"


@dataclass(frozen=True)
class Aps:
    """一个 APS NAL 的解析结果。"""

    aps_params_type: int
    aps_adaptation_parameter_set_id: int
    aps_chroma_present_flag: int
    alf: AlfData | None = None
    lmcs: LmcsData | None = None
    scaling_list_present: bool = False
    root: SyntaxNode | None = None

    @property
    def type_label_zh(self) -> str:
        return aps_type_label_zh(self.aps_params_type)

    @property
    def key(self) -> tuple[int, int]:
        """关联键：(类型, id)。

        三种类型的 id 空间独立 —— ALF 的 id=0 与 LMCS 的 id=0
        是两个不同的 APS，只用 id 做键会混淆。
        """
        return (self.aps_params_type, self.aps_adaptation_parameter_set_id)

    @property
    def summary_zh(self) -> str:
        if self.alf is not None:
            return self.alf.summary_zh
        if self.lmcs is not None:
            return self.lmcs.summary_zh
        if self.scaling_list_present:
            return "缩放矩阵已发送"
        return "无内容"


def parse_aps(payload: bytes, base_bit_offset: int) -> Aps:
    """解析 APS RBSP（不含 NAL 头）。"""
    rbsp = extract_rbsp(payload)
    reader = BitReader(rbsp.data)
    tb = TreeBuilder(reader, rbsp, base_bit_offset)

    with tb.structure("adaptation_parameter_set_rbsp"):
        aps_type = tb.f("aps_params_type", 3)
        aps_id = tb.f("aps_adaptation_parameter_set_id", 5)
        chroma_present = tb.flag("aps_chroma_present_flag")

        alf = lmcs = None
        scaling = False
        if aps_type == APS_TYPE_ALF:
            alf = _parse_alf_data(tb, chroma_present)
        elif aps_type == APS_TYPE_LMCS:
            lmcs = _parse_lmcs_data(tb, chroma_present)
        elif aps_type == APS_TYPE_SCALING:
            scaling = True
            _skip_scaling_list_data(tb, chroma_present)

        tb.flag("aps_extension_flag")
        tb.rbsp_trailing_bits()

    return Aps(
        aps_params_type=aps_type,
        aps_adaptation_parameter_set_id=aps_id,
        aps_chroma_present_flag=chroma_present,
        alf=alf,
        lmcs=lmcs,
        scaling_list_present=scaling,
        root=tb.root(),
    )


def _parse_alf_data(tb: TreeBuilder, chroma_present: int) -> AlfData:
    """alf_data（§7.3.2.19）。

    系数逐个读出以正确推进比特位置，但不保留 ——
    见 AlfData 的 docstring。
    """
    luma_signal = tb.flag("alf_luma_filter_signal_flag")
    chroma_signal = cc_cb = cc_cr = 0
    if chroma_present:
        chroma_signal = tb.flag("alf_chroma_filter_signal_flag")
        cc_cb = tb.flag("alf_cc_cb_filter_signal_flag")
        cc_cr = tb.flag("alf_cc_cr_filter_signal_flag")

    luma_clip = chroma_clip = 0
    luma_filters_minus1 = 0
    chroma_alts_minus1 = 0
    cc_cb_minus1 = cc_cr_minus1 = 0

    if luma_signal:
        luma_clip = tb.flag("alf_luma_clip_flag")
        luma_filters_minus1 = tb.ue("alf_luma_num_filters_signalled_minus1")
        if luma_filters_minus1:
            # 25 个类别到滤波器的映射；索引位宽 = ceil(log2(滤波器数))
            bits = max(1, (luma_filters_minus1 + 1).bit_length() - 1)
            if (1 << bits) < luma_filters_minus1 + 1:
                bits += 1
            for i in range(25):
                tb.f(f"alf_luma_coeff_delta_idx[{i}]", bits)
        for i in range(luma_filters_minus1 + 1):
            for j in range(12):
                if tb.ue(f"alf_luma_coeff_abs[{i}][{j}]"):
                    tb.flag(f"alf_luma_coeff_sign[{i}][{j}]")
        if luma_clip:
            for i in range(luma_filters_minus1 + 1):
                for j in range(12):
                    tb.f(f"alf_luma_clip_idx[{i}][{j}]", 2)

    if chroma_signal:
        chroma_clip = tb.flag("alf_chroma_clip_flag")
        chroma_alts_minus1 = tb.ue("alf_chroma_num_alt_filters_minus1")
        for i in range(chroma_alts_minus1 + 1):
            for j in range(6):
                if tb.ue(f"alf_chroma_coeff_abs[{i}][{j}]"):
                    tb.flag(f"alf_chroma_coeff_sign[{i}][{j}]")
            if chroma_clip:
                for j in range(6):
                    tb.f(f"alf_chroma_clip_idx[{i}][{j}]", 2)

    for name, signalled in (("cc_cb", cc_cb), ("cc_cr", cc_cr)):
        if not signalled:
            continue
        count_minus1 = tb.ue(f"alf_{name}_filters_signalled_minus1")
        if name == "cc_cb":
            cc_cb_minus1 = count_minus1
        else:
            cc_cr_minus1 = count_minus1
        for k in range(count_minus1 + 1):
            for j in range(7):
                abs_val = tb.f(f"alf_{name}_mapped_coeff_abs[{k}][{j}]", 3)
                if abs_val:
                    tb.flag(f"alf_{name}_coeff_sign[{k}][{j}]")

    return AlfData(
        alf_luma_filter_signal_flag=luma_signal,
        alf_chroma_filter_signal_flag=chroma_signal,
        alf_cc_cb_filter_signal_flag=cc_cb,
        alf_cc_cr_filter_signal_flag=cc_cr,
        alf_luma_num_filters_signalled_minus1=luma_filters_minus1,
        alf_chroma_num_alt_filters_minus1=chroma_alts_minus1,
        alf_cc_cb_filters_signalled_minus1=cc_cb_minus1,
        alf_cc_cr_filters_signalled_minus1=cc_cr_minus1,
        alf_luma_clip_flag=luma_clip,
        alf_chroma_clip_flag=chroma_clip,
    )


def _parse_lmcs_data(tb: TreeBuilder, chroma_present: int) -> LmcsData:
    """lmcs_data（§7.3.2.20）。"""
    min_bin = tb.ue("lmcs_min_bin_idx")
    delta_max_bin = tb.ue("lmcs_delta_max_bin_idx")
    cw_prec_minus1 = tb.ue("lmcs_delta_cw_prec_minus1")
    max_bin = 15 - delta_max_bin
    for i in range(min_bin, max_bin + 1):
        if tb.f(f"lmcs_delta_abs_cw[{i}]", cw_prec_minus1 + 1):
            tb.flag(f"lmcs_delta_sign_cw_flag[{i}]")
    chroma_scale = 0
    if chroma_present:
        chroma_scale = tb.flag("lmcs_delta_abs_crs")
        if chroma_scale:
            tb.flag("lmcs_delta_sign_crs_flag")
    return LmcsData(
        lmcs_min_bin_idx=min_bin,
        lmcs_delta_max_bin_idx=delta_max_bin,
        lmcs_delta_cw_prec_minus1=cw_prec_minus1,
        lmcs_chroma_residual_scale_flag=chroma_scale,
    )


def _skip_scaling_list_data(tb: TreeBuilder, chroma_present: int) -> None:
    """scaling_list_data（§7.3.2.21）——解结构以推进位置。

    缩放矩阵有 28 个列表，系数数百个。本工具只需知道「是否发送了
    自定义缩放矩阵」，故不保留内容。
    """
    for i in range(28):
        if not chroma_present and i not in (0, 2, 8, 14, 20, 26):
            # 无色度时只有亮度相关的列表存在
            continue
        pred_mode = 0
        if i > 1:
            pred_mode = tb.flag(f"scaling_list_copy_mode_flag[{i}]")
        if not pred_mode:
            tb.flag(f"scaling_list_pred_mode_flag[{i}]")
            tb.ue(f"scaling_list_pred_id_delta[{i}]")
            count = 64 if i >= 20 else (16 if i >= 8 else 4)
            if i >= 26:
                tb.se(f"scaling_list_dc_coef[{i}]")
            for j in range(count):
                tb.se(f"scaling_list_delta_coef[{i}][{j}]")
