"""SEI 解析（T044、H.264 §7.3.2.3）。

**未知 payload 类型保留原始字节而非报错**（边界场景要求）——
SEI 类型很多且厂商自定义常见，把未识别的当错误会让正常流看起来有问题。
"""

from __future__ import annotations

from video_analyzer.models.syntax import SyntaxNode
from video_analyzer.syntax.bitreader import BitReader, extract_rbsp
from video_analyzer.syntax.tree import TreeBuilder

SEI_TYPE_NAMES_ZH: dict[int, str] = {
    0: "缓冲期 (buffering_period)",
    1: "图像时序 (pic_timing)",
    2: "全景扫描矩形 (pan_scan_rect)",
    3: "填充载荷 (filler_payload)",
    4: "注册用户数据 (user_data_registered_itu_t_t35)",
    5: "未注册用户数据 (user_data_unregistered)",
    6: "恢复点 (recovery_point)",
    7: "参考图像标记重复 (dec_ref_pic_marking_repetition)",
    8: "备用比特流 (spare_pic)",
    9: "场序 (scene_info)",
    10: "子序列信息 (sub_seq_info)",
    13: "全帧冻结 (full_frame_freeze)",
    16: "渐进细化开始 (progressive_refinement_segment_start)",
    19: "运动约束切片组 (motion_constrained_slice_group_set)",
    20: "帧内刷新点 (film_grain_characteristics)",
    22: "帧封装排列 (stereo_video_info)",
    45: "帧封装排列 (frame_packing_arrangement)",
    47: "显示方向 (display_orientation)",
    137: "母版显示颜色容量 (mastering_display_colour_volume)",
    144: "内容光级信息 (content_light_level_info)",
}


def sei_type_label_zh(payload_type: int) -> str:
    return SEI_TYPE_NAMES_ZH.get(payload_type, f"未识别类型 {payload_type}")


def _read_extended(tb: TreeBuilder, name: str) -> int:
    """SEI 的扩展整数编码：0xFF 累加直到非 0xFF（§7.3.2.3.1）。"""
    total = 0
    guard = 0
    while True:
        byte = tb.u(f"{name}_byte" if total == 0 else "ff_byte", 8)
        if byte != 0xFF:
            return total + byte
        total += 255
        guard += 1
        if guard > 64:  # 防御损坏码流
            return total


def parse_sei(rbsp_body: bytes, base_bit_offset: int) -> SyntaxNode:
    """解析 SEI NAL，可含多条消息。"""
    rbsp = extract_rbsp(rbsp_body)
    reader = BitReader(rbsp.data)
    tb = TreeBuilder(reader, rbsp, base_bit_offset)

    with tb.structure("sei_rbsp"):
        idx = 0
        while reader.more_rbsp_data():
            with tb.structure(f"sei_message[{idx}]"):
                payload_type = _read_extended_typed(tb, "last_payload_type")
                payload_size = _read_extended_typed(tb, "last_payload_size")
                tb.note("payload_type", payload_type)
                available = reader.remaining // 8
                size = min(payload_size, available)
                if size > 0:
                    tb.raw_bytes(f"sei_payload_data", size)
            idx += 1
            if idx > 256:  # 防御损坏码流
                break
        if reader.remaining > 0:
            try:
                tb.rbsp_trailing_bits()
            except Exception:
                pass
    return tb.root()


def _read_extended_typed(tb: TreeBuilder, base_name: str) -> int:
    """读扩展整数，元素名与 ffmpeg CBS 对齐（便于 SC-004 比对）。"""
    total = 0
    guard = 0
    while True:
        peek = tb.reader.peek_bits(8)
        if peek == 0xFF:
            tb.u("ff_byte", 8)
            total += 255
            guard += 1
            if guard > 64:
                return total
            continue
        total += tb.u(f"{base_name}_byte", 8)
        return total
