"""AV1 编码工具识别（v0.3、对应 v0.1 的 FR-014）。

AV1 的工具开关**几乎全在序列头** —— 与 H.264 分散在 SPS/PPS、
HEVC 分散在 VPS/SPS/PPS 不同。这让工具识别比前两个标准简单：
一个序列头就够，不需要跨参数集聚合。

复用 `syntax/tools_common` 的判定逻辑（FR-016 只有一处实现）。
"""

from __future__ import annotations

from video_analyzer.models.enums import ToolCategory
from video_analyzer.models.tools import CodingToolReport, CodingToolSet
from video_analyzer.syntax.av1.sequence_header import (
    SELECT_INTEGER_MV,
    SELECT_SCREEN_CONTENT_TOOLS,
    SequenceHeader,
)
from video_analyzer.syntax.tools_common import (
    Observation,
    build_tool,
    evidence_from,
    flag_state,
)

# (tool_id, 中文名, 语法元素, 取值函数, 类别)
_FLAG_TOOLS: tuple[tuple[str, str, str, str, ToolCategory], ...] = (
    # 帧内工具
    ("filter_intra", "滤波帧内预测", "enable_filter_intra",
     "enable_filter_intra", ToolCategory.PREDICTION),
    ("intra_edge_filter", "帧内边缘滤波", "enable_intra_edge_filter",
     "enable_intra_edge_filter", ToolCategory.PREDICTION),
    # 帧间工具
    ("interintra_compound", "帧内帧间复合预测", "enable_interintra_compound",
     "enable_interintra_compound", ToolCategory.PREDICTION),
    ("masked_compound", "掩码复合预测", "enable_masked_compound",
     "enable_masked_compound", ToolCategory.PREDICTION),
    ("warped_motion", "全局/局部形变运动", "enable_warped_motion",
     "enable_warped_motion", ToolCategory.PREDICTION),
    ("dual_filter", "双向插值滤波", "enable_dual_filter",
     "enable_dual_filter", ToolCategory.PREDICTION),
    ("jnt_comp", "联合复合预测", "enable_jnt_comp",
     "enable_jnt_comp", ToolCategory.PREDICTION),
    ("ref_frame_mvs", "参考帧运动矢量", "enable_ref_frame_mvs",
     "enable_ref_frame_mvs", ToolCategory.REFERENCE),
    ("order_hint", "帧顺序提示", "enable_order_hint",
     "enable_order_hint", ToolCategory.REFERENCE),
    # 环路与后处理
    ("cdef", "约束方向增强滤波 (CDEF)", "enable_cdef",
     "enable_cdef", ToolCategory.FILTER),
    ("loop_restoration", "环路恢复滤波", "enable_restoration",
     "enable_restoration", ToolCategory.FILTER),
    ("superres", "超分辨率", "enable_superres",
     "enable_superres", ToolCategory.TRANSFORM),
    ("film_grain", "胶片颗粒合成", "film_grain_params_present",
     "film_grain_params_present", ToolCategory.FILTER),
    # 其它
    ("still_picture", "静止图像模式", "still_picture",
     "still_picture", ToolCategory.PROFILE),
    ("frame_id_numbers", "帧 ID 编号", "frame_id_numbers_present_flag",
     "frame_id_numbers_present_flag", ToolCategory.REFERENCE),
)


def _obs(sh: SequenceHeader, element: str, display: str) -> list[Observation]:
    """单序列头的一次观测。

    AV1 通常整流只有一个序列头，故不像 H.264/HEVC 那样需要跨参数集聚合。
    多序列头（分辨率切换）时由 analyze_tools 的循环处理。
    """
    return [
        Observation(
            value_display=display,
            scope="序列头",
            evidence=evidence_from(
                sh.root, element, sh.root.get_int(element), structure="sps"
            ),
        )
    ]


def analyze_tools(result) -> CodingToolSet:
    """从 AV1 解析结果推导工具清单。"""
    headers = getattr(result, "sequence_headers", None) or []
    if not headers:
        return CodingToolSet(codec="av1", tools=())

    tools: list[CodingToolReport | None] = []
    for sh in headers[:1]:  # 多序列头场景由 _multi_header_tools 处理
        tools.extend(_sequence_tools(sh))
        tools.extend(_screen_content_tools(sh))
    if len(headers) > 1:
        tools.extend(_multi_header_notes(headers))
    return CodingToolSet(codec="av1", tools=tuple(t for t in tools if t))


def _sequence_tools(sh: SequenceHeader) -> list[CodingToolReport | None]:
    out: list[CodingToolReport | None] = []

    out.append(
        build_tool(
            "profile_level", "Profile / 操作点", "seq_profile",
            ToolCategory.PROFILE,
            _obs(sh, "seq_profile", f"{sh.profile_name}，{sh.operating_points_cnt} 个操作点"),
        )
    )
    out.append(
        build_tool(
            "chroma_format", "色度格式", "mono_chrome / subsampling_x / subsampling_y",
            ToolCategory.CHROMA,
            _obs(sh, "mono_chrome", sh.chroma_format),
        )
    )
    out.append(
        build_tool(
            "bit_depth", "位深", "high_bitdepth / twelve_bit",
            ToolCategory.CHROMA,
            _obs(sh, "high_bitdepth", f"{sh.bit_depth} bit"),
        )
    )
    # AV1 特有：超级块可 128x128（H.264 宏块固定 16，HEVC CTU 上限 64）
    out.append(
        build_tool(
            "superblock_size", "超级块尺寸", "use_128x128_superblock",
            ToolCategory.TRANSFORM,
            _obs(
                sh, "use_128x128_superblock",
                f"{sh.superblock_size}x{sh.superblock_size}",
            ),
        )
    )
    out.append(
        build_tool(
            "frame_size", "最大帧尺寸", "max_frame_width_minus_1 / max_frame_height_minus_1",
            ToolCategory.PROFILE,
            _obs(sh, "max_frame_width_minus_1", f"{sh.width}x{sh.height}"),
        )
    )

    for tool_id, name_zh, element, attr, category in _FLAG_TOOLS:
        out.append(
            build_tool(
                tool_id, name_zh, element, category,
                _obs(sh, element, flag_state(getattr(sh, attr))),
                enabled_when="是",
            )
        )
    return out


def _screen_content_tools(sh: SequenceHeader) -> list[CodingToolReport | None]:
    """屏幕内容工具与整数 MV。

    这两个是三态而非布尔：0=禁用 1=启用 2=逐帧自选（SELECT_*）。
    如实反映三态而非压成布尔（章程 I）。
    """
    sct_display = {
        0: "禁用",
        1: "全帧启用",
        SELECT_SCREEN_CONTENT_TOOLS: "逐帧自选",
    }.get(sh.seq_force_screen_content_tools, f"未知 ({sh.seq_force_screen_content_tools})")
    imv_display = {
        0: "禁用",
        1: "全帧启用",
        SELECT_INTEGER_MV: "逐帧自选",
    }.get(sh.seq_force_integer_mv, f"未知 ({sh.seq_force_integer_mv})")

    return [
        build_tool(
            "screen_content_tools", "屏幕内容工具 (Palette/IntraBC)",
            "seq_force_screen_content_tools", ToolCategory.PREDICTION,
            _obs(sh, "seq_force_screen_content_tools", sct_display),
        ),
        build_tool(
            "integer_mv", "整数精度运动矢量", "seq_force_integer_mv",
            ToolCategory.PREDICTION,
            _obs(sh, "seq_force_integer_mv", imv_display),
        ),
        build_tool(
            "order_hint_bits", "顺序提示位宽", "order_hint_bits_minus_1",
            ToolCategory.REFERENCE,
            _obs(
                sh, "order_hint_bits_minus_1",
                f"{sh.order_hint_bits} bit" if sh.order_hint_bits else "不适用",
            ),
        ),
    ]


def _multi_header_notes(headers) -> list[CodingToolReport | None]:
    """逐序列头的帧尺寸 —— 用于发现流中途的分辨率切换。

    AV1 允许流中途更换序列头。各序列头的尺寸不同即报 varies（FR-016），
    相同则为单一取值。

    工具名必须与 value_display 的内容一致：这里报的是**尺寸**，
    不是序列头个数。原名 "sequence_header_count" 与内容不符
    （显示 "320x240" 却叫「序列头数量」），已改。
    """
    obs = []
    for i, sh in enumerate(headers):
        obs.append(
            Observation(
                value_display=f"{sh.width}x{sh.height}",
                scope=f"序列头 #{i}",
                evidence=evidence_from(
                    sh.root, "max_frame_width_minus_1",
                    sh.root.get_int("max_frame_width_minus_1"), structure="sps",
                ),
            )
        )
    return [
        build_tool(
            "sequence_frame_size", "各序列头的帧尺寸",
            "sequence_header_obu", ToolCategory.PROFILE,
            obs,
        )
    ]
