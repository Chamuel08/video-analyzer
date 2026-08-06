"""Annex-B 与 AVCC 互转（T031、FR-003）。

MP4 里的 H.264 是 AVCC 格式：每个 NAL 前面是 2/4 字节长度前缀而非起始码，
且 SPS/PPS 放在 ``avcC`` extradata 里不在样本数据中。
分析器只吃 Annex-B，故须转换并把参数集前置。

自己实现而不全靠 ``h264_mp4toannexb``：抽取的 ES 是所有偏移量的基准
（章程 I.3），必须完全掌控字节布局。ffmpeg 的 bsf 用于交叉验证。
"""

from __future__ import annotations

from dataclasses import dataclass

START_CODE = b"\x00\x00\x00\x01"


@dataclass(frozen=True)
class AvcDecoderConfig:
    """``avcC`` box 内容（ISO/IEC 14496-15 §5.2.4.1）。"""

    configuration_version: int
    profile_idc: int
    profile_compatibility: int
    level_idc: int
    nal_length_size: int
    sps_list: tuple[bytes, ...]
    pps_list: tuple[bytes, ...]

    @property
    def parameter_sets_annexb(self) -> bytes:
        out = bytearray()
        for nal in (*self.sps_list, *self.pps_list):
            out += START_CODE + nal
        return bytes(out)


class AvccError(ValueError):
    """extradata 格式错误。"""


def parse_avcc(extradata: bytes) -> AvcDecoderConfig:
    """解析 avcC extradata。"""
    if len(extradata) < 7:
        raise AvccError(f"avcC 过短：{len(extradata)} 字节")
    if extradata[0] != 1:
        raise AvccError(f"configurationVersion 应为 1，实际 {extradata[0]}")

    nal_length_size = (extradata[4] & 0x03) + 1
    pos = 5

    num_sps = extradata[pos] & 0x1F
    pos += 1
    sps_list: list[bytes] = []
    for _ in range(num_sps):
        if pos + 2 > len(extradata):
            raise AvccError("SPS 长度字段越界")
        size = int.from_bytes(extradata[pos : pos + 2], "big")
        pos += 2
        if pos + size > len(extradata):
            raise AvccError("SPS 数据越界")
        sps_list.append(extradata[pos : pos + size])
        pos += size

    pps_list: list[bytes] = []
    if pos < len(extradata):
        num_pps = extradata[pos]
        pos += 1
        for _ in range(num_pps):
            if pos + 2 > len(extradata):
                raise AvccError("PPS 长度字段越界")
            size = int.from_bytes(extradata[pos : pos + 2], "big")
            pos += 2
            if pos + size > len(extradata):
                raise AvccError("PPS 数据越界")
            pps_list.append(extradata[pos : pos + size])
            pos += size

    return AvcDecoderConfig(
        configuration_version=extradata[0],
        profile_idc=extradata[1],
        profile_compatibility=extradata[2],
        level_idc=extradata[3],
        nal_length_size=nal_length_size,
        sps_list=tuple(sps_list),
        pps_list=tuple(pps_list),
    )


def avcc_sample_to_annexb(sample: bytes, nal_length_size: int) -> bytes:
    """把一个 AVCC 样本（长度前缀 NAL 序列）转为 Annex-B。"""
    out = bytearray()
    pos = 0
    n = len(sample)
    while pos + nal_length_size <= n:
        size = int.from_bytes(sample[pos : pos + nal_length_size], "big")
        pos += nal_length_size
        if size == 0:
            continue
        end = min(pos + size, n)
        out += START_CODE + sample[pos:end]
        pos = end
    return bytes(out)


def looks_like_annexb(data: bytes, *, probe_len: int = 4096) -> bool:
    """启发式判断是否已是 Annex-B（用于裸流探测）。"""
    head = data[:probe_len]
    return b"\x00\x00\x01" in head
