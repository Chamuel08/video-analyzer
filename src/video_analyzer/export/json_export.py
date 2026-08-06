"""流分析 JSON 导出（T108、FR-037、SC-008）。

产出符合 ``contracts/stream-analysis.v1.schema.json``。
**原子写出**（临时文件 + rename）—— 中断时不留半个 JSON。
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from video_analyzer.core.session import AnalysisSession
from video_analyzer.core.statistics import compute_statistics
from video_analyzer.models.enums import AvailabilityState

SCHEMA_VERSION = "1.0"


def build_report(session: AnalysisSession) -> dict:
    """构造分析报告（不落盘）。"""
    from video_analyzer import __version__ as version

    index = session.require_index()
    stats = compute_statistics(index, frame_rate=session.track.frame_rate)

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        "analyzer_version": version,
        "media_source": _media_source(session),
        "elementary_stream": _elementary_stream(session, index),
        "parameter_sets": _parameter_sets(index),
        "coding_tools": (
            session.tools().to_contract_dict()
            if not index.is_light
            else {"schema_version": SCHEMA_VERSION, "codec": session.track.codec, "tools": []}
        ),
        "frame_index": [_frame_entry(e) for e in index.entries],
        "statistics": _statistics(stats),
        "issues": [_issue(i) for i in index.issues],
        "capabilities": _capabilities(session, index),
    }


def write_report(session: AnalysisSession, out_path: Path) -> Path:
    """原子写出报告 JSON。"""
    report = build_report(session)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=out_path.parent, suffix=".json.tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        os.replace(tmp, out_path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return out_path


# ------------------------------------------------------------ 各节构造


def _media_source(session: AnalysisSession) -> dict:
    src = session.source
    return {
        "path": str(src.path),
        "container": src.container.value,
        "size_bytes": src.size_bytes,
        "duration_sec": src.duration_sec,
        "tracks": [
            {
                "index": t.index,
                "track_id": t.track_id,
                "codec": t.codec,
                "codec_type": t.codec_type,
                "width": t.width,
                "height": t.height,
                "frame_rate": str(t.frame_rate) if t.frame_rate else None,
                "profile": t.profile,
                "level": t.level,
                "pixel_format": t.pixel_format,
                "bit_depth": t.bit_depth,
                "nb_frames": t.nb_frames,
                "is_supported": t.is_supported,
            }
            for t in src.tracks
        ],
        "source": src.source.value,
    }


def _elementary_stream(session: AnalysisSession, index) -> dict:
    es = session.es
    ts = es.timestamps
    return {
        "codec": es.codec,
        "format": es.format,
        "size_bytes": es.size_bytes,
        "exported_path": str(es.data_path),
        "origin_track": es.origin_track,
        "nal_count": len(index.parse_result.nals) if index.parse_result else None,
        "au_count": index.frame_count,
        "timestamps": {
            "availability": ts.availability.value,
            "time_base": str(ts.time_base) if ts.time_base else None,
            "reason_zh": ts.reason_zh or None,
        },
    }


def _parameter_sets(index) -> list[dict]:
    """参数集摘要。完整语法树不进 JSON（体积），只导出元素平铺映射。"""
    if index.parse_result is None:
        return []
    store = index.parse_result.store
    out = []
    for (ps_id, version), sps in sorted(store.sps_versions.items()):
        out.append(
            {
                "kind": "sps",
                "ps_id": ps_id,
                "version": version,
                "first_nal_index": store.sps_nal_index.get((ps_id, version), 0),
                "bit_offset": sps.root.bit_offset,
                "referenced_sps_version": None,
                "elements": _elements(sps.root),
            }
        )
    for (ps_id, version), pps in sorted(store.pps_versions.items()):
        out.append(
            {
                "kind": "pps",
                "ps_id": ps_id,
                "version": version,
                "first_nal_index": store.pps_nal_index.get((ps_id, version), 0),
                "bit_offset": pps.root.bit_offset,
                "referenced_sps_version": None,
                "elements": _elements(pps.root),
            }
        )
    return out


def _elements(root) -> dict:
    """语法树叶节点 → 名称到取值的平铺映射。"""
    out: dict[str, object] = {}
    for node in root.walk():
        if not node.is_leaf or node.descriptor == "derived":
            continue
        if isinstance(node.value, bytes):
            out[node.name] = node.value.hex()
        elif isinstance(node.value, (int, list)) or node.value is None:
            out[node.name] = node.value
    return out


def _frame_entry(e) -> dict:
    return {
        "decode_order": e.decode_order,
        "display_order": e.display_order,
        "poc": e.poc,
        "frame_type": e.frame_type.value,
        "is_idr": e.is_idr,
        "is_reference": e.is_reference,
        "byte_offset": e.byte_offset,
        "size_bytes": e.size_bytes,
        "slice_count": e.slice_count,
        "slice_qp": e.slice_qp,
        "pts": e.pts,
        "dts": e.dts,
        "sps_ref": list(e.sps_ref) if e.sps_ref else None,
        "pps_ref": list(e.pps_ref) if e.pps_ref else None,
    }


def _statistics(stats) -> dict:
    g = stats.gop_summary
    return {
        "frame_count": stats.frame_count,
        "frame_type_counts": stats.frame_type_counts,
        "avg_bitrate_bps": stats.avg_bitrate_bps,
        "peak_bitrate_bps": stats.peak_bitrate_bps,
        "avg_frame_size_bytes": stats.avg_frame_size_bytes,
        "max_frame_size_bytes": stats.max_frame_size_bytes,
        "avg_qp": stats.avg_qp,
        "min_qp": stats.min_qp,
        "max_qp": stats.max_qp,
        "gop_summary": {
            "gop_count": g.gop_count,
            "gop_lengths": list(g.gop_lengths),
            "min_gop_length": g.min_gop_length,
            "max_gop_length": g.max_gop_length,
            "avg_gop_length": g.avg_gop_length,
            "is_closed_gop": g.is_closed_gop,
            "max_consecutive_b": g.max_consecutive_b,
        },
    }


def _issue(i) -> dict:
    return {
        "severity": i.severity.value,
        "code": i.code,
        "message_zh": i.message_zh,
        "frame_number": i.frame_number,
        "nal_index": i.nal_index,
        "bit_offset": i.bit_offset,
        "byte_offset": i.byte_offset,
        "source": i.source.value,
    }


def _capabilities(session: AnalysisSession, index) -> dict:
    """本次分析各层的可用性 —— 消费者据此判断数据完整度（章程 IV.2）。"""
    from video_analyzer.adapters.ffmpeg.blockdata import pyav_available

    syntax_ok = index.parse_result is not None
    pixel_state = AvailabilityState.AVAILABLE
    block_state = (
        AvailabilityState.AVAILABLE
        if pyav_available()
        else AvailabilityState.UNAVAILABLE_TOOL_MISSING
    )
    return {
        "syntax": {
            "availability": (
                AvailabilityState.AVAILABLE.value
                if syntax_ok
                else AvailabilityState.UNAVAILABLE_NOT_LOADED.value
            ),
            "provider": "internal",
            "reason_zh": "轻量索引模式（slice header 未完整解析）" if index.is_light else None,
        },
        "pixel": {"availability": pixel_state.value, "provider": "ffmpeg"},
        "block": {
            "availability": block_state.value,
            "provider": "ffmpeg+pyav" if pyav_available() else None,
            "reason_zh": None if pyav_available() else "未安装 PyAV",
        },
    }
