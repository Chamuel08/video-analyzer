"""AV1 语法层验证（v0.3 P2/P3、SC-301/302）。

这组测试是对 `syntax/av1/` 的首次真实码流验证 —— 该目录的代码先前
一行都没跑过测试。

基准来源：
* OBU 切分与 payload 长度 —— `ffmpeg -bsf:v trace_headers` 的输出
* 分辨率、profile —— 编码时的已知参数
* 工具开关 —— 成对的对照流（SC-302）
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.needs_ffmpeg

from video_analyzer.syntax.av1 import obu_scanner  # noqa: E402
from video_analyzer.syntax.av1.parser import parse_stream  # noqa: E402


# ============================================ OBU 切分（SC-301 基础）


def test_scan_obus_matches_ffmpeg_on_first_obus(fixture_path):
    """OBU 类型、偏移、payload 长度须与 ffmpeg 一致。

    ffmpeg 在探测阶段报 extradata 里的前若干 OBU，
    对 av1_basic 是 type2/payload0、type1/payload11、type6/payload3742。
    这三项是外部基准，不是自证。
    """
    data = fixture_path("av1_basic.obu").read_bytes()
    obus = obu_scanner.scan_obus(data)

    truth = _ffmpeg_obu_report(fixture_path("av1_basic.obu"))
    assert truth, "取不到 ffmpeg 基准，无法验证"

    ours = [(o.obu_type, len(o.payload(data))) for o in obus[: len(truth)]]
    assert ours == truth, f"与 ffmpeg 不一致：我们 {ours}，ffmpeg {truth}"


def test_scan_obus_covers_whole_stream_without_gaps(fixture_path):
    """切分必须无缝覆盖整条流 —— 有洞说明漏了 OBU 或长度算错。"""
    data = fixture_path("av1_basic.obu").read_bytes()
    obus = obu_scanner.scan_obus(data)
    assert obus

    pos = 0
    for o in obus:
        assert o.offset == pos, f"OBU {o.index} 偏移 {o.offset}，期望 {pos}"
        pos = o.offset + o.total_size
    assert pos == len(data), f"切分止于 {pos}，流长 {len(data)}"


def test_temporal_delimiters_appear_once_per_frame(fixture_path):
    """每个时间单元一个 temporal delimiter —— 30 帧应有 30 个。"""
    data = fixture_path("av1_basic.obu").read_bytes()
    obus = obu_scanner.scan_obus(data)
    tds = [o for o in obus if o.obu_type == obu_scanner.OBU_TEMPORAL_DELIMITER]
    assert len(tds) == 30, f"30 帧流有 {len(tds)} 个时间分隔符"


# ============================================ 序列头


def test_sequence_header_resolution_and_profile(fixture_path):
    """分辨率与 profile 须与编码参数一致（320x240、profile 0）。"""
    result = parse_stream(fixture_path("av1_basic.obu").read_bytes())
    assert result.sequence_headers, "未解析出序列头"
    sh = result.sequence_headers[0]
    assert (sh.width, sh.height) == (320, 240)
    assert sh.seq_profile == 0, "8bit 4:2:0 应为 profile 0"


def test_ivf_input_is_not_silently_empty(fixture_path):
    """**已知缺口**：IVF 喂给 parse_stream 会静默返回空结果。

    实测 `av1_10bit.ivf` → 0 序列头、0 帧、**0 issue**。
    静默是这里最坏的行为：用户会以为流是空的，而非格式未被识别。

    根因：`adapters/libaom/ivf.py` 只有写方向（obu_stream_to_ivf），
    没有读方向；`demux/ivf.py`（plan 的 P1 列项）尚未实现。

    本测试断言「至少要报告问题」，而非断言能解析 —— 解析属于 P1 范围。
    修好 IVF 解封装后，应改为验证 bit_depth == 10。
    """
    data = fixture_path("av1_10bit.ivf").read_bytes()
    result = parse_stream(data)

    if result.sequence_headers:  # IVF 解封装已实现
        assert result.sequence_headers[0].bit_depth == 10
        return

    assert result.issues, (
        "IVF 输入解不出内容却未报任何问题 —— 静默的空结果会被误读为空流。"
        "应报告「输入是 IVF 容器，需先解封装」"
    )


def test_frame_count_separates_decoded_from_reshown(fixture_path):
    """时间单元数 = 解码帧 + 重显帧。

    这条流：30 个 Frame OBU（解码帧，与 ffprobe 的 nb_read_frames 一致）
    + 14 个 show_existing_frame 的 Frame Header（重显参考帧，不解码新数据）
    = 44 个时间单元。

    两者必须都算进 frames —— 重显帧是真实的显示帧，漏掉会让显示顺序
    与播放器不符（SC-304）。
    """
    result = parse_stream(fixture_path("av1_basic.obu").read_bytes())
    reshown = [f for f in result.frames if f.show_existing_frame]
    decoded = [f for f in result.frames if not f.show_existing_frame]

    assert len(decoded) == 30, f"解码帧应 30，得 {len(decoded)}"
    assert len(reshown) == 14, f"重显帧应 14，得 {len(reshown)}"
    assert len(result.frames) == 44


def test_reshown_frames_are_not_key_frames(fixture_path):
    """重显帧不得报为关键帧 —— 它不含新数据，不能作跳转入口。"""
    result = parse_stream(fixture_path("av1_basic.obu").read_bytes())
    for f in result.frames:
        if f.show_existing_frame:
            assert not f.is_key, "重显帧被误判为关键帧"
            assert f.frame_to_show_map_idx is not None, "未记录引用的参考槽位"
            assert 0 <= f.frame_to_show_map_idx <= 7


def test_clean_stream_has_no_issues(fixture_path):
    """正常流不应报任何问题 —— 误报会淹没真问题。"""
    result = parse_stream(fixture_path("av1_basic.obu").read_bytes())
    assert not result.issues, [getattr(i, "message_zh", i) for i in result.issues]


def test_first_frame_is_key_frame(fixture_path):
    from video_analyzer.syntax.av1.parser import KEY_FRAME

    result = parse_stream(fixture_path("av1_basic.obu").read_bytes())
    assert result.frames[0].frame_type_raw == KEY_FRAME


# ============================================ 跨容器一致性（P1）


@pytest.mark.parametrize(
    "name",
    ["av1_basic.obu", "av1_basic.ivf", "av1_basic.mp4",
     "av1_basic.webm", "av1_basic.mkv"],
)
def test_frame_count_consistent_across_containers(name, fixture_path, tmp_path):
    """同一码流经五种容器进来，帧数须一致。

    曾有缺陷：mp4/WebM 只解出 **1 帧**（应 44）。根因是帧只在遇到
    时间分隔符时结算，而 TD 在 AV1 里是可选的 —— mp4/WebM 封装通常
    剥离它（容器的样本边界已划分时间单元）。无 TD 时 30 个 Frame OBU
    反复覆盖同一个 pending_frame，最终只剩 1 帧。
    """
    from video_analyzer.core.session import AnalysisSession

    session = AnalysisSession.open(
        fixture_path(name), es_out=tmp_path / "es.obu"
    )
    session.build_index()
    assert session.frame_count == 44, (
        f"{name} 解出 {session.frame_count} 帧，应 44"
    )


# ============================================ 显示顺序（SC-304、P5）


def test_display_order_is_decode_order(fixture_path, tmp_path):
    """SC-304：AV1 的显示顺序 = 时间单元顺序。

    AV1 没有 POC 语法元素 —— 参考帧重排序由 `show_existing_frame` 显式
    表达，而非像 H.26x 那样靠 POC 排序。故显示顺序就是解码顺序，
    这不是退化实现，对 AV1 而言是正确答案。

    `display_order` 全为 None 才是缺陷（v0.3 早期状态），
    那会让 GUI 的「按显示顺序」开关失效。
    """
    from video_analyzer.core.session import AnalysisSession

    session = AnalysisSession.open(
        fixture_path("av1_basic.obu"), es_out=tmp_path / "es.obu"
    )
    session.build_index()
    entries = session.index.entries

    assert entries, "未建出索引"
    missing = [e.decode_order for e in entries if e.display_order is None]
    assert not missing, f"这些帧的显示顺序为 None：{missing[:5]}"
    assert all(e.display_order == e.decode_order for e in entries), (
        "AV1 的显示顺序应等于解码顺序"
    )


def test_key_frames_are_marked_as_irap(fixture_path, tmp_path):
    """关键帧须被识别为随机访问点。

    原先 `core/index_builder` 硬编码「H.264 看 nal_type==5」，
    AV1 的 nal_type 返回 OBU_FRAME(6)，导致关键帧永远判不出 IRAP
    （实测 is_idr 全为 False），跳转逻辑因此没有可用的入口点。
    判定已收进 `syntax/registry` 的 `is_irap`。
    """
    from video_analyzer.core.session import AnalysisSession

    session = AnalysisSession.open(
        fixture_path("av1_basic.obu"), es_out=tmp_path / "es.obu"
    )
    session.build_index()
    irap = [e.decode_order for e in session.index.entries if e.is_idr]

    assert irap, "未识别出任何随机访问点"
    assert irap[0] == 0, f"首帧应是关键帧，实际 IRAP 位于 {irap}"


# ============================================ 工具识别（SC-302）


@pytest.mark.parametrize(
    ("tool_id", "on_fixture", "off_fixture"),
    [
        ("cdef", "av1_cdef_on.ivf", "av1_cdef_off.ivf"),
        ("loop_restoration", "av1_restoration_on.ivf",
         "av1_restoration_off.ivf"),
        ("film_grain", "av1_film_grain.ivf", "av1_basic.ivf"),
        ("superres", "av1_superres_on.ivf", "av1_basic.ivf"),
    ],
)
def test_tool_discrimination(tool_id, on_fixture, off_fixture,
                            fixture_path, tmp_path):
    """SC-302：成对对照流须被正确区分。

    这是工具识别的实质检验 —— 只要能区分开/关，就说明读的是真实语法
    元素而非猜测。

    对照流只用**实测能改变序列头**的开关。SVT-AV1 会忽略许多
    `enable-*` 参数（intra-edge-filter / warped-motion / order-hint /
    ref-frame-mvs 等在 preset 8/4/2 下实测均无效），
    用它们造的「对照流」两侧序列头相同，测不出任何东西。
    """
    on = _tool_states(on_fixture, fixture_path, tmp_path)
    off = _tool_states(off_fixture, fixture_path, tmp_path)
    assert on.get(tool_id) == "enabled", f"{on_fixture} 应报 {tool_id} 启用"
    assert off.get(tool_id) == "disabled", f"{off_fixture} 应报 {tool_id} 禁用"


def test_bit_depth_discrimination(fixture_path, tmp_path):
    """第 5 组：8bit vs 10bit —— 位深是 not_applicable 态，比开关值。"""
    from video_analyzer.syntax.av1.tools import analyze_tools

    def _depth(name: str) -> str:
        data = _to_obu(fixture_path(name), tmp_path)
        tools = {t.tool_id: t for t in analyze_tools(parse_stream(data)).tools}
        return tools["bit_depth"].value_display

    assert _depth("av1_basic.ivf") == "8 bit"
    assert _depth("av1_10bit.ivf") == "10 bit"


def test_varies_reported_on_resolution_change(fixture_path):
    """第 6 组：流中途换分辨率须报 varies 并列出各取值（FR-016）。

    fixture 是两段不同尺寸的 OBU 流拼接，含两个不同的序列头。
    只报第一个序列头的值会掩盖切换，是分析工具的实质错误。
    """
    from video_analyzer.syntax.av1.tools import analyze_tools

    result = parse_stream(fixture_path("av1_res_change.obu").read_bytes())
    assert len(result.sequence_headers) == 2, "fixture 应含两个序列头"

    tools = {t.tool_id: t for t in analyze_tools(result).tools}
    size_tool = tools["sequence_frame_size"]
    assert size_tool.state.value == "varies", (
        f"分辨率切换应报 varies，实为 {size_tool.state.value}"
    )
    shown = {v.value_display for v in size_tool.variations}
    assert shown == {"320x240", "160x120"}, f"取值列表不全：{shown}"


def test_tools_cover_av1_specific_features(fixture_path, tmp_path):
    """AV1 特有工具须在清单里 —— 缺了说明识别不完整。"""
    states = _tool_states("av1_basic.ivf", fixture_path, tmp_path)
    for tool_id in (
        "cdef", "loop_restoration", "superres", "film_grain",
        "superblock_size", "warped_motion", "order_hint",
        "screen_content_tools",
    ):
        assert tool_id in states, f"缺 AV1 特有工具 {tool_id}"


def test_tool_value_display_matches_tool_name(fixture_path, tmp_path):
    """工具名与其展示值须语义一致。

    曾有 `sequence_header_count`（「序列头数量」）展示 "320x240" ——
    名字说数量、内容是尺寸。这类错配会直接误导读码流的人。
    """
    from video_analyzer.syntax.av1.tools import analyze_tools

    data = _to_obu(fixture_path("av1_basic.ivf"), tmp_path)
    tools = {t.tool_id: t for t in analyze_tools(parse_stream(data)).tools}

    size_tool = tools.get("sequence_frame_size")
    assert size_tool is not None, "帧尺寸工具应存在"
    assert "x" in size_tool.value_display, (
        f"帧尺寸应形如 320x240，实为 {size_tool.value_display!r}"
    )
    assert "数量" not in size_tool.name_zh, "名字不得与内容错配"


def test_every_tool_carries_evidence(fixture_path, tmp_path):
    """每项工具都须有语法元素证据（章程 I.1：不猜）。"""
    from video_analyzer.syntax.av1.tools import analyze_tools

    data = _to_obu(fixture_path("av1_basic.ivf"), tmp_path)
    for tool in analyze_tools(parse_stream(data)).tools:
        assert tool.evidence, f"{tool.tool_id} 无证据支撑"


# ============================================ 坏流不崩溃（章程 I.2）


@pytest.mark.parametrize(
    "name",
    ["av1_corrupt_truncated.obu", "av1_corrupt_bitflip.obu",
     "av1_corrupt_no_seqhdr.obu"],
)
def test_corrupt_stream_does_not_crash(name, fixture_path):
    """坏流须报问题而非抛异常。

    fixture 用**裸 OBU** 而非 IVF —— parse_stream 见 IVF 签名会直接
    拒收，那样只测到容器拦截，压不到坏 OBU 的解析路径。
    """
    data = fixture_path(name).read_bytes()
    result = parse_stream(data)  # 不得抛
    assert result is not None


def test_truncated_stream_reports_issue_and_keeps_good_frames(fixture_path):
    """截断流：已完整的帧仍须可用，尾部残缺须报告（章程 I.2）。

    实测 60% 截断 → 解出 16 帧 + 1 个问题，而非整条流作废。
    """
    result = parse_stream(fixture_path("av1_corrupt_truncated.obu").read_bytes())
    assert result.frames, "截断不应让已完整的帧全部丢失"
    assert result.issues, "尾部截断须报告"


def test_bitflip_stream_still_parses(fixture_path):
    """位翻转在帧数据里 —— 序列头完好，故帧结构仍应解出。"""
    result = parse_stream(fixture_path("av1_corrupt_bitflip.obu").read_bytes())
    assert result.sequence_headers, "序列头未被翻位，应仍可解"


def test_missing_sequence_header_is_reported(fixture_path):
    """无序列头的流须明确报缺参数集，而不是静默产出空结果。

    fixture 剔除了全部序列头（30 帧流中途会重复一个，只截头部不够）。
    """
    data = fixture_path("av1_corrupt_no_seqhdr.obu").read_bytes()
    result = parse_stream(data)
    assert not result.sequence_headers, "fixture 应无任何序列头"
    assert result.issues, "缺序列头却未报告任何问题"
    assert not result.frames, "无序列头时不应产出帧 —— 帧类型无从确定"


def test_empty_input_is_handled(fixture_path):
    result = parse_stream(b"")
    assert result is not None
    assert not result.frames


def test_truncated_obu_header_is_handled():
    """只有半个 OBU 头 —— 不得越界读。"""
    assert parse_stream(b"\x12") is not None


# ============================================ 辅助


def _to_obu(ivf_path: Path, tmp_path: Path) -> bytes:
    """IVF → 裸 OBU。

    parse_stream 只接受裸 OBU（见 test_ivf_input_is_not_silently_empty），
    而 SVT-AV1 直接产出的是 IVF，故对照流须先转换。
    """
    out = tmp_path / (ivf_path.stem + ".obu")
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-i", str(ivf_path), "-c:v", "copy", "-f", "obu", str(out)],
        check=True, capture_output=True,
    )
    return out.read_bytes()


def _tool_states(ivf_name: str, fixture_path, tmp_path) -> dict[str, str]:
    from video_analyzer.syntax.av1.tools import analyze_tools

    data = _to_obu(fixture_path(ivf_name), tmp_path)
    result = parse_stream(data)
    return {t.tool_id: t.state.value for t in analyze_tools(result).tools}


def _ffmpeg_obu_report(path: Path) -> list[tuple[int, int]]:
    """取 ffmpeg 报的 (obu_type, payload_size) 列表作为外部基准。"""
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "debug", "-i", str(path),
         "-c:v", "copy", "-bsf:v", "trace_headers", "-f", "null", "-"],
        capture_output=True, text=True, check=False,
    )
    out: list[tuple[int, int]] = []
    for line in proc.stderr.splitlines():
        if "obu_type:" not in line or "payload size:" not in line:
            continue
        try:
            t = int(line.split("obu_type:")[1].split(",")[0])
            size = int(line.split("payload size:")[1].strip())
        except (IndexError, ValueError):
            continue
        out.append((t, size))
    return out
