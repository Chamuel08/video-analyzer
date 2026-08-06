"""H.264 编码工具识别（T053/T054、FR-014–017）。

每个工具项都带 ``evidence``（语法元素名 + 取值 + 所在结构 + 比特偏移）——
用户能追问「你凭什么说这条流用了 CABAC」并得到答案（章程 I）。

跨参数集/跨帧取值不一致时报 ``varies`` 并列出各取值分布（FR-016），
**不能只显示其中一个**。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from video_analyzer.models.enums import SourceKind, ToolCategory, ToolState
from video_analyzer.models.tools import (
    CodingToolReport,
    CodingToolSet,
    ToolEvidence,
    ToolVariation,
)
from video_analyzer.syntax.h264.activation import ParameterSetStore
from video_analyzer.syntax.h264.parser import ParseResult
from video_analyzer.syntax.h264.pps import Pps
from video_analyzer.syntax.h264.sps import Sps

WEIGHTED_BIPRED_NAMES = {0: "无", 1: "显式", 2: "隐式"}
DEBLOCK_IDC_NAMES = {0: "全部启用", 1: "禁用", 2: "跨切片边界禁用"}


@dataclass
class _Observation:
    """某工具在某个参数集/slice 中的一次观测。"""

    value_display: str
    scope: str
    evidence: ToolEvidence


def _evidence_from_sps(
    sps: Sps, key: tuple[int, int], element: str, value
) -> ToolEvidence:
    node = sps.root.find(element)
    return ToolEvidence(
        element_name=element,
        element_value=value,
        structure="sps",
        ps_id=key[0],
        ps_version=key[1],
        bit_offset=node.bit_offset if node else None,
    )


def _evidence_from_pps(
    pps: Pps, key: tuple[int, int], element: str, value
) -> ToolEvidence:
    node = pps.root.find(element)
    return ToolEvidence(
        element_name=element,
        element_value=value,
        structure="pps",
        ps_id=key[0],
        ps_version=key[1],
        bit_offset=node.bit_offset if node else None,
    )


def _build(
    tool_id: str,
    name_zh: str,
    name_std: str,
    category: ToolCategory,
    observations: list[_Observation],
    *,
    enabled_when: str | None = None,
    frame_counts: dict[str, int] | None = None,
) -> CodingToolReport | None:
    """从观测列表构造工具项，自动判定 enabled/disabled/varies。"""
    if not observations:
        return None

    distinct = {o.value_display for o in observations}
    if len(distinct) > 1:
        # FR-016：取值不一致 → varies + 列出各取值
        by_value: dict[str, list[_Observation]] = {}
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
            source=SourceKind.INTERNAL,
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
        source=SourceKind.INTERNAL,
    )


def _flag_state(value: int) -> str:
    return "是" if value else "否"


def analyze_tools(result: ParseResult) -> CodingToolSet:
    """从解析结果推导工具清单（FR-014）。"""
    store = result.store
    tools: list[CodingToolReport] = []

    sps_items = sorted(store.sps_versions.items())
    pps_items = sorted(store.pps_versions.items())
    if not sps_items:
        return CodingToolSet(codec="h264", tools=())

    tools.extend(_sps_tools(sps_items))
    tools.extend(_pps_tools(pps_items))
    tools.extend(_slice_tools(result, store))

    return CodingToolSet(codec="h264", tools=tuple(t for t in tools if t))


def _sps_tools(sps_items) -> list[CodingToolReport]:
    out: list[CodingToolReport] = []

    def obs(element: str, fmt) -> list[_Observation]:
        return [
            _Observation(
                value_display=fmt(sps),
                scope=f"SPS id={key[0]} v{key[1]}",
                evidence=_evidence_from_sps(
                    sps, key, element, sps.root.get_int(element)
                ),
            )
            for key, sps in sps_items
        ]

    out.append(
        _build(
            "profile_level",
            "Profile / Level",
            "profile_idc / level_idc",
            ToolCategory.PROFILE,
            [
                _Observation(
                    value_display=f"{sps.profile_name} {sps.level_display}",
                    scope=f"SPS id={key[0]} v{key[1]}",
                    evidence=_evidence_from_sps(
                        sps, key, "profile_idc", sps.profile_idc
                    ),
                )
                for key, sps in sps_items
            ],
        )
    )
    out.append(
        _build(
            "chroma_format",
            "色度格式",
            "chroma_format_idc",
            ToolCategory.CHROMA,
            [
                _Observation(
                    value_display=sps.chroma_format_name,
                    scope=f"SPS id={key[0]} v{key[1]}",
                    evidence=_evidence_from_sps(
                        sps, key, "chroma_format_idc", sps.chroma_format_idc
                    ),
                )
                for key, sps in sps_items
            ],
        )
    )
    out.append(
        _build(
            "bit_depth",
            "位深",
            "bit_depth_luma_minus8 / bit_depth_chroma_minus8",
            ToolCategory.CHROMA,
            [
                _Observation(
                    value_display=f"{sps.bit_depth_luma}/{sps.bit_depth_chroma} bit",
                    scope=f"SPS id={key[0]} v{key[1]}",
                    evidence=_evidence_from_sps(
                        sps, key, "bit_depth_luma_minus8", sps.bit_depth_luma - 8
                    ),
                )
                for key, sps in sps_items
            ],
        )
    )
    out.append(
        _build(
            "poc_type",
            "图像顺序计数类型",
            "pic_order_cnt_type",
            ToolCategory.REFERENCE,
            obs("pic_order_cnt_type", lambda s: str(s.pic_order_cnt_type)),
        )
    )
    out.append(
        _build(
            "gaps_in_frame_num",
            "允许 frame_num 跳变",
            "gaps_in_frame_num_allowed_flag",
            ToolCategory.REFERENCE,
            obs(
                "gaps_in_frame_num_allowed_flag",
                lambda s: _flag_state(s.gaps_in_frame_num_value_allowed_flag),
            ),
            enabled_when="是",
        )
    )
    out.append(
        _build(
            "field_coding",
            "场编码模式",
            "frame_mbs_only_flag / mb_adaptive_frame_field_flag",
            ToolCategory.PREDICTION,
            [
                _Observation(
                    value_display=(
                        "仅帧编码"
                        if sps.frame_mbs_only_flag
                        else ("MBAFF" if sps.mb_adaptive_frame_field_flag else "PAFF")
                    ),
                    scope=f"SPS id={key[0]} v{key[1]}",
                    evidence=_evidence_from_sps(
                        sps, key, "frame_mbs_only_flag", sps.frame_mbs_only_flag
                    ),
                )
                for key, sps in sps_items
            ],
        )
    )
    out.append(
        _build(
            "direct_8x8_inference",
            "直接预测 8x8 推导",
            "direct_8x8_inference_flag",
            ToolCategory.PREDICTION,
            obs("direct_8x8_inference_flag", lambda s: _flag_state(s.direct_8x8_inference_flag)),
            enabled_when="是",
        )
    )
    out.append(
        _build(
            "seq_scaling_matrix",
            "序列级自定义缩放矩阵",
            "seq_scaling_matrix_present_flag",
            ToolCategory.TRANSFORM,
            obs(
                "seq_scaling_matrix_present_flag",
                lambda s: _flag_state(s.seq_scaling_matrix_present_flag),
            ),
            enabled_when="是",
        )
    )
    out.append(
        _build(
            "max_ref_frames",
            "最大参考帧数",
            "max_num_ref_frames",
            ToolCategory.REFERENCE,
            obs("max_num_ref_frames", lambda s: str(s.max_num_ref_frames)),
        )
    )
    return out


def _pps_tools(pps_items) -> list[CodingToolReport]:
    out: list[CodingToolReport] = []
    if not pps_items:
        return out

    def obs(element: str, fmt, *, skip_missing: bool = False) -> list[_Observation]:
        result = []
        for key, pps in pps_items:
            value = fmt(pps)
            if skip_missing and value is None:
                continue
            result.append(
                _Observation(
                    value_display=value,
                    scope=f"PPS id={key[0]} v{key[1]}",
                    evidence=_evidence_from_pps(
                        pps, key, element, pps.root.get_int(element)
                    ),
                )
            )
        return result

    out.append(
        _build(
            "entropy_coding",
            "熵编码模式",
            "entropy_coding_mode_flag",
            ToolCategory.ENTROPY,
            obs("entropy_coding_mode_flag", lambda p: p.entropy_coding_name),
            enabled_when="CABAC",
        )
    )

    # transform_8x8_mode_flag 可能**在码流中不存在**（Main/Baseline profile）。
    # 章程 I.1：字段缺失与值为 0 是两件事 —— 缺失时报 disabled 并说明依据是
    # profile 不支持，而不是报 unknown（那会让用户以为工具解析失败）。
    t8_obs = [
        _Observation(
            value_display=(
                "不适用（profile 不含该字段）"
                if pps.transform_8x8_mode_flag is None
                else _flag_state(pps.transform_8x8_mode_flag)
            ),
            scope=f"PPS id={key[0]} v{key[1]}",
            evidence=_evidence_from_pps(
                pps, key, "transform_8x8_mode_flag", pps.transform_8x8_mode_flag
            ),
        )
        for key, pps in pps_items
    ]
    t8_report = _build(
        "transform_8x8",
        "8x8 变换",
        "transform_8x8_mode_flag",
        ToolCategory.TRANSFORM,
        t8_obs,
        enabled_when="是",
    )
    if t8_report and t8_report.value_display.startswith("不适用"):
        t8_report = t8_report.model_copy(
            update={
                "state": ToolState.DISABLED,
                "notes_zh": "该 profile 的 PPS 不含此字段，故 8x8 变换必然未启用",
            }
        )
    out.append(t8_report)

    out.append(
        _build(
            "weighted_pred_p",
            "加权预测 (P slice)",
            "weighted_pred_flag",
            ToolCategory.PREDICTION,
            obs("weighted_pred_flag", lambda p: _flag_state(p.weighted_pred_flag)),
            enabled_when="是",
        )
    )
    out.append(
        _build(
            "weighted_bipred",
            "加权双向预测 (B slice)",
            "weighted_bipred_idc",
            ToolCategory.PREDICTION,
            obs(
                "weighted_bipred_idc",
                lambda p: WEIGHTED_BIPRED_NAMES.get(
                    p.weighted_bipred_idc, str(p.weighted_bipred_idc)
                ),
            ),
        )
    )
    out.append(
        _build(
            "constrained_intra_pred",
            "约束帧内预测",
            "constrained_intra_pred_flag",
            ToolCategory.PREDICTION,
            obs(
                "constrained_intra_pred_flag",
                lambda p: _flag_state(p.constrained_intra_pred_flag),
            ),
            enabled_when="是",
        )
    )
    out.append(
        _build(
            "deblocking_control",
            "去块滤波参数可控",
            "deblocking_filter_control_present_flag",
            ToolCategory.FILTER,
            obs(
                "deblocking_filter_control_present_flag",
                lambda p: _flag_state(p.deblocking_filter_control_present_flag),
            ),
            enabled_when="是",
        )
    )
    out.append(
        _build(
            "pic_init_qp",
            "初始 QP",
            "pic_init_qp_minus26",
            ToolCategory.TRANSFORM,
            obs("pic_init_qp_minus26", lambda p: str(p.pic_init_qp)),
        )
    )
    out.append(
        _build(
            "chroma_qp_offset",
            "色度 QP 偏移",
            "chroma_qp_index_offset",
            ToolCategory.CHROMA,
            obs("chroma_qp_index_offset", lambda p: str(p.chroma_qp_index_offset)),
        )
    )
    out.append(
        _build(
            "slice_groups",
            "切片组 (FMO)",
            "num_slice_groups_minus1",
            ToolCategory.PROFILE,
            obs("num_slice_groups_minus1", lambda p: str(p.num_slice_groups)),
        )
    )
    out.append(
        _build(
            "num_ref_idx_default",
            "默认参考索引数 (L0/L1)",
            "num_ref_idx_l0_default_active_minus1 / l1",
            ToolCategory.REFERENCE,
            obs(
                "num_ref_idx_l0_default_active_minus1",
                lambda p: f"{p.num_ref_idx_l0_default_active}/{p.num_ref_idx_l1_default_active}",
            ),
        )
    )
    return out


def _slice_tools(result: ParseResult, store: ParameterSetStore) -> list[CodingToolReport]:
    """从 slice header 推导的工具 —— 这些可能逐帧变化（FR-016）。"""
    out: list[CodingToolReport] = []
    if not result.slices:
        return out

    def slice_evidence(s, element: str, value) -> ToolEvidence:
        node = s.header.root.find(element)
        return ToolEvidence(
            element_name=element,
            element_value=value,
            structure="slice_header",
            bit_offset=node.bit_offset if node else None,
        )

    # 去块滤波：disable_deblocking_filter_idc 逐 slice 可变
    deblock_obs = []
    deblock_counts: Counter[str] = Counter()
    for s in result.slices:
        value = DEBLOCK_IDC_NAMES.get(
            s.header.disable_deblocking_filter_idc,
            str(s.header.disable_deblocking_filter_idc),
        )
        deblock_counts[value] += 1
        deblock_obs.append(
            _Observation(
                value_display=value,
                scope=f"slice (NAL #{s.nal_index})",
                evidence=slice_evidence(
                    s,
                    "disable_deblocking_filter_idc",
                    s.header.disable_deblocking_filter_idc,
                ),
            )
        )
    out.append(
        _build(
            "deblocking_filter",
            "去块滤波",
            "disable_deblocking_filter_idc",
            ToolCategory.FILTER,
            _dedup(deblock_obs),
            enabled_when="全部启用",
            frame_counts=dict(deblock_counts),
        )
    )

    # 直接预测模式（仅 B slice）
    direct_obs = []
    direct_counts: Counter[str] = Counter()
    for s in result.slices:
        flag = s.header.direct_spatial_mv_pred_flag
        if flag is None:
            continue
        value = "空域" if flag else "时域"
        direct_counts[value] += 1
        direct_obs.append(
            _Observation(
                value_display=value,
                scope=f"B slice (NAL #{s.nal_index})",
                evidence=slice_evidence(s, "direct_spatial_mv_pred_flag", flag),
            )
        )
    if direct_obs:
        out.append(
            _build(
                "direct_mv_pred",
                "直接预测模式",
                "direct_spatial_mv_pred_flag",
                ToolCategory.PREDICTION,
                _dedup(direct_obs),
                frame_counts=dict(direct_counts),
            )
        )

    # CABAC 初始化 idc
    cabac_obs = []
    for s in result.slices:
        idc = s.header.cabac_init_idc
        if idc is None:
            continue
        cabac_obs.append(
            _Observation(
                value_display=str(idc),
                scope=f"slice (NAL #{s.nal_index})",
                evidence=slice_evidence(s, "cabac_init_idc", idc),
            )
        )
    if cabac_obs:
        out.append(
            _build(
                "cabac_init_idc",
                "CABAC 初始化 idc",
                "cabac_init_idc",
                ToolCategory.ENTROPY,
                _dedup(cabac_obs),
            )
        )

    # 长期参考帧与 MMCO
    has_lt = any(s.header.has_long_term_reference for s in result.slices)
    lt_slice = next(
        (s for s in result.slices if s.header.has_long_term_reference), result.slices[0]
    )
    out.append(
        _build(
            "long_term_reference",
            "长期参考帧",
            "long_term_reference_flag / long_term_frame_idx",
            ToolCategory.REFERENCE,
            [
                _Observation(
                    value_display=_flag_state(has_lt),
                    scope="全流",
                    evidence=slice_evidence(
                        lt_slice, "dec_ref_pic_marking", int(has_lt)
                    ),
                )
            ],
            enabled_when="是",
        )
    )

    has_mmco = any(s.header.has_mmco for s in result.slices)
    mmco_slice = next((s for s in result.slices if s.header.has_mmco), result.slices[0])
    out.append(
        _build(
            "mmco",
            "参考帧管理操作 (MMCO)",
            "adaptive_ref_pic_marking_mode_flag",
            ToolCategory.REFERENCE,
            [
                _Observation(
                    value_display=_flag_state(has_mmco),
                    scope="全流",
                    evidence=slice_evidence(
                        mmco_slice, "adaptive_ref_pic_marking_mode_flag", int(has_mmco)
                    ),
                )
            ],
            enabled_when="是",
        )
    )

    has_rplm = any(s.header.has_ref_pic_list_modification for s in result.slices)
    rplm_slice = next(
        (s for s in result.slices if s.header.has_ref_pic_list_modification),
        result.slices[0],
    )
    out.append(
        _build(
            "ref_list_modification",
            "参考列表重排",
            "ref_pic_list_modification_flag_l0/l1",
            ToolCategory.REFERENCE,
            [
                _Observation(
                    value_display=_flag_state(has_rplm),
                    scope="全流",
                    evidence=slice_evidence(
                        rplm_slice, "ref_pic_list_modification_flag_l0", int(has_rplm)
                    ),
                )
            ],
            enabled_when="是",
        )
    )
    return out


def _dedup(observations: list[_Observation]) -> list[_Observation]:
    """同取值只保留首个观测 —— 否则 evidence 会有上千条重复项。"""
    seen: set[str] = set()
    out: list[_Observation] = []
    for o in observations:
        if o.value_display in seen:
            continue
        seen.add(o.value_display)
        out.append(o)
    return out
