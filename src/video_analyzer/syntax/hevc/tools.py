"""HEVC 编码工具识别（v0.2 P3、对应 v0.1 的 FR-014）。

覆盖 spec 列出的 HEVC 工具集：CTU/CB/TU 尺寸、AMP、SAO、
强帧内平滑、PCM、变换跳过、符号数据隐藏、时域 MVP、加权预测、
分块结构（tile/WPP/dependent slice）、位深与色度格式。

复用 `syntax/tools_common` 的判定逻辑 —— varies 检测、evidence 构造
与 H.264 完全一致（FR-016 只有一处实现）。
"""

from __future__ import annotations

from video_analyzer.models.enums import SourceKind, ToolCategory, ToolState
from video_analyzer.models.tools import CodingToolReport, CodingToolSet
from video_analyzer.syntax.hevc.pps import Pps
from video_analyzer.syntax.hevc.ptl import profile_name
from video_analyzer.syntax.hevc.sps import Sps
from video_analyzer.syntax.tools_common import (
    Observation,
    build_tool,
    dedup_observations,
    evidence_from,
    flag_state,
)


def _sps_obs(sps_items, element: str, fmt) -> list[Observation]:
    return [
        Observation(
            value_display=fmt(sps),
            scope=f"SPS id={key[0]} v{key[1]}",
            evidence=evidence_from(
                sps.root, element, sps.root.get_int(element),
                structure="sps", ps_id=key[0], ps_version=key[1],
            ),
        )
        for key, sps in sps_items
    ]


def _pps_obs(pps_items, element: str, fmt) -> list[Observation]:
    return [
        Observation(
            value_display=fmt(pps),
            scope=f"PPS id={key[0]} v{key[1]}",
            evidence=evidence_from(
                pps.root, element, pps.root.get_int(element),
                structure="pps", ps_id=key[0], ps_version=key[1],
            ),
        )
        for key, pps in pps_items
    ]


def analyze_tools(result) -> CodingToolSet:
    """从 HEVC 解析结果推导工具清单。"""
    store = result.store
    sps_items = sorted(store.sps_versions.items())
    pps_items = sorted(store.pps_versions.items())
    if not sps_items:
        return CodingToolSet(codec="hevc", tools=())

    tools: list[CodingToolReport | None] = []
    tools.extend(_sps_tools(sps_items))
    tools.extend(_pps_tools(pps_items))
    tools.extend(_slice_tools(result))
    return CodingToolSet(codec="hevc", tools=tuple(t for t in tools if t))


# ------------------------------------------------------------ SPS 工具


def _sps_tools(sps_items) -> list[CodingToolReport | None]:
    out: list[CodingToolReport | None] = []

    out.append(
        build_tool(
            "profile_tier_level",
            "Profile / Tier / Level",
            "general_profile_idc / general_tier_flag / general_level_idc",
            ToolCategory.PROFILE,
            [
                Observation(
                    value_display=(
                        f"{profile_name(s.general_profile_idc)} "
                        f"{s.tier_name} L{s.level_display}"
                    ),
                    scope=f"SPS id={k[0]} v{k[1]}",
                    evidence=evidence_from(
                        s.root, "general_profile_idc", s.general_profile_idc,
                        structure="sps", ps_id=k[0], ps_version=k[1],
                    ),
                )
                for k, s in sps_items
            ],
        )
    )

    out.append(
        build_tool(
            "chroma_format",
            "色度格式",
            "chroma_format_idc",
            ToolCategory.CHROMA,
            _sps_obs(sps_items, "chroma_format_idc", lambda s: s.chroma_format_name),
        )
    )
    out.append(
        build_tool(
            "bit_depth",
            "位深",
            "bit_depth_luma_minus8 / bit_depth_chroma_minus8",
            ToolCategory.CHROMA,
            [
                Observation(
                    value_display=f"{s.bit_depth_luma}/{s.bit_depth_chroma} bit",
                    scope=f"SPS id={k[0]} v{k[1]}",
                    evidence=evidence_from(
                        s.root, "bit_depth_luma_minus8", s.bit_depth_luma - 8,
                        structure="sps", ps_id=k[0], ps_version=k[1],
                    ),
                )
                for k, s in sps_items
            ],
        )
    )

    # HEVC 特有：CTU 尺寸（H.264 的宏块固定 16x16，无此概念）
    out.append(
        build_tool(
            "ctu_size",
            "CTU 尺寸",
            "log2_min_luma_coding_block_size_minus3 + log2_diff_max_min_luma_coding_block_size",
            ToolCategory.TRANSFORM,
            [
                Observation(
                    value_display=f"{s.ctb_size}x{s.ctb_size}",
                    scope=f"SPS id={k[0]} v{k[1]}",
                    evidence=evidence_from(
                        s.root, "log2_diff_max_min_luma_coding_block_size",
                        s.log2_diff_max_min_luma_coding_block_size,
                        structure="sps", ps_id=k[0], ps_version=k[1],
                    ),
                )
                for k, s in sps_items
            ],
        )
    )
    out.append(
        build_tool(
            "min_cb_size",
            "最小 CB 尺寸",
            "log2_min_luma_coding_block_size_minus3",
            ToolCategory.TRANSFORM,
            _sps_obs(
                sps_items,
                "log2_min_luma_coding_block_size_minus3",
                lambda s: f"{s.min_cb_size}x{s.min_cb_size}",
            ),
        )
    )
    out.append(
        build_tool(
            "tu_size_range",
            "TU 尺寸范围",
            "log2_min_luma_transform_block_size_minus2 + log2_diff_max_min_luma_transform_block_size",
            ToolCategory.TRANSFORM,
            [
                Observation(
                    value_display=(
                        f"{1 << s.log2_min_luma_transform_block_size}–"
                        f"{1 << (s.log2_min_luma_transform_block_size + s.log2_diff_max_min_luma_transform_block_size)}"
                    ),
                    scope=f"SPS id={k[0]} v{k[1]}",
                    evidence=evidence_from(
                        s.root, "log2_diff_max_min_luma_transform_block_size",
                        s.log2_diff_max_min_luma_transform_block_size,
                        structure="sps", ps_id=k[0], ps_version=k[1],
                    ),
                )
                for k, s in sps_items
            ],
        )
    )
    out.append(
        build_tool(
            "transform_hierarchy_depth",
            "变换树深度 (帧间/帧内)",
            "max_transform_hierarchy_depth_inter / _intra",
            ToolCategory.TRANSFORM,
            [
                Observation(
                    value_display=(
                        f"{s.max_transform_hierarchy_depth_inter}/"
                        f"{s.max_transform_hierarchy_depth_intra}"
                    ),
                    scope=f"SPS id={k[0]} v{k[1]}",
                    evidence=evidence_from(
                        s.root, "max_transform_hierarchy_depth_inter",
                        s.max_transform_hierarchy_depth_inter,
                        structure="sps", ps_id=k[0], ps_version=k[1],
                    ),
                )
                for k, s in sps_items
            ],
        )
    )

    # HEVC 特有的环路滤波与预测工具
    for tool_id, name_zh, element, getter in (
        ("sao", "样点自适应偏移 (SAO)", "sample_adaptive_offset_enabled_flag",
         lambda s: s.sample_adaptive_offset_enabled_flag),
        ("amp", "非对称运动划分 (AMP)", "amp_enabled_flag",
         lambda s: s.amp_enabled_flag),
        ("strong_intra_smoothing", "强帧内平滑",
         "strong_intra_smoothing_enabled_flag",
         lambda s: s.strong_intra_smoothing_enabled_flag),
        ("pcm", "PCM 编码", "pcm_enabled_flag", lambda s: s.pcm_enabled_flag),
        ("temporal_mvp", "时域运动矢量预测 (TMVP)",
         "sps_temporal_mvp_enabled_flag", lambda s: s.sps_temporal_mvp_enabled_flag),
        ("sps_scaling_list", "序列级自定义缩放列表",
         "scaling_list_enabled_flag", lambda s: s.scaling_list_enabled_flag),
        ("long_term_ref", "长期参考图像",
         "long_term_ref_pics_present_flag",
         lambda s: s.long_term_ref_pics_present_flag),
    ):
        out.append(
            build_tool(
                tool_id, name_zh, element,
                ToolCategory.FILTER if tool_id == "sao" else (
                    ToolCategory.TRANSFORM if "scaling" in tool_id else
                    ToolCategory.REFERENCE if "ref" in tool_id or "mvp" in tool_id
                    else ToolCategory.PREDICTION
                ),
                _sps_obs(sps_items, element, lambda s, g=getter: flag_state(g(s))),
                enabled_when="是",
            )
        )

    out.append(
        build_tool(
            "st_rps_count",
            "短期参考图像集数",
            "num_short_term_ref_pic_sets",
            ToolCategory.REFERENCE,
            _sps_obs(
                sps_items, "num_short_term_ref_pic_sets",
                lambda s: str(s.num_short_term_ref_pic_sets),
            ),
        )
    )
    return out


# ------------------------------------------------------------ PPS 工具


def _pps_tools(pps_items) -> list[CodingToolReport | None]:
    out: list[CodingToolReport | None] = []
    if not pps_items:
        return out

    # 布尔开关类
    for tool_id, name_zh, element, getter, category in (
        ("transform_skip", "变换跳过", "transform_skip_enabled_flag",
         lambda p: p.transform_skip_enabled_flag, ToolCategory.TRANSFORM),
        ("sign_data_hiding", "符号数据隐藏", "sign_data_hiding_enabled_flag",
         lambda p: p.sign_data_hiding_enabled_flag, ToolCategory.ENTROPY),
        ("cu_qp_delta", "CU 级 QP 调整", "cu_qp_delta_enabled_flag",
         lambda p: p.cu_qp_delta_enabled_flag, ToolCategory.TRANSFORM),
        ("transquant_bypass", "变换量化旁路", "transquant_bypass_enabled_flag",
         lambda p: p.transquant_bypass_enabled_flag, ToolCategory.TRANSFORM),
        ("constrained_intra_pred", "约束帧内预测", "constrained_intra_pred_flag",
         lambda p: p.constrained_intra_pred_flag, ToolCategory.PREDICTION),
        ("weighted_pred_p", "加权预测 (P slice)", "weighted_pred_flag",
         lambda p: p.weighted_pred_flag, ToolCategory.PREDICTION),
        ("weighted_bipred", "加权双向预测 (B slice)", "weighted_bipred_flag",
         lambda p: p.weighted_bipred_flag, ToolCategory.PREDICTION),
        ("cabac_init_present", "CABAC 初始化可选", "cabac_init_present_flag",
         lambda p: p.cabac_init_present_flag, ToolCategory.ENTROPY),
        ("lists_modification", "参考列表修改", "lists_modification_present_flag",
         lambda p: p.lists_modification_present_flag, ToolCategory.REFERENCE),
        ("dependent_slice", "依赖 Slice Segment",
         "dependent_slice_segments_enabled_flag",
         lambda p: p.dependent_slice_segments_enabled_flag, ToolCategory.PROFILE),
        ("pps_scaling_list", "图像级自定义缩放矩阵",
         "pps_scaling_list_data_present_flag",
         lambda p: p.pps_scaling_list_data_present_flag, ToolCategory.TRANSFORM),
        ("deblocking_control", "去块滤波参数可控",
         "deblocking_filter_control_present_flag",
         lambda p: p.deblocking_filter_control_present_flag, ToolCategory.FILTER),
    ):
        out.append(
            build_tool(
                tool_id, name_zh, element, category,
                _pps_obs(pps_items, element, lambda p, g=getter: flag_state(g(p))),
                enabled_when="是",
            )
        )

    # 分块结构（HEVC 特有：tile 与 WPP，H.264 只有 slice group）
    out.append(
        build_tool(
            "partition_mode",
            "分块结构",
            "tiles_enabled_flag / entropy_coding_sync_enabled_flag",
            ToolCategory.PROFILE,
            [
                Observation(
                    value_display=p.partition_mode_zh,
                    scope=f"PPS id={k[0]} v{k[1]}",
                    evidence=evidence_from(
                        p.root, "tiles_enabled_flag", p.tiles_enabled_flag,
                        structure="pps", ps_id=k[0], ps_version=k[1],
                    ),
                )
                for k, p in pps_items
            ],
        )
    )

    # 数值类
    for tool_id, name_zh, element, getter, category in (
        ("init_qp", "初始 QP", "init_qp_minus26",
         lambda p: str(p.init_qp), ToolCategory.TRANSFORM),
        ("cb_qp_offset", "Cb QP 偏移", "pps_cb_qp_offset",
         lambda p: str(p.pps_cb_qp_offset), ToolCategory.CHROMA),
        ("cr_qp_offset", "Cr QP 偏移", "pps_cr_qp_offset",
         lambda p: str(p.pps_cr_qp_offset), ToolCategory.CHROMA),
        ("num_ref_idx_default", "默认参考索引数 (L0/L1)",
         "num_ref_idx_l0_default_active_minus1",
         lambda p: f"{p.num_ref_idx_l0_default_active}/{p.num_ref_idx_l1_default_active}",
         ToolCategory.REFERENCE),
        ("parallel_merge_level", "并行 Merge 层级",
         "log2_parallel_merge_level_minus2",
         lambda p: str(p.log2_parallel_merge_level), ToolCategory.PREDICTION),
    ):
        out.append(
            build_tool(
                tool_id, name_zh, element, category,
                _pps_obs(pps_items, element, getter),
            )
        )

    # CU QP delta 深度只在启用时有意义
    if any(p.cu_qp_delta_enabled_flag for _, p in pps_items):
        out.append(
            build_tool(
                "cu_qp_delta_depth", "CU QP 调整深度", "diff_cu_qp_delta_depth",
                ToolCategory.TRANSFORM,
                _pps_obs(
                    pps_items, "diff_cu_qp_delta_depth",
                    lambda p: str(p.diff_cu_qp_delta_depth),
                ),
            )
        )
    return out


# ---------------------------------------------------------- slice 工具


def _slice_tools(result) -> list[CodingToolReport | None]:
    """从 slice header 观测的工具 —— 这些可能逐帧变化（FR-016）。"""
    out: list[CodingToolReport | None] = []
    slices = getattr(result, "slices", None) or []
    if not slices:
        return out

    def collect(element: str, getter, *, only_inter: bool = False):
        obs: list[Observation] = []
        counts: dict[str, int] = {}
        for s in slices:
            header = s.header
            if only_inter and header.frame_type.value == "I":
                continue
            value = getter(header)
            if value is None:
                continue
            counts[value] = counts.get(value, 0) + 1
            obs.append(
                Observation(
                    value_display=value,
                    scope=f"{header.frame_type.value} slice (NAL #{s.nal_index})",
                    evidence=evidence_from(
                        header.root, element, header.root.get_int(element),
                        structure="slice_header",
                    ),
                )
            )
        return dedup_observations(obs), counts

    # SAO 在 slice 级可分亮度/色度独立开关（HEVC 特有）
    obs, counts = collect(
        "slice_sao_luma_flag", lambda h: flag_state(h.slice_sao_luma_flag)
    )
    out.append(
        build_tool(
            "sao_luma_slice", "SAO 亮度 (slice 级)", "slice_sao_luma_flag",
            ToolCategory.FILTER, obs, enabled_when="是", frame_counts=counts,
        )
    )
    obs, counts = collect(
        "slice_sao_chroma_flag", lambda h: flag_state(h.slice_sao_chroma_flag)
    )
    out.append(
        build_tool(
            "sao_chroma_slice", "SAO 色度 (slice 级)", "slice_sao_chroma_flag",
            ToolCategory.FILTER, obs, enabled_when="是", frame_counts=counts,
        )
    )

    obs, counts = collect(
        "slice_temporal_mvp_enabled_flag",
        lambda h: flag_state(h.slice_temporal_mvp_enabled_flag),
        only_inter=True,
    )
    out.append(
        build_tool(
            "temporal_mvp_slice", "时域 MVP (slice 级)",
            "slice_temporal_mvp_enabled_flag",
            ToolCategory.PREDICTION, obs, enabled_when="是", frame_counts=counts,
        )
    )

    obs, counts = collect(
        "five_minus_max_num_merge_cand",
        lambda h: (
            None if h.five_minus_max_num_merge_cand is None
            else str(5 - h.five_minus_max_num_merge_cand)
        ),
        only_inter=True,
    )
    out.append(
        build_tool(
            "max_merge_cand", "Merge 候选数", "five_minus_max_num_merge_cand",
            ToolCategory.PREDICTION, obs, frame_counts=counts,
        )
    )

    obs, counts = collect(
        "slice_deblocking_filter_disabled_flag",
        lambda h: "禁用" if h.deblocking_filter_disabled_flag else "启用",
    )
    out.append(
        build_tool(
            "deblocking_filter", "去块滤波",
            "slice_deblocking_filter_disabled_flag",
            ToolCategory.FILTER, obs, enabled_when="启用", frame_counts=counts,
        )
    )

    obs, counts = collect(
        "collocated_from_l0_flag",
        lambda h: (
            None if h.collocated_from_l0_flag is None
            else ("L0" if h.collocated_from_l0_flag else "L1")
        ),
        only_inter=True,
    )
    out.append(
        build_tool(
            "collocated_list", "并置图像列表", "collocated_from_l0_flag",
            ToolCategory.REFERENCE, obs, frame_counts=counts,
        )
    )

    obs, counts = collect(
        "num_entry_point_offsets",
        lambda h: str(h.num_entry_point_offsets),
    )
    out.append(
        build_tool(
            "entry_points", "并行入口点数", "num_entry_point_offsets",
            ToolCategory.PROFILE, obs, frame_counts=counts,
        )
    )
    return out
