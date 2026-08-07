"""VVC 编码工具识别（v0.4 P4、SC-402）。

**VVC 是四个标准里工具最多的** —— 本模块产出 40+ 项，是「编码工具
可视化」这一产品定位价值最高的部分。

工具状态的 varies 判定与 evidence 构造走 `syntax/tools_common`
（FR-016 只有一处实现，四个标准共用）。

数据来源全是 SPS 的标志位 —— 实测 vvenc 的工具开关都真实进入 SPS
（16 组对照流验证，见 research §5）。这与 AV1 形成对比：
SVT-AV1 会忽略大半 `enable-*` 参数，序列头标志位不变。
"""

from __future__ import annotations

from video_analyzer.models.enums import ToolCategory
from video_analyzer.models.tools import CodingToolReport, CodingToolSet
from video_analyzer.syntax.tools_common import (
    Observation,
    build_tool,
    evidence_from,
    flag_state,
)
from video_analyzer.syntax.vvc.sps import Sps


def _obs(sps: Sps, element: str, display: str) -> list[Observation]:
    """单一观测（工具开关在 SPS 里只出现一次）。"""
    return [
        Observation(
            value_display=display,
            scope=f"SPS {sps.sps_seq_parameter_set_id}",
            evidence=evidence_from(
                sps.root, element, sps.root.get_int(element), structure="sps"
            ),
        )
    ]


def _flag_tool(
    sps: Sps,
    tool_id: str,
    name_zh: str,
    element: str,
    category: ToolCategory,
    *,
    notes_zh: str | None = None,
) -> CodingToolReport | None:
    """开关型工具（绝大多数 VVC 工具都是）。"""
    value = getattr(sps, element, None)
    if value is None:
        return None
    return build_tool(
        tool_id,
        name_zh,
        element,
        category,
        _obs(sps, element, flag_state(value)),
        enabled_when="是",
        notes_zh=notes_zh,
    )


def analyze_tools(result) -> CodingToolSet:
    """从解析结果产出工具清单。

    :param result: VvcParseResult（需有 sps_list 属性）
    """
    sps_list = getattr(result, "sps_list", None) or []
    if not sps_list:
        return CodingToolSet(tools=())

    tools: list[CodingToolReport | None] = []
    for sps in sps_list[:1]:  # 多 SPS 的 varies 由 _multi_sps_notes 处理
        tools.extend(_profile_tools(sps))
        tools.extend(_partition_tools(sps))
        tools.extend(_intra_tools(sps))
        tools.extend(_inter_tools(sps))
        tools.extend(_transform_tools(sps))
        tools.extend(_filter_tools(sps))
        tools.extend(_other_tools(sps))

    tools.extend(_multi_sps_notes(sps_list))
    return CodingToolSet(tools=tuple(t for t in tools if t is not None))


# ============================================ Profile 与序列属性


def _profile_tools(sps: Sps) -> list[CodingToolReport | None]:
    ptl = sps.ptl
    out: list[CodingToolReport | None] = []

    if ptl is not None:
        out.append(
            build_tool(
                "profile_level", "Profile / Tier / Level",
                "general_profile_idc", ToolCategory.PROFILE,
                _obs(
                    sps, "general_profile_idc",
                    f"{ptl.profile_zh}，{ptl.tier_zh} Tier，Level {ptl.level_zh}",
                ),
            )
        )
    out.append(
        build_tool(
            "chroma_format", "色度格式", "sps_chroma_format_idc",
            ToolCategory.CHROMA,
            _obs(sps, "sps_chroma_format_idc", sps.chroma_format_zh),
        )
    )
    out.append(
        build_tool(
            "bit_depth", "位深", "sps_bitdepth_minus8", ToolCategory.PROFILE,
            _obs(sps, "sps_bitdepth_minus8", f"{sps.bit_depth} bit"),
        )
    )
    out.append(
        build_tool(
            "frame_size", "最大帧尺寸", "sps_pic_width_max_in_luma_samples",
            ToolCategory.PROFILE,
            _obs(
                sps, "sps_pic_width_max_in_luma_samples",
                f"{sps.width}x{sps.height}",
            ),
        )
    )
    out.append(
        _flag_tool(
            sps, "gdr", "渐进解码刷新 (GDR)", "sps_gdr_enabled_flag",
            ToolCategory.REFERENCE,
            notes_zh="GDR 帧不是随机接入点 —— 需多帧才恢复完整画面",
        )
    )
    out.append(
        _flag_tool(
            sps, "rpr", "参考图像重采样 (RPR)",
            "sps_ref_pic_resampling_enabled_flag", ToolCategory.REFERENCE,
            notes_zh="参考图像分辨率可不同于当前图像，MV 需缩放",
        )
    )
    out.append(
        _flag_tool(
            sps, "subpicture", "子图像 (Subpicture)",
            "sps_subpic_info_present_flag", ToolCategory.PROFILE,
        )
    )
    return out


# ============================================ 划分（VVC 的 QTMT）


def _partition_tools(sps: Sps) -> list[CodingToolReport | None]:
    out: list[CodingToolReport | None] = []

    out.append(
        build_tool(
            "ctu_size", "CTU 尺寸", "sps_log2_ctu_size_minus5",
            ToolCategory.PREDICTION,
            _obs(
                sps, "sps_log2_ctu_size_minus5",
                f"{sps.ctu_size}x{sps.ctu_size}",
            ),
            notes_zh="VVC 支持 32/64/128，H.264 的宏块恒为 16x16",
        )
    )
    out.append(
        build_tool(
            "min_cb_size", "最小编码块尺寸",
            "sps_log2_min_luma_coding_block_size_minus2",
            ToolCategory.PREDICTION,
            _obs(
                sps, "sps_log2_min_luma_coding_block_size_minus2",
                f"{sps.min_cb_size}x{sps.min_cb_size}",
            ),
        )
    )
    out.append(
        _flag_tool(
            sps, "dual_tree", "双树划分（亮度/色度独立）",
            "sps_qtbtt_dual_tree_intra_flag", ToolCategory.PREDICTION,
            notes_zh="帧内切片的亮度与色度可用不同的划分树",
        )
    )
    out.append(
        build_tool(
            "mtt_depth_intra_luma", "多类型树深度（帧内亮度）",
            "sps_max_mtt_hierarchy_depth_intra_slice_luma",
            ToolCategory.PREDICTION,
            _obs(
                sps, "sps_max_mtt_hierarchy_depth_intra_slice_luma",
                str(sps.sps_max_mtt_hierarchy_depth_intra_slice_luma),
            ),
            notes_zh="BT/TT 的最大嵌套深度；0 表示只用四叉树",
        )
    )
    out.append(
        build_tool(
            "mtt_depth_inter", "多类型树深度（帧间）",
            "sps_max_mtt_hierarchy_depth_inter_slice",
            ToolCategory.PREDICTION,
            _obs(
                sps, "sps_max_mtt_hierarchy_depth_inter_slice",
                str(sps.sps_max_mtt_hierarchy_depth_inter_slice),
            ),
        )
    )
    out.append(
        _flag_tool(
            sps, "partition_override", "划分约束可逐图像覆盖",
            "sps_partition_constraints_override_enabled_flag",
            ToolCategory.PREDICTION,
        )
    )
    out.append(
        _flag_tool(
            sps, "virtual_boundaries", "虚拟边界",
            "sps_virtual_boundaries_enabled_flag", ToolCategory.FILTER,
            notes_zh="边界处禁用环路滤波，用于 360 视频拼接",
        )
    )
    out.append(
        _flag_tool(
            sps, "entropy_sync", "熵编码同步（WPP）",
            "sps_entropy_coding_sync_enabled_flag", ToolCategory.ENTROPY,
        )
    )
    return out


# ============================================ 帧内预测


def _intra_tools(sps: Sps) -> list[CodingToolReport | None]:
    return [
        _flag_tool(
            sps, "mip", "矩阵加权帧内预测 (MIP)", "sps_mip_enabled_flag",
            ToolCategory.PREDICTION,
        ),
        _flag_tool(
            sps, "cclm", "跨分量线性模型 (CCLM)", "sps_cclm_enabled_flag",
            ToolCategory.CHROMA,
            notes_zh="由亮度重建预测色度",
        ),
        _flag_tool(
            sps, "isp", "帧内子划分 (ISP)", "sps_isp_enabled_flag",
            ToolCategory.PREDICTION,
        ),
        _flag_tool(
            sps, "mrl", "多参考行 (MRL)", "sps_mrl_enabled_flag",
            ToolCategory.PREDICTION,
            notes_zh="帧内预测可用非相邻的参考行",
        ),
        _flag_tool(
            sps, "ibc", "帧内块拷贝 (IBC)", "sps_ibc_enabled_flag",
            ToolCategory.PREDICTION,
            notes_zh="屏幕内容编码工具",
        ),
        _flag_tool(
            sps, "palette", "调色板模式 (Palette)",
            "sps_palette_enabled_flag", ToolCategory.PREDICTION,
            notes_zh="屏幕内容编码工具",
        ),
        _flag_tool(
            sps, "act", "自适应色彩变换 (ACT)", "sps_act_enabled_flag",
            ToolCategory.CHROMA,
            notes_zh="仅 4:4:4 可用",
        ),
        _flag_tool(
            sps, "bdpcm", "块级差分脉冲编码 (BDPCM)",
            "sps_bdpcm_enabled_flag", ToolCategory.PREDICTION,
        ),
    ]


# ============================================ 帧间预测


def _inter_tools(sps: Sps) -> list[CodingToolReport | None]:
    return [
        _flag_tool(
            sps, "affine", "仿射运动补偿 (Affine)",
            "sps_affine_enabled_flag", ToolCategory.PREDICTION,
            notes_zh="4/6 参数仿射模型，可表达旋转与缩放",
        ),
        _flag_tool(
            sps, "sbtmvp", "基于子块的时域 MV 预测 (SbTMVP)",
            "sps_sbtmvp_enabled_flag", ToolCategory.PREDICTION,
        ),
        _flag_tool(
            sps, "temporal_mvp", "时域运动矢量预测 (TMVP)",
            "sps_temporal_mvp_enabled_flag", ToolCategory.PREDICTION,
        ),
        _flag_tool(
            sps, "amvr", "自适应运动矢量精度 (AMVR)",
            "sps_amvr_enabled_flag", ToolCategory.PREDICTION,
        ),
        _flag_tool(
            sps, "bdof", "双向光流 (BDOF)", "sps_bdof_enabled_flag",
            ToolCategory.PREDICTION,
        ),
        _flag_tool(
            sps, "dmvr", "解码端运动矢量修正 (DMVR)",
            "sps_dmvr_enabled_flag", ToolCategory.PREDICTION,
        ),
        _flag_tool(
            sps, "gpm", "几何划分模式 (GPM)", "sps_gpm_enabled_flag",
            ToolCategory.PREDICTION,
            notes_zh="非矩形划分，需多边形图元渲染",
        ),
        _flag_tool(
            sps, "ciip", "联合帧内帧间预测 (CIIP)",
            "sps_ciip_enabled_flag", ToolCategory.PREDICTION,
        ),
        _flag_tool(
            sps, "mmvd", "带 MV 差的合并模式 (MMVD)",
            "sps_mmvd_enabled_flag", ToolCategory.PREDICTION,
        ),
        _flag_tool(
            sps, "smvd", "对称 MV 差 (SMVD)", "sps_smvd_enabled_flag",
            ToolCategory.PREDICTION,
        ),
        _flag_tool(
            sps, "weighted_pred", "加权预测（单向）",
            "sps_weighted_pred_flag", ToolCategory.REFERENCE,
        ),
        _flag_tool(
            sps, "weighted_bipred", "加权预测（双向）",
            "sps_weighted_bipred_flag", ToolCategory.REFERENCE,
        ),
        _flag_tool(
            sps, "long_term_ref", "长期参考图像",
            "sps_long_term_ref_pics_flag", ToolCategory.REFERENCE,
        ),
    ]


# ============================================ 变换与量化


def _transform_tools(sps: Sps) -> list[CodingToolReport | None]:
    out: list[CodingToolReport | None] = [
        _flag_tool(
            sps, "mts", "多变换选择 (MTS)", "sps_mts_enabled_flag",
            ToolCategory.TRANSFORM,
        ),
        _flag_tool(
            sps, "mts_intra_explicit", "MTS 显式信号（帧内）",
            "sps_explicit_mts_intra_enabled_flag", ToolCategory.TRANSFORM,
        ),
        _flag_tool(
            sps, "mts_inter_explicit", "MTS 显式信号（帧间）",
            "sps_explicit_mts_inter_enabled_flag", ToolCategory.TRANSFORM,
        ),
        _flag_tool(
            sps, "lfnst", "低频不可分变换 (LFNST)",
            "sps_lfnst_enabled_flag", ToolCategory.TRANSFORM,
        ),
        _flag_tool(
            sps, "sbt", "子块变换 (SBT)", "sps_sbt_enabled_flag",
            ToolCategory.TRANSFORM,
        ),
        _flag_tool(
            sps, "transform_skip", "变换跳过",
            "sps_transform_skip_enabled_flag", ToolCategory.TRANSFORM,
        ),
        _flag_tool(
            sps, "joint_cbcr", "色度联合编码 (JCCR)",
            "sps_joint_cbcr_enabled_flag", ToolCategory.CHROMA,
        ),
        _flag_tool(
            sps, "dep_quant", "依赖量化 (DQ)",
            "sps_dep_quant_enabled_flag", ToolCategory.TRANSFORM,
            notes_zh="又称网格量化 (TCQ)",
        ),
        _flag_tool(
            sps, "sign_data_hiding", "符号位隐藏 (SDH)",
            "sps_sign_data_hiding_enabled_flag", ToolCategory.TRANSFORM,
        ),
        _flag_tool(
            sps, "scaling_list", "自定义缩放矩阵",
            "sps_explicit_scaling_list_enabled_flag", ToolCategory.TRANSFORM,
            notes_zh="系数由 APS 携带（aps_params_type=2）",
        ),
    ]
    out.append(
        build_tool(
            "max_tb_size", "最大变换块尺寸",
            "sps_max_luma_transform_size_64_flag", ToolCategory.TRANSFORM,
            _obs(
                sps, "sps_max_luma_transform_size_64_flag",
                "64x64" if sps.sps_max_luma_transform_size_64_flag else "32x32",
            ),
        )
    )
    return out


# ============================================ 环路滤波


def _filter_tools(sps: Sps) -> list[CodingToolReport | None]:
    return [
        _flag_tool(
            sps, "sao", "样点自适应偏移 (SAO)", "sps_sao_enabled_flag",
            ToolCategory.FILTER,
        ),
        _flag_tool(
            sps, "alf", "自适应环路滤波 (ALF)", "sps_alf_enabled_flag",
            ToolCategory.FILTER,
            notes_zh="滤波系数由 APS 携带（aps_params_type=0）",
        ),
        _flag_tool(
            sps, "ccalf", "跨分量 ALF (CC-ALF)", "sps_ccalf_enabled_flag",
            ToolCategory.FILTER,
            notes_zh="需 ALF 启用；系数同在 ALF 类型的 APS 中",
        ),
        _flag_tool(
            sps, "lmcs", "亮度映射与色度缩放 (LMCS)",
            "sps_lmcs_enabled_flag", ToolCategory.FILTER,
            notes_zh="映射曲线由 APS 携带（aps_params_type=1）",
        ),
    ]


# ============================================ 其它


def _other_tools(sps: Sps) -> list[CodingToolReport | None]:
    return [
        build_tool(
            "poc_lsb_bits", "POC LSB 位宽",
            "sps_log2_max_pic_order_cnt_lsb_minus4", ToolCategory.REFERENCE,
            _obs(
                sps, "sps_log2_max_pic_order_cnt_lsb_minus4",
                f"{sps.sps_log2_max_pic_order_cnt_lsb_minus4 + 4} bit",
            ),
        ),
        _flag_tool(
            sps, "entry_points", "分块入口点偏移",
            "sps_entry_point_offsets_present_flag", ToolCategory.ENTROPY,
        ),
    ]


def _multi_sps_notes(sps_list) -> list[CodingToolReport | None]:
    """多 SPS 场景下的帧尺寸变化（FR-016 的 varies 判定）。

    工具名与展示内容必须一致 —— 这里报的是**尺寸**，
    故名为 sequence_frame_size 而非「SPS 数量」
    （v0.3 踩过这个错配，见 syntax/av1/tools.py 的同名项）。
    """
    if not sps_list:
        return []
    obs = [
        Observation(
            value_display=f"{s.width}x{s.height}",
            scope=f"SPS #{i}",
            evidence=evidence_from(
                s.root, "sps_pic_width_max_in_luma_samples",
                s.root.get_int("sps_pic_width_max_in_luma_samples"),
                structure="sps",
            ),
        )
        for i, s in enumerate(sps_list)
    ]
    return [
        build_tool(
            "sequence_frame_size", "各 SPS 的帧尺寸",
            "sps_pic_width_max_in_luma_samples", ToolCategory.PROFILE,
            obs,
        )
    ]
