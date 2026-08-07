"""命令行入口。

契约见 specs/001-avc-core-mvp/contracts/cli-contract.md。

约定（该文档要求）：
* ``--json`` 时 stdout **只含 JSON**，进度与日志一律走 stderr
* 退出码区分「工具坏了」(5)、「输入不对」(2/3)、「数据有问题」(4)
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

# 退出码（cli-contract.md 退出码表）
EXIT_OK = 0
EXIT_USAGE = 1
EXIT_INPUT_MISSING = 2
EXIT_UNSUPPORTED = 3
EXIT_ISSUES = 4
EXIT_TOOL_MISSING = 5
EXIT_INTERRUPTED = 130


def cmd_doctor(args: argparse.Namespace) -> int:
    """检查外部工具与能力可用性（FR-044、SC-011）。

    退出码恒为 0 —— doctor 的职责是报告而非判定失败；
    ``--strict`` 时任一能力不可用返回 5。
    """
    from video_analyzer.adapters.registry import probe

    reg = probe()

    if args.json:
        payload = {
            "tools": {
                name: {
                    "path": t.path,
                    "version": t.version,
                    "availability": t.availability.value,
                    "detail_zh": t.detail_zh,
                }
                for name, t in reg.tools.items()
            },
            "capabilities": {
                cap.value: {
                    "availability": s.availability.value,
                    "provider": s.provider,
                    "reason_zh": s.reason_zh,
                }
                for cap, s in reg.capabilities.items()
            },
        }
        json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
    else:
        print("外部工具检查:")
        # 列宽按实际工具名算 —— 原先硬编码 9，"libaom-inspect"（14 字符）
        # 会把整列撑歪
        name_w = max((len(t.name) for t in reg.tools.values()), default=9)
        for t in reg.tools.values():
            mark = "✓" if t.ok else "✗"
            ver = t.version or "-"
            where = t.path or t.detail_zh
            print(f"  {t.name:{name_w}} {mark}  {ver:12} {where}")

        print("\n能力可用性:")
        for s in reg.capabilities.values():
            mark = "✓" if s.ok else "✗"
            note = s.provider or s.reason_zh
            print(f"  {s.label_zh:14} {mark} {note}")

        missing = reg.unavailable()
        if missing:
            print(f"\n{len(missing)} 项能力不可用。语法层分析不受影响。")

    if args.strict and reg.unavailable():
        return EXIT_TOOL_MISSING
    return EXIT_OK


def _not_implemented(args: argparse.Namespace) -> int:
    print(f"子命令 {args._cmd} 尚未实现（v0.1 开发中）", file=sys.stderr)
    return EXIT_USAGE


def _resolve_input(args: argparse.Namespace):
    """公共输入处理。返回 (source, track) 或抛出携带退出码的 _CliExit。"""
    from pathlib import Path

    from video_analyzer.adapters.ffmpeg.runner import ExternalToolError
    from video_analyzer.demux.ffmpeg_demux import UnsupportedInput
    from video_analyzer.demux.probe import open_and_select

    if not args.input:
        raise _CliExit("缺少输入文件", EXIT_USAGE)
    path = Path(args.input)
    if not path.exists():
        raise _CliExit(f"文件不存在：{path}", EXIT_INPUT_MISSING)
    if not path.is_file():
        raise _CliExit(f"不是普通文件：{path}", EXIT_INPUT_MISSING)
    try:
        return open_and_select(path, getattr(args, "track", None))
    except UnsupportedInput as exc:
        raise _CliExit(exc.message_zh, EXIT_UNSUPPORTED) from exc
    except ExternalToolError as exc:
        raise _CliExit(f"{exc.message_zh}", EXIT_TOOL_MISSING) from exc


class _CliExit(Exception):
    def __init__(self, message_zh: str, code: int) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh
        self.code = code


def cmd_probe(args: argparse.Namespace) -> int:
    """列出容器与轨道信息（FR-002、US1 场景 1–2）。"""
    source, _ = _resolve_input(args)

    if args.json:
        payload = {
            "path": str(source.path),
            "container": source.container.value,
            "size_bytes": source.size_bytes,
            "duration_sec": source.duration_sec,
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
                for t in source.tracks
            ],
            "source": source.source.value,
        }
        json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return EXIT_OK

    size_mb = source.size_bytes / (1024 * 1024)
    dur = f"{source.duration_sec:.1f} s" if source.duration_sec else "未知"
    print(f"容器: {source.container.value}    大小: {size_mb:.1f} MB    时长: {dur}")
    print()
    print(f"{'轨道':<5} {'ID':<7} {'编码':<8} {'分辨率':<12} {'帧率':<7} "
          f"{'Profile':<12} {'Level':<6} 支持")
    for t in source.tracks:
        tid = f"0x{t.track_id:X}" if t.track_id else "-"
        sup = "是" if t.is_supported else ("否（非视频）" if t.codec_type != "video" else "否")
        print(
            f"{t.index:<5} {tid:<7} {t.codec:<8} {t.resolution_zh:<12} "
            f"{t.frame_rate_str:<7} {(t.profile or '-'):<12} {(t.level or '-'):<6} {sup}"
        )
    return EXIT_OK


def cmd_extract(args: argparse.Namespace) -> int:
    """抽取 ES 到文件（FR-003/004、US1 场景 3–4）。"""
    from pathlib import Path

    from video_analyzer.demux.ffmpeg_demux import UnsupportedInput, extract_es
    from video_analyzer.models.enums import Severity
    from video_analyzer.syntax.nal_scanner import assign_access_units, scan

    source, track = _resolve_input(args)
    if not args.out:
        raise _CliExit("--out 为必需参数", EXIT_USAGE)

    try:
        es = extract_es(source, track, out_path=Path(args.out))
    except UnsupportedInput as exc:
        raise _CliExit(exc.message_zh, EXIT_UNSUPPORTED) from exc

    nals = scan(es.read_bytes(), codec=es.codec)
    au_count = len(
        set(n.au_index for n in assign_access_units(nals, {}, codec=es.codec))
    )

    if args.json:
        json.dump(
            {
                "output": str(es.data_path),
                "size_bytes": es.size_bytes,
                "nal_count": len(nals),
                "au_count": au_count,
                "codec": es.codec,
                "format": es.format,
                "timestamps_availability": es.timestamps.availability.value,
                "issues": [i.model_dump(mode="json") for i in es.container_issues],
            },
            sys.stdout,
            ensure_ascii=False,
            indent=2,
        )
        sys.stdout.write("\n")
    else:
        mb = es.size_bytes / (1024 * 1024)
        print(f"已抽取 ES: {es.data_path}  ({mb:.1f} MB, {len(nals)} NAL, {au_count} AU)")

    blocking = [i for i in es.container_issues if i.severity in (Severity.ERROR, Severity.CRITICAL)]
    for issue in es.container_issues[:10]:
        print(f"  [{issue.severity.value}] {issue.message_zh}", file=sys.stderr)
    if len(es.container_issues) > 10:
        print(f"  ...另有 {len(es.container_issues) - 10} 条", file=sys.stderr)

    if args.strict and es.container_issues:
        return EXIT_ISSUES
    if blocking:
        return EXIT_OK  # 数据已尽力抽取；--strict 时才失败
    return EXIT_OK


def _load_parsed_stream(args: argparse.Namespace):
    """打开输入 → 抽 ES → 语法层解析。tools/frames/analyze 共用。"""
    import tempfile
    from pathlib import Path

    from video_analyzer.demux.ffmpeg_demux import UnsupportedInput, extract_es
    from video_analyzer.syntax import registry as syntax_registry

    source, track = _resolve_input(args)
    tmp = Path(tempfile.mkdtemp(prefix="va_")) / f"es.{track.codec}"
    try:
        es = extract_es(source, track, out_path=tmp)
    except UnsupportedInput as exc:
        raise _CliExit(exc.message_zh, EXIT_UNSUPPORTED) from exc
    # 走 registry 分派 —— CLI 不应知道具体标准（同 core/ 的做法）
    backend = syntax_registry.get(track.codec)
    return source, track, es, backend.parse_stream(es.read_bytes())


def cmd_tools(args: argparse.Namespace) -> int:
    """输出编码工具清单（US3、FR-014–017）。"""
    from video_analyzer.syntax import registry as syntax_registry

    _, track, _, result = _load_parsed_stream(args)
    tool_set = syntax_registry.get(track.codec).analyze_tools(result)

    if not tool_set.tools:
        raise _CliExit("未能解析出任何参数集，无法识别编码工具", EXIT_UNSUPPORTED)

    if args.json:
        json.dump(
            tool_set.to_contract_dict(), sys.stdout, ensure_ascii=False, indent=2
        )
        sys.stdout.write("\n")
        return EXIT_OK

    print(f"{'类别':<11} {'工具':<24} {'状态':<6} {'取值':<20} 依据")
    for t in tool_set.tools:
        print(
            f"{t.category.value:<11} {t.name_zh:<24} {t.state_zh:<6} "
            f"{t.value_display:<20} {t.evidence_zh()[:60]}"
        )
        for v in t.variations:
            count = f"（{v.frame_count} 帧）" if v.frame_count else ""
            print(f"{'':<11}   └ {v.value_display}{count}：{v.scope}")
    return EXIT_OK


def cmd_frames(args: argparse.Namespace) -> int:
    """输出逐帧索引（FR-020）。"""
    from video_analyzer.core.session import AnalysisSession
    from pathlib import Path

    source, track = _resolve_input(args)
    session = AnalysisSession.open(Path(args.input), track_index=args.track)
    if not args.quiet and not args.json:
        print("索引中...", file=sys.stderr)
    session.build_index()
    index = session.require_index()

    entries = list(index.entries)
    if args.frame_type:
        entries = [e for e in entries if e.frame_type.value == args.frame_type]
    if args.limit:
        entries = entries[: args.limit]

    if args.json:
        json.dump(
            [
                {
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
                for e in entries
            ],
            sys.stdout,
            ensure_ascii=False,
            indent=2,
        )
        sys.stdout.write("\n")
        return EXIT_OK

    print(f"{'解码序':>6} {'显示序':>6} {'POC':>6} {'类型':<6} {'IDR':<4} "
          f"{'大小':>9} {'slice':>6} {'QP':>6} {'偏移':>10}")
    for e in entries:
        disp = "-" if e.display_order is None else e.display_order
        poc = "-" if e.poc is None else e.poc
        qp = "-" if e.slice_qp is None else f"{e.slice_qp:.1f}"
        print(
            f"{e.decode_order:>6} {disp:>6} {poc:>6} {e.frame_type.value:<6} "
            f"{'是' if e.is_idr else '':<4} {e.size_bytes:>9,} "
            f"{e.slice_count:>6} {qp:>6} {e.byte_offset:>10,}"
        )
    print(f"\n共 {len(entries)} 帧（全流 {index.frame_count} 帧）")
    if index.issues:
        print(f"问题：{len(index.issues)} 条", file=sys.stderr)
    return EXIT_OK


def cmd_blocks(args: argparse.Namespace) -> int:
    """输出指定帧的逐块数据（FR-026、SC-007）。

    **数据不可用时退出码仍为 0** —— 那不是错误，是如实报告
    （cli-contract.md、章程 I.1）。
    """
    from pathlib import Path

    from video_analyzer.core.session import AnalysisSession

    _resolve_input(args)
    session = AnalysisSession.open(Path(args.input), track_index=args.track)
    if not args.quiet and not args.json:
        print("索引中...", file=sys.stderr)
    session.build_index()
    index = session.require_index()

    frame_no = args.frame
    if args.display_order:
        entry = index.by_display_order(frame_no)
        if entry is None:
            raise _CliExit(f"不存在显示序 {frame_no} 的帧", EXIT_USAGE)
        frame_no = entry.decode_order

    blocks = session.blocks(frame_no)

    if args.json:
        json.dump(
            _blocks_to_contract(blocks), sys.stdout, ensure_ascii=False, indent=2
        )
        sys.stdout.write("\n")
        if not blocks.ok:
            print(
                f"逐块数据不可用：{blocks.unavailable_reason_zh}", file=sys.stderr
            )
        return EXIT_OK

    if not blocks.ok:
        print(f"帧 {frame_no} 逐块数据不可用：{blocks.unavailable_reason_zh}")
        return EXIT_OK

    print(
        f"帧 {frame_no}  宏块网格 {blocks.mb_width}x{blocks.mb_height}"
        f"  共 {len(blocks.blocks)} 块"
    )
    qps = [b.qp for b in blocks.blocks if b.qp is not None]
    mv_total = sum(len(b.motion_vectors) for b in blocks.blocks)
    if qps:
        gran = blocks.blocks[0].qp_granularity.value
        print(f"QP: {min(qps)}–{max(qps)}（粒度 {gran}）  运动矢量 {mv_total} 个")
    print()
    print(f"{'位置':>12} {'尺寸':>7} {'类型':<14} {'QP':>4} {'切片':>4} {'MV':>3}")
    for b in blocks.blocks[:40]:
        qp = "-" if b.qp is None else b.qp
        sl = "-" if b.slice_index is None else b.slice_index
        print(
            f"{f'({b.x},{b.y})':>12} {f'{b.width}x{b.height}':>7} "
            f"{b.mb_type.value:<14} {qp:>4} {sl:>4} {len(b.motion_vectors):>3}"
        )
    if len(blocks.blocks) > 40:
        print(f"…（另有 {len(blocks.blocks) - 40} 块，用 --json 取全部）")
    return EXIT_OK


def _blocks_to_contract(blocks) -> dict:
    """转为符合 block-info.v1.schema.json 的结构。"""
    return {
        "schema_version": "1.0",
        "frame_number": blocks.frame_decode_order,
        "poc": blocks.poc,
        "availability": blocks.availability.value,
        "unavailable_reason_zh": blocks.unavailable_reason_zh or None,
        "block_grid": (
            {
                "mb_width": blocks.mb_width,
                "mb_height": blocks.mb_height,
                "mb_size": blocks.block_size,
            }
            if blocks.mb_width and blocks.mb_height
            else None
        ),
        "blocks": [
            {
                "x": b.x,
                "y": b.y,
                "width": b.width,
                "height": b.height,
                "mb_addr": b.mb_addr,
                "mb_type": b.mb_type.value,
                "mb_type_raw": b.mb_type_raw,
                "qp": b.qp,
                "qp_granularity": b.qp_granularity.value,
                "cbp": b.cbp,
                "intra_pred_mode": b.intra_pred_mode,
                "slice_index": b.slice_index,
                "is_skip": b.is_skip,
                "motion_vectors": [
                    {
                        "part_x": mv.part_x,
                        "part_y": mv.part_y,
                        "part_w": mv.part_w,
                        "part_h": mv.part_h,
                        "list_idx": mv.list_idx,
                        "ref_idx": mv.ref_idx,
                        "ref_poc": mv.ref_poc,
                        "mv_x": mv.mv_x,
                        "mv_y": mv.mv_y,
                    }
                    for mv in b.motion_vectors
                ],
                "source": b.source.value,
            }
            for b in blocks.blocks
        ],
    }


def _parse_frame_spec(spec: str, total: int) -> list[int]:
    """解析 --frames：all / 0-99 / 0,10,20。"""
    spec = spec.strip()
    if not spec or spec == "all":
        return list(range(total))
    out: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            lo, _, hi = part.partition("-")
            try:
                a, b = int(lo), int(hi)
            except ValueError:
                raise _CliExit(f"无法解析帧范围：{part}", EXIT_USAGE) from None
            out.extend(range(max(0, a), min(total, b + 1)))
        else:
            try:
                n = int(part)
            except ValueError:
                raise _CliExit(f"无法解析帧号：{part}", EXIT_USAGE) from None
            if 0 <= n < total:
                out.append(n)
    return sorted(set(out))


def cmd_analyze(args: argparse.Namespace) -> int:
    """全量分析并导出（FR-037/038/040、SC-008）。"""
    from pathlib import Path

    from video_analyzer.core.session import AnalysisSession
    from video_analyzer.export.json_export import write_report
    from video_analyzer.export.yuview_csv import write_csv
    from video_analyzer.models.enums import Severity

    _resolve_input(args)
    if not args.out:
        raise _CliExit("--out 为必需参数", EXIT_USAGE)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    verbose = not args.quiet and not args.json
    session = AnalysisSession.open(Path(args.input), track_index=args.track)

    if verbose:
        print("索引中...", file=sys.stderr, end="", flush=True)
    for progress in session.iter_build_index():
        if verbose and progress.total > 1:
            print(
                f"\r索引中... {progress.done}/{progress.total}",
                file=sys.stderr, end="", flush=True,
            )
    if verbose:
        print(file=sys.stderr)

    index = session.require_index()
    basename = Path(args.input).stem
    written: list[Path] = []

    json_path = write_report(session, out_dir / f"{basename}_analysis.json")
    written.append(json_path)

    csv_path = None
    if not args.no_blocks:
        frames = _parse_frame_spec(args.frames, index.frame_count)
        if verbose:
            print(f"逐块提取... 0/{len(frames)}", file=sys.stderr, end="", flush=True)

        def _tick(done: int, total: int) -> None:
            if verbose and (done % 16 == 0 or done == total):
                print(
                    f"\r逐块提取... {done}/{total}",
                    file=sys.stderr, end="", flush=True,
                )

        csv_path = write_csv(
            session, out_dir / f"{basename}_stats.csv",
            frames=frames, progress=_tick,
        )
        written.append(csv_path)
        if verbose:
            print(file=sys.stderr)

    if args.with_es:
        es_path = out_dir / f"{basename}.{session.track.codec}"
        es_path.write_bytes(session.es.read_bytes())
        written.append(es_path)

    counts = {s.value: 0 for s in Severity}
    for issue in index.issues:
        counts[issue.severity.value] += 1

    if args.json:
        json.dump(
            {
                "output_dir": str(out_dir),
                "files": [str(p) for p in written],
                "frame_count": index.frame_count,
                "is_light_index": index.is_light,
                "issue_counts": counts,
            },
            sys.stdout, ensure_ascii=False, indent=2,
        )
        sys.stdout.write("\n")
    else:
        print("已写出:")
        for p in written:
            print(f"  {p}   ({p.stat().st_size / 1024:.0f} KB)")
        print(
            f"问题: {counts['critical']} critical, {counts['error']} error, "
            f"{counts['warning']} warning"
        )
        if index.is_light:
            print("注意: 使用了轻量索引，POC/QP 与工具识别不可用", file=sys.stderr)

    if args.fail_on:
        threshold = ["warning", "error", "critical"]
        idx = threshold.index(args.fail_on)
        if any(counts[level] for level in threshold[idx:]):
            return EXIT_ISSUES
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="va",
        description="码流分析工具 —— 语法/逐帧/逐块分析与导出",
    )
    ap.add_argument("--json", action="store_true", help="以 JSON 输出到 stdout")
    ap.add_argument("--quiet", action="store_true", help="仅输出错误")
    ap.add_argument("--verbose", action="store_true", help="诊断日志到 stderr")

    sub = ap.add_subparsers(dest="_cmd", required=True)

    # 全局选项在子命令后也要能用（契约里写作 `va tools <input> --json`）。
    # argparse 不会把子命令后的全局选项传给父 parser，故每个子命令重复声明；
    # 用 SUPPRESS 默认值使子命令未指定时不覆盖父 parser 的值。
    def add_shared(p: argparse.ArgumentParser) -> None:
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        p.add_argument("--quiet", action="store_true", default=argparse.SUPPRESS)
        p.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS)

    p = sub.add_parser("doctor", help="检查外部工具与能力可用性")
    p.add_argument("--strict", action="store_true", help="任一能力不可用则返回非零")
    add_shared(p)
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("probe", help="列出容器与轨道信息")
    p.add_argument("input", nargs="?", help="输入文件")
    p.add_argument("--track", type=int, help="指定视频轨道 index")
    add_shared(p)
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("extract", help="抽取 ES 到文件")
    p.add_argument("input", nargs="?", help="输入文件")
    p.add_argument("--out", required=False, help="输出 ES 路径")
    p.add_argument("--track", type=int, help="指定视频轨道 index")
    p.add_argument("--strict", action="store_true", help="有 issue 时返回非零")
    add_shared(p)
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("tools", help="输出编码工具清单")
    p.add_argument("input", nargs="?", help="输入文件")
    p.add_argument("--track", type=int, help="指定视频轨道 index")
    add_shared(p)
    p.set_defaults(func=cmd_tools)

    p = sub.add_parser("frames", help="输出逐帧索引")
    p.add_argument("input", nargs="?", help="输入文件")
    p.add_argument("--track", type=int, help="指定视频轨道 index")
    p.add_argument("--type", dest="frame_type", choices=["I", "P", "B"], help="按帧类型过滤")
    p.add_argument("--limit", type=int, help="最多输出多少帧")
    add_shared(p)
    p.set_defaults(func=cmd_frames)

    p = sub.add_parser("blocks", help="输出指定帧的逐块数据")
    p.add_argument("input", nargs="?", help="输入文件")
    p.add_argument("--frame", type=int, default=0, help="帧号（解码序）")
    p.add_argument(
        "--display-order", action="store_true", help="--frame 按显示序解释"
    )
    p.add_argument("--track", type=int, help="指定视频轨道 index")
    add_shared(p)
    p.set_defaults(func=cmd_blocks)

    p = sub.add_parser("analyze", help="全量分析并导出")
    p.add_argument("input", nargs="?", help="输入文件")
    p.add_argument("--out", required=False, help="输出目录")
    p.add_argument("--track", type=int, help="指定视频轨道 index")
    p.add_argument(
        "--frames", default="all",
        help="限定分析帧范围：all / 0-99 / 0,10,20",
    )
    p.add_argument("--no-blocks", action="store_true", help="跳过逐块提取")
    p.add_argument("--with-es", action="store_true", help="同时导出 ES")
    p.add_argument(
        "--fail-on", choices=["warning", "error", "critical"],
        help="遇到该级别及以上问题时返回非零退出码",
    )
    add_shared(p)
    p.set_defaults(func=cmd_analyze)

    return ap


def main(argv: Sequence[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except _CliExit as exc:
        print(f"错误：{exc.message_zh}", file=sys.stderr)
        return exc.code
    except FileNotFoundError as exc:
        print(f"错误：文件不存在：{exc}", file=sys.stderr)
        return EXIT_INPUT_MISSING
    except KeyboardInterrupt:
        print("\n已中断", file=sys.stderr)
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    raise SystemExit(main())
