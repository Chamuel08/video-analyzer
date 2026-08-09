"""跨层共用的枚举。定义见 specs/001-avc-core-mvp/data-model.md。"""

from __future__ import annotations

from enum import Enum


class SourceKind(str, Enum):
    """数据来源标识（章程 I.2 强制：呈现给用户的每个数值都要能追溯来源）。"""

    INTERNAL = "internal"
    FFMPEG_PROBE = "ffmpeg_probe"
    FFMPEG_DECODE = "ffmpeg_decode"
    VTM_TRACE = "vtm_trace"
    HM_STATS = "hm_stats"
    LIBDE265 = "libde265"
    LIBAOM_INSPECT = "libaom_inspect"
    DERIVED = "derived"


class AvailabilityState(str, Enum):
    """数据可用性（章程 I.1：不可得必须显式标记，不得填默认值）。"""

    AVAILABLE = "available"
    UNAVAILABLE_UNSUPPORTED = "unavailable_unsupported"
    UNAVAILABLE_TOOL_MISSING = "unavailable_tool_missing"
    UNAVAILABLE_DECODE_FAILED = "unavailable_decode_failed"
    UNAVAILABLE_NOT_LOADED = "unavailable_not_loaded"

    @property
    def ok(self) -> bool:
        return self is AvailabilityState.AVAILABLE


class ParseState(str, Enum):
    PARSED = "parsed"
    PARTIAL = "partial"
    FAILED = "failed"
    SKIPPED_UNKNOWN = "skipped_unknown"


class NalType(int, Enum):
    """H.264 nal_unit_type（ITU-T H.264 表 7-1）。"""

    UNSPECIFIED = 0
    SLICE_NON_IDR = 1
    SLICE_PARTITION_A = 2
    SLICE_PARTITION_B = 3
    SLICE_PARTITION_C = 4
    SLICE_IDR = 5
    SEI = 6
    SPS = 7
    PPS = 8
    AUD = 9
    END_OF_SEQUENCE = 10
    END_OF_STREAM = 11
    FILLER = 12
    SPS_EXT = 13
    PREFIX = 14
    SUBSET_SPS = 15
    DPS = 16
    SLICE_AUX = 19
    SLICE_EXT = 20
    SLICE_EXT_DEPTH = 21

    @classmethod
    def from_value(cls, value: int) -> "NalType":
        """未知取值归入 UNSPECIFIED —— 不抛异常（FR-011、章程 II.1）。"""
        try:
            return cls(value)
        except ValueError:
            return cls.UNSPECIFIED


NAL_TYPE_LABELS_ZH: dict[int, str] = {
    0: "未指定",
    1: "非 IDR 图像切片",
    2: "切片数据分区 A",
    3: "切片数据分区 B",
    4: "切片数据分区 C",
    5: "IDR 图像切片",
    6: "补充增强信息 (SEI)",
    7: "序列参数集 (SPS)",
    8: "图像参数集 (PPS)",
    9: "访问单元分隔符 (AUD)",
    10: "序列结束",
    11: "码流结束",
    12: "填充数据",
    13: "序列参数集扩展",
    14: "前缀 NAL 单元",
    15: "子集序列参数集",
    16: "深度参数集",
    19: "辅助编码图像切片",
    20: "编码切片扩展",
    21: "深度视图编码切片扩展",
}


def nal_type_label_zh(value: int) -> str:
    if value in NAL_TYPE_LABELS_ZH:
        return NAL_TYPE_LABELS_ZH[value]
    if 24 <= value <= 31:
        return f"未指定 ({value})"
    return f"保留 ({value})"


class FrameType(str, Enum):
    I = "I"
    P = "P"
    B = "B"
    SI = "SI"
    SP = "SP"
    UNKNOWN = "unknown"


class SliceType(int, Enum):
    """H.264 slice_type（表 7-6）。5–9 表示该帧所有 slice 同类型。"""

    P = 0
    B = 1
    I = 2
    SP = 3
    SI = 4
    P_ALL = 5
    B_ALL = 6
    I_ALL = 7
    SP_ALL = 8
    SI_ALL = 9

    @property
    def frame_type(self) -> FrameType:
        base = self.value % 5
        return (
            FrameType.P,
            FrameType.B,
            FrameType.I,
            FrameType.SP,
            FrameType.SI,
        )[base]


class MbType(str, Enum):
    """宏块类型分类（用于叠加着色，非标准原始 mb_type）。"""

    INTRA_4X4 = "intra_4x4"
    INTRA_8X8 = "intra_8x8"
    INTRA_16X16 = "intra_16x16"
    INTRA_PCM = "intra_pcm"
    INTER_16X16 = "inter_16x16"
    INTER_16X8 = "inter_16x8"
    INTER_8X16 = "inter_8x16"
    INTER_8X8 = "inter_8x8"
    INTER_SUB8X8 = "inter_sub8x8"
    SKIP = "skip"
    DIRECT = "direct"
    UNKNOWN = "unknown"

    @property
    def is_intra(self) -> bool:
        return self.value.startswith("intra_")


class OverlayKind(str, Enum):
    """叠加层类型（FR-027）。后续标准在此扩展。"""

    MB_TYPE = "mb_type"
    MB_PARTITION = "mb_partition"
    MOTION_VECTOR = "motion_vector"
    QP_HEATMAP = "qp_heatmap"
    SLICE_BOUNDARY = "slice_boundary"
    GEO_PARTITION = "geo_partition"
    """VVC 的 GPM 几何划分（v0.4 P7）。数据只在 VTM 的 _ALL 通道输出，
    故开启它会触发一次额外解码 —— 上层需提示等待。"""
    AFFINE_CONTROL = "affine_control"
    """VVC 的 Affine 控制点 MV（v0.4 P7）。"""


class Severity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class ToolState(str, Enum):
    ENABLED = "enabled"
    DISABLED = "disabled"
    VARIES = "varies"
    NOT_APPLICABLE = "not_applicable"
    UNKNOWN = "unknown"


class ToolCategory(str, Enum):
    PROFILE = "profile"
    ENTROPY = "entropy"
    TRANSFORM = "transform"
    PREDICTION = "prediction"
    FILTER = "filter"
    REFERENCE = "reference"
    CHROMA = "chroma"


class QpGranularity(str, Enum):
    """QP 数据的粒度。章程 I：禁止把 slice QP 伪装成块级。"""

    BLOCK = "block"
    SLICE = "slice"
    UNAVAILABLE = "unavailable"


class ContainerKind(str, Enum):
    MP4 = "mp4"
    MPEGTS = "mpegts"
    MATROSKA = "matroska"
    RAW_ANNEXB = "raw_annexb"
    IVF = "ivf"
    UNKNOWN = "unknown"
