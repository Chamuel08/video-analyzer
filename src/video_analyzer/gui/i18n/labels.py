"""中文文案与配色（T071、FR-045、章程 VIII）。

配色的唯一定义在 ``models/palette`` —— 本模块只做转发。
放 models 而非此处，是因为 ``export/`` 的 YUView CSV 导出也要用同一套配色，
而 export 不能 import gui（章程 V.1）。同源保证了同一份数据在
本工具与 YUView 里颜色一致，用户可交叉验证。
"""

from __future__ import annotations

from video_analyzer.models import palette
from video_analyzer.models.enums import Severity

# ------------------------------------------------------------ 窗口与菜单

APP_TITLE = "码流分析器"

MENU = {
    "file": "文件",
    "open": "打开…",
    "export_es": "导出 ES…",
    "export_json": "导出分析 JSON…",
    "export_csv": "导出逐块统计 CSV…",
    "export_png": "导出当前帧 PNG…",
    "quit": "退出",
    "view": "视图",
    "overlay": "叠加层",
    "help": "帮助",
    "about": "关于",
    "reset_layout": "重置布局",
    "display_order": "按显示顺序",
    "decode_order": "按解码顺序",
    "zoom_in": "放大",
    "zoom_out": "缩小",
    "zoom_fit": "适应窗口",
    "zoom_actual": "实际大小 (1:1)",
}

PANEL = {
    "thumbnails": "缩略图",
    "picture": "解码图",
    "syntax": "语法树",
    "tools": "编码工具",
    "stats": "统计",
    "blocks": "宏块详情",
    "issues": "问题",
}

# ------------------------------------------------------------ 状态栏

STATUS = {
    "frame": "帧",
    "poc": "POC",
    "type": "类型",
    "size": "大小",
    "qp": "QP",
    "slices": "切片",
    "idr": "IDR",
    "issues": "问题",
    "no_file": "未打开文件",
    "indexing": "索引中…",
    "decoding": "解码中…",
    "ready": "就绪",
    "cancelled": "已取消",
    "unavailable": "不可用",
    "light_mode": "轻量索引（POC/QP 不可用）",
}

# ---------------------------------------------- 配色（转发 models/palette）

# 配色的**唯一定义**在 models/palette —— export/ 与 core/ 也要用它，
# 不能放在 gui 层（章程 V.1）。此处只做转发，便于 GUI 代码就近取用。
FRAME_TYPE_COLORS = palette.FRAME_TYPE_COLORS
FRAME_TYPE_LABELS = palette.FRAME_TYPE_LABELS
MB_TYPE_COLORS = palette.MB_TYPE_COLORS
MB_TYPE_LABELS = palette.MB_TYPE_LABELS
MV_L0_COLOR = palette.MV_L0_COLOR
MV_L1_COLOR = palette.MV_L1_COLOR
SLICE_BOUNDARY_COLORS = palette.SLICE_BOUNDARY_COLORS
PARTITION_COLORS = palette.PARTITION_COLORS
OVERLAY_LABELS = palette.OVERLAY_LABELS

frame_type_color = palette.frame_type_color
mb_type_color = palette.mb_type_color
mb_type_label = palette.mb_type_label

SEVERITY_LABELS: dict[Severity, str] = {
    Severity.INFO: "提示",
    Severity.WARNING: "警告",
    Severity.ERROR: "错误",
    Severity.CRITICAL: "严重",
}

SEVERITY_COLORS: dict[Severity, tuple[int, int, int]] = {
    Severity.INFO: (120, 160, 200),
    Severity.WARNING: (220, 180, 60),
    Severity.ERROR: (220, 90, 70),
    Severity.CRITICAL: (180, 40, 40),
}

# ------------------------------------------------------------ 语法树

SYNTAX_TREE_HEADERS = ["语法元素", "值", "比特偏移", "长度", "描述符"]
TOOLS_TABLE_HEADERS = ["类别", "工具", "状态", "取值", "判定依据"]
ISSUES_TABLE_HEADERS = ["级别", "位置", "错误码", "说明"]
BLOCK_DETAIL_HEADERS = ["属性", "值"]

TOOL_CATEGORY_LABELS = {
    "profile": "档次",
    "entropy": "熵编码",
    "transform": "变换",
    "prediction": "预测",
    "filter": "滤波",
    "reference": "参考",
    "chroma": "色度",
}

# ------------------------------------------------------------ 提示与错误

MSG = {
    "open_failed": "无法打开文件",
    "no_video_track": "该文件不含可分析的视频轨道",
    "unsupported_codec": "暂不支持的编码格式（v0.1 仅支持 H.264）",
    "decode_failed": "该帧解码失败",
    "blocks_unavailable": "该帧逐块数据不可用",
    "tools_unavailable_light": "轻量索引模式下工具识别不可用",
    "no_ffmpeg": "未找到 ffmpeg，像素解码与逐块分析不可用；语法层分析正常",
    "capability_degraded": "部分能力不可用",
    "export_done": "导出完成",
    "export_failed": "导出失败",
}


def format_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1024 / 1024:.1f} MB"
