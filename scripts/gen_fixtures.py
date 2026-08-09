#!/usr/bin/env python3
"""生成测试码流（章程 VII.2：可脚本复现，不依赖外网下载）。

用法::

    python scripts/gen_fixtures.py --out tests/fixtures/
    python scripts/gen_fixtures.py --out tests/fixtures/ --large   # 含大流
    python scripts/gen_fixtures.py --out tests/fixtures/ --only basic

清单见 specs/001-avc-core-mvp/quickstart.md §2。
所有码流用 ffmpeg + libx264 生成；坏流用固定随机种子构造以保证可复现。
"""

from __future__ import annotations

import argparse
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# 固定种子：坏流构造必须可复现，否则测试失败无法归因（章程 VII.4）
CORRUPT_SEED = 20260731

SRC = "testsrc2=size={size}:rate=25"


def die(msg: str) -> None:
    print(f"错误：{msg}", file=sys.stderr)
    raise SystemExit(1)


def run(argv: list[str], *, quiet: bool = True) -> None:
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        tail = "\n  ".join(proc.stderr.strip().splitlines()[-6:])
        die(f"命令失败：{' '.join(argv[:6])}...\n  {tail}")


def ffmpeg(*args: str) -> None:
    run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args])


def encode(
    out: Path,
    *,
    size: str = "640x480",
    frames: int = 60,
    x264: str | None = None,
    pix_fmt: str = "yuv420p",
    profile: str | None = None,
) -> None:
    """用 testsrc2 合成源编码一条 H.264 流。"""
    args = ["-f", "lavfi", "-i", SRC.format(size=size), "-frames:v", str(frames), "-c:v", "libx264"]
    if profile:
        args += ["-profile:v", profile]
    args += ["-pix_fmt", pix_fmt]
    params = x264 or "keyint=15:min-keyint=15:scenecut=0"
    args += ["-x264-params", params, str(out)]
    ffmpeg(*args)


def log(name: str, path: Path) -> None:
    size = path.stat().st_size if path.exists() else 0
    print(f"  {name:32} {size:>10,} B")


# ---------------------------------------------------------------- 基础流 (US1)


def gen_basic(out: Path) -> None:
    """四种容器 + 多轨 TS。同一内容不同封装，用于验证 ES 抽取一致性(SC-001)。"""
    print("基础流：")
    raw = out / "basic.h264"
    encode(raw, size="640x480", frames=60)
    log("basic.h264", raw)

    # 裸流无时间戳。mpegts 要求 PTS/DTS 必须有值，而 -r/-framerate/+genpts
    # 对 -c copy 都不生效（实测 ffmpeg 8.0.1）；须用 setts bsf 显式赋值。
    mp4 = out / "basic.mp4"
    ffmpeg("-r", "25", "-i", str(raw), "-c:v", "copy",
           "-bsf:v", "setts=ts=N/25/TB", str(mp4))
    log("basic.mp4", mp4)

    # 其余容器从已有时间戳的 MP4 转封装
    for ext in ("ts", "mkv"):
        dst = out / f"basic.{ext}"
        ffmpeg("-i", str(mp4), "-c:v", "copy", str(dst))
        log(f"basic.{ext}", dst)

    # 多路视频 + 一路音频，验证轨道枚举与选择 (FR-002)
    second = out / "_tmp_second.h264"
    encode(second, size="320x240", frames=60)
    second_mp4 = out / "_tmp_second.mp4"
    ffmpeg("-r", "25", "-i", str(second), "-c:v", "copy",
           "-bsf:v", "setts=ts=N/25/TB", str(second_mp4))
    multi = out / "multi_stream.ts"
    ffmpeg(
        "-i", str(mp4),
        "-i", str(second_mp4),
        "-f", "lavfi", "-i", "sine=frequency=440:duration=2.4",
        "-map", "0:v", "-map", "1:v", "-map", "2:a",
        "-c:v", "copy", "-c:a", "aac", str(multi),
    )
    second.unlink()
    second_mp4.unlink()
    log("multi_stream.ts", multi)


# ------------------------------------------------------- 工具对照流 (SC-005)

# 每组仅一个开关不同 —— 这是 SC-005 能区分「目标工具变了」与
# 「顺带别的也变了」的前提。基线参数保持一致。
BASE = "keyint=15:min-keyint=15:scenecut=0:bframes=2"

# 已知例外：8x8dct 组。x264 无法在 High profile 下关闭 8x8dct ——
# 关掉它 profile_idc 必然从 100(High) 降到 77(Main)。而 Main profile 的
# PPS 根本不含 transform_8x8_mode_flag 字段（该字段仅在 High 系存在）。
#
# 所以这一组的对照语义是「字段存在且为 1」vs「字段不存在」，
# 而非「1 vs 0」。工具识别必须把后者报为 disabled（依据是 profile 不支持），
# 不能因字段缺失就报 unknown —— 这是 SC-005 在该组的真实判据。
# 预期差异为两项：profile_idc + transform_8x8_mode_flag 的有无。
TOOL_PAIRS: list[tuple[str, str, str | None]] = [
    ("tool_cabac", f"{BASE}:cabac=1", "high"),
    ("tool_cavlc", f"{BASE}:cabac=0", "high"),
    ("tool_8x8dct_on", f"{BASE}:8x8dct=1", "high"),
    ("tool_8x8dct_off", f"{BASE}:8x8dct=0", None),
    ("tool_wpred_on", f"{BASE}:weightp=2", "high"),
    ("tool_wpred_off", f"{BASE}:weightp=0", "high"),
    ("tool_deblock_on", f"{BASE}:deblock=0,0", "high"),
    ("tool_deblock_off", f"{BASE}:no-deblock=1", "high"),
    # ref 组不能带 bframes：B 帧金字塔会把 max_num_ref_frames 抬到 4，
    # 覆盖 ref= 设置（实测 x264 r3222）。故该组用纯 P 帧基线。
    ("tool_ref1", "keyint=15:min-keyint=15:scenecut=0:bframes=0:ref=1", "high"),
    ("tool_ref4", "keyint=15:min-keyint=15:scenecut=0:bframes=0:ref=4", "high"),
    ("tool_direct_spatial", f"{BASE}:direct=spatial", "high"),
    ("tool_direct_temporal", f"{BASE}:direct=temporal", "high"),
]


def gen_tools(out: Path) -> None:
    print("工具对照流（6 组）：")
    for name, params, profile in TOOL_PAIRS:
        dst = out / f"{name}.h264"
        encode(dst, size="320x240", frames=30, x264=params, profile=profile)
        log(f"{name}.h264", dst)


# --------------------------------------------------- 边界与坏流 (SC-006/边界)


def _find_nal_offsets(data: bytes, nal_type: int) -> list[int]:
    """扫描 Annex-B 起始码，返回指定 nal_unit_type 的起始码位置。"""
    offsets = []
    i = 0
    n = len(data)
    while i < n - 4:
        if data[i] == 0 and data[i + 1] == 0:
            if data[i + 2] == 1:
                hdr, adv = data[i + 3], 3
            elif data[i + 2] == 0 and data[i + 3] == 1 and i + 4 < n:
                hdr, adv = data[i + 4], 4
            else:
                i += 1
                continue
            if (hdr & 0x1F) == nal_type:
                offsets.append(i)
            i += adv
            continue
        i += 1
    return offsets


def gen_edge_and_corrupt(out: Path) -> None:
    print("边界与坏流：")
    src = out / "basic.h264"
    if not src.exists():
        die("需先生成 basic.h264（不要用 --only 跳过 basic）")
    data = src.read_bytes()

    # 截断至 60% —— 尾部 NAL 不完整
    p = out / "corrupt_truncated.h264"
    p.write_bytes(data[: int(len(data) * 0.6)])
    log("corrupt_truncated.h264", p)

    # 比特翻转：固定种子，只翻 slice 数据区（跳过前 2KB 的参数集）
    rng = random.Random(CORRUPT_SEED)
    buf = bytearray(data)
    for _ in range(40):
        pos = rng.randrange(2048, len(buf))
        buf[pos] ^= 1 << rng.randrange(8)
    p = out / "corrupt_bitflip.h264"
    p.write_bytes(bytes(buf))
    log("corrupt_bitflip.h264", p)

    # 移除首个 SPS（nal_unit_type 7）—— 解码器无从初始化
    sps = _find_nal_offsets(data, 7)
    if sps:
        end = sps[0] + 1
        nxt = [o for o in _find_nal_offsets(data, 8) if o > sps[0]]
        end = nxt[0] if nxt else sps[0] + 40
        p = out / "corrupt_no_sps.h264"
        p.write_bytes(data[: sps[0]] + data[end:])
        log("corrupt_no_sps.h264", p)

    # 从第二个 IDR 之后截取 —— 开头无 IDR，前向参考缺失
    idr = _find_nal_offsets(data, 5)
    if len(idr) >= 2:
        p = out / "corrupt_no_idr.h264"
        p.write_bytes(data[idr[1] + 200 :])
        log("corrupt_no_idr.h264", p)

    # 两个 SPS 共用 id=0：两段不同分辨率拼接（同时覆盖分辨率中途变化）
    a = out / "_tmp_a.h264"
    b = out / "_tmp_b.h264"
    encode(a, size="320x240", frames=30)
    encode(b, size="640x480", frames=30)
    p = out / "edge_multi_sps.h264"
    p.write_bytes(a.read_bytes() + b.read_bytes())
    log("edge_multi_sps.h264", p)
    shutil.copyfile(p, out / "edge_res_change.h264")
    log("edge_res_change.h264", out / "edge_res_change.h264")
    a.unlink()
    b.unlink()

    # 每帧多 slice
    p = out / "edge_multi_slice.h264"
    encode(p, size="320x240", frames=30, x264=f"{BASE}:slices=4")
    log("edge_multi_slice.h264", p)

    # 单帧
    p = out / "edge_single_frame.h264"
    encode(p, size="320x240", frames=1)
    log("edge_single_frame.h264", p)

    # High 10 / High 4:2:2
    p = out / "edge_10bit.h264"
    encode(p, size="320x240", frames=20, pix_fmt="yuv420p10le", profile="high10")
    log("edge_10bit.h264", p)
    p = out / "edge_422.h264"
    encode(p, size="320x240", frames=20, pix_fmt="yuv422p", profile="high422")
    log("edge_422.h264", p)


# ------------------------------------------------------------- 大流 (SC-002/009)


def gen_large(out: Path) -> None:
    print("大流（耗时较长）：")
    for name, size in (("large_1080p", "1920x1080"), ("large_uhd", "3840x2160")):
        dst = out / f"{name}.h264"
        encode(dst, size=size, frames=3000, x264=f"{BASE}:preset=ultrafast")
        log(f"{name}.h264", dst)


# ------------------------------------------------------- HEVC (v0.2)

HEVC_BASE = "keyint=15:min-keyint=15:scenecut=0:bframes=2"


def encode_hevc(
    out: Path,
    *,
    size: str = "320x240",
    frames: int = 30,
    x265: str | None = None,
    pix_fmt: str = "yuv420p",
) -> None:
    """用 testsrc2 合成源编码一条 HEVC 流。"""
    args = [
        "-f", "lavfi", "-i", SRC.format(size=size),
        "-frames:v", str(frames), "-c:v", "libx265",
        "-pix_fmt", pix_fmt,
        "-x265-params", (x265 or HEVC_BASE) + ":log-level=error",
        str(out),
    ]
    ffmpeg(*args)


def gen_hevc(out: Path) -> None:
    """HEVC 基础流与对照流（v0.2）。"""
    print("HEVC 流：")
    raw = out / "hevc_basic.h265"
    encode_hevc(raw, size="320x240", frames=30)
    log("hevc_basic.h265", raw)

    # 容器封装（HEVC 需 hvc1/hev1 tag）
    mp4 = out / "hevc_basic.mp4"
    ffmpeg("-r", "25", "-i", str(raw), "-c:v", "copy", "-tag:v", "hvc1",
           "-bsf:v", "setts=ts=N/25/TB", str(mp4))
    log("hevc_basic.mp4", mp4)
    for ext in ("ts", "mkv"):
        dst = out / f"hevc_basic.{ext}"
        ffmpeg("-i", str(mp4), "-c:v", "copy", str(dst))
        log(f"hevc_basic.{ext}", dst)

    # 对照流：CTU 尺寸（HEVC 特有，H.264 无此概念）
    for name, params in (
        ("hevc_ctu64", f"{HEVC_BASE}:ctu=64"),
        ("hevc_ctu32", f"{HEVC_BASE}:ctu=32"),
        ("hevc_ctu16", f"{HEVC_BASE}:ctu=16"),
        ("hevc_sao_on", f"{HEVC_BASE}:sao=1"),
        ("hevc_sao_off", f"{HEVC_BASE}:no-sao=1"),
        ("hevc_amp_on", f"{HEVC_BASE}:amp=1:rect=1"),
        ("hevc_amp_off", f"{HEVC_BASE}:no-amp=1:no-rect=1"),
        ("hevc_strong_intra_on", f"{HEVC_BASE}:strong-intra-smoothing=1"),
        ("hevc_strong_intra_off", f"{HEVC_BASE}:no-strong-intra-smoothing=1"),
        ("hevc_tskip_on", f"{HEVC_BASE}:tskip=1"),
        ("hevc_tskip_off", f"{HEVC_BASE}:no-tskip=1"),
        ("hevc_sdh_on", f"{HEVC_BASE}:signhide=1"),
        ("hevc_sdh_off", f"{HEVC_BASE}:no-signhide=1"),
    ):
        dst = out / f"{name}.h265"
        encode_hevc(dst, x265=params)
        log(f"{name}.h265", dst)

    # 边界：多 slice、10-bit、单帧
    p = out / "hevc_multi_slice.h265"
    encode_hevc(p, x265=f"{HEVC_BASE}:slices=4")
    log("hevc_multi_slice.h265", p)
    p = out / "hevc_10bit.h265"
    encode_hevc(p, pix_fmt="yuv420p10le", frames=20)
    log("hevc_10bit.h265", p)
    p = out / "hevc_single_frame.h265"
    encode_hevc(p, frames=1)
    log("hevc_single_frame.h265", p)

    # 坏流
    data = raw.read_bytes()
    p = out / "hevc_corrupt_truncated.h265"
    p.write_bytes(data[: int(len(data) * 0.6)])
    log("hevc_corrupt_truncated.h265", p)
    rng = random.Random(CORRUPT_SEED)
    buf = bytearray(data)
    for _ in range(40):
        pos = rng.randrange(2048, len(buf))
        buf[pos] ^= 1 << rng.randrange(8)
    p = out / "hevc_corrupt_bitflip.h265"
    p.write_bytes(bytes(buf))
    log("hevc_corrupt_bitflip.h265", p)


# --------------------------------------------------------- AV1 (v0.3)

# SVT-AV1 的 keyint 单位是帧；scd=0 关场景切换检测以保证 GOP 结构可预期
AV1_BASE = "keyint=15:scd=0"

# 本机只有 libsvtav1（无 libaom-av1 编码器）。这不影响 fixture 用途 ——
# 逐块数据由 libaom inspect 解码侧产出，与编码器无关。
AV1_ENCODER = "libsvtav1"


def encode_av1(
    out: Path,
    *,
    size: str = "320x240",
    frames: int = 30,
    params: str | None = None,
    pix_fmt: str = "yuv420p",
    preset: int = 8,
) -> None:
    """用 testsrc2 合成源编码一条 AV1 流。

    preset 8 是速度与码流特征的折中 —— 太快（preset 12+）会关掉
    许多编码工具，对照流就区分不出来了。
    """
    ffmpeg(
        "-f", "lavfi", "-i", SRC.format(size=size),
        "-frames:v", str(frames), "-c:v", AV1_ENCODER,
        "-preset", str(preset), "-pix_fmt", pix_fmt,
        "-svtav1-params", params or AV1_BASE,
        str(out),
    )


def gen_av1(out: Path) -> None:
    """AV1 基础流、容器变体与工具对照流（v0.3）。"""
    print("AV1 流：")

    # IVF 是 libaom inspect 唯一接受的输入（research §2），故作为基础格式
    ivf = out / "av1_basic.ivf"
    encode_av1(ivf)
    log("av1_basic.ivf", ivf)

    # 裸 OBU 流 —— 对应 ElementaryStream 契约的产出形态
    obu = out / "av1_basic.obu"
    ffmpeg("-i", str(ivf), "-c:v", "copy", "-f", "obu", str(obu))
    log("av1_basic.obu", obu)

    for ext in ("mp4", "webm", "mkv"):
        dst = out / f"av1_basic.{ext}"
        ffmpeg("-i", str(ivf), "-c:v", "copy", str(dst))
        log(f"av1_basic.{ext}", dst)

    # 对照流：六组（SC-302 判据）。
    #
    # **只用实测能改变序列头的开关**。SVT-AV1 会忽略许多
    # `enable-*` 参数（preset 8/4/2 下均实测无效）——
    # enable-intra-edge-filter / warped-motion / order-hint /
    # ref-frame-mvs / interintra-comp 改了序列头标志位不变，
    # 拿它们造对照流是假对照，测不出工具识别的真伪。
    for name, params in (
        ("av1_cdef_on", f"{AV1_BASE}:enable-cdef=1"),
        ("av1_cdef_off", f"{AV1_BASE}:enable-cdef=0"),
        ("av1_restoration_on", f"{AV1_BASE}:enable-restoration=1"),
        ("av1_restoration_off", f"{AV1_BASE}:enable-restoration=0"),
        # superres：需 mode=2（固定分母）才生效，mode=1 实测无效
        ("av1_superres_on", f"{AV1_BASE}:superres-mode=2:superres-denom=16"),
        ("av1_multi_tile", f"{AV1_BASE}:tile-columns=1"),
    ):
        dst = out / f"{name}.ivf"
        encode_av1(dst, params=params)
        log(f"{name}.ivf", dst)

    # Film Grain —— AV1 特有，合成源上也能标出参数
    dst = out / "av1_film_grain.ivf"
    encode_av1(dst, params=f"{AV1_BASE}:film-grain=8")
    log("av1_film_grain.ivf", dst)

    # 单帧（still picture 路径，可能走 reduced_still_picture_header）
    dst = out / "av1_single_frame.ivf"
    encode_av1(dst, frames=1)
    log("av1_single_frame.ivf", dst)

    # 分辨率切换：两段不同尺寸的 OBU 流拼接 → 两个不同的序列头。
    # 这是第六组对照，验的是 FR-016 的 varies 判定
    # （同一工具在流中取值不同时须报 varies 并列出各取值）。
    parts = []
    for i, size in enumerate(("320x240", "160x120")):
        seg_ivf = out / f".av1_seg{i}.ivf"
        seg_obu = out / f".av1_seg{i}.obu"
        encode_av1(seg_ivf, size=size, frames=10)
        ffmpeg("-i", str(seg_ivf), "-c:v", "copy", "-f", "obu", str(seg_obu))
        parts.append(seg_obu.read_bytes())
        seg_ivf.unlink()
        seg_obu.unlink()
    p = out / "av1_res_change.obu"
    p.write_bytes(b"".join(parts))
    log("av1_res_change.obu", p)

    # 10bit（seq_profile 与 color_config 分支）
    dst = out / "av1_10bit.ivf"
    encode_av1(dst, pix_fmt="yuv420p10le")
    log("av1_10bit.ivf", dst)

    # 坏流：语法层必须不崩溃（章程 I.2）。
    # **用裸 OBU 而非 IVF** —— parse_stream 见到 IVF 签名会直接拒收，
    # 那样测的是容器拦截，压不到坏 OBU 的解析路径。
    data = obu.read_bytes()
    p = out / "av1_corrupt_truncated.obu"
    p.write_bytes(data[: int(len(data) * 0.6)])
    log("av1_corrupt_truncated.obu", p)

    rng = random.Random(CORRUPT_SEED)
    buf = bytearray(data)
    for _ in range(40):
        # 跳过头两个 OBU（时间分隔符 + 序列头），只翻帧数据的位 ——
        # 翻坏序列头会让整条流无法解析，测不到帧层的健壮性
        pos = rng.randrange(64, len(buf))
        buf[pos] ^= 1 << rng.randrange(8)
    p = out / "av1_corrupt_bitflip.obu"
    p.write_bytes(bytes(buf))
    log("av1_corrupt_bitflip.obu", p)

    # 无序列头：解析器须报缺参数集而非崩溃。
    # 必须剔除**全部**序列头 —— 30 帧流中途会重复一个，
    # 单纯从头部截断会留下后面那个（实测截到偏移 15 仍解出 1 个）。
    p = out / "av1_corrupt_no_seqhdr.obu"
    p.write_bytes(_strip_sequence_headers(obu.read_bytes()))
    log("av1_corrupt_no_seqhdr.obu", p)


def _strip_sequence_headers(data: bytes) -> bytes:
    """删掉流中所有 Sequence Header OBU，其余原样保留。

    直接用 syntax 层的扫描器切分 —— 这是脚本，不受章程的分层约束，
    且能保证「删掉的正是解析器认得的那些 OBU」。
    """
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from video_analyzer.syntax.av1.obu_scanner import (  # noqa: PLC0415
        OBU_SEQUENCE_HEADER,
        scan_obus,
    )

    keep = [
        data[o.offset : o.offset + o.total_size]
        for o in scan_obus(data)
        if o.obu_type != OBU_SEQUENCE_HEADER
    ]
    return b"".join(keep)


# --------------------------------------------------------- VVC (v0.4)

VVC_ENCODER = "vvencFFapp"
"""Fraunhofer vvenc（brew install vvenc）。

用 FFapp 而非 vvencapp —— 前者接受 VTM 风格的工具开关
（--ALF/--LMCS/...），造对照流必需。
"""

VVC_PRESET = "faster"
VVC_QP = 32


def _vvc_available() -> bool:
    return shutil.which(VVC_ENCODER) is not None


def encode_vvc(
    out: Path,
    *,
    size: str = "320x240",
    frames: int = 20,
    tools: list[str] | None = None,
    qp: int = VVC_QP,
    preset: str = VVC_PRESET,
) -> None:
    """用 testsrc2 合成源编码一条 VVC 流。

    **两步**：vvenc 只吃 YUV，故先用 ffmpeg 合成裸 YUV 再编码。
    这与 H.264/HEVC/AV1 的单步不同（那些编码器都在 ffmpeg 里）。
    """
    width, height = size.split("x")
    with tempfile.TemporaryDirectory(prefix="va_vvc_") as tmp:
        yuv = Path(tmp) / "src.yuv"
        ffmpeg(
            "-f", "lavfi", "-i", SRC.format(size=size),
            "-frames:v", str(frames), "-pix_fmt", "yuv420p", str(yuv),
        )
        argv = [
            VVC_ENCODER, "-i", str(yuv), "-s", size, "-fr", "25",
            "-f", str(frames), "--preset", preset, "-q", str(qp),
            *(tools or []),
            "-b", str(out),
        ]
        run(argv)


def _mux_vvc(raw: Path, out: Path) -> None:
    """裸 VVC 流封装进容器。

    **必须补时间戳**：裸 .266 流无 PTS，ts/mkv 的 muxer 会直接拒绝
    （"first pts and dts value must be set"），mp4 会静默丢掉一帧
    （20 帧只封进 19）。`setts` 按帧率生成 PTS，与 gen_hevc 同法。

    mp4 不显式给 `-tag:v` —— 加了会与 setts 冲突（Invalid argument），
    ffmpeg 自己会选 vvc1。
    """
    ffmpeg("-r", "25", "-i", str(raw), "-c:v", "copy",
           "-bsf:v", "setts=ts=N/25/TB", str(out))


def gen_vvc(out: Path) -> None:
    """VVC 基础流、容器变体与工具对照流（v0.4）。"""
    if not _vvc_available():
        print(f"VVC 流：跳过 —— PATH 中无 {VVC_ENCODER}（brew install vvenc）")
        return

    print("VVC 流：")
    raw = out / "vvc_basic.266"
    encode_vvc(raw)
    log("vvc_basic.266", raw)

    for ext in ("mp4", "ts", "mkv"):
        dst = out / f"vvc_basic.{ext}"
        _mux_vvc(raw, dst)
        log(f"vvc_basic.{ext}", dst)

    # 工具对照流：15 组，全部实测在 SPS 标志位上真实翻转
    # （research §5 —— 不像 SVT-AV1 会忽略开关）
    for tool in (
        "ALF", "LMCS", "LFNST", "SBT", "BDOF", "Affine", "Geo",
        "MIP", "ISP", "SAO", "CIIP", "MMVD", "DMVR", "IBC", "JointCbCr",
    ):
        for state in (1, 0):
            dst = out / f"vvc_{tool.lower()}_{'on' if state else 'off'}.266"
            encode_vvc(dst, frames=10, tools=[f"--{tool}={state}"])
            log(dst.name, dst)

    # 逐块分析专用流（v0.4 P6、SC-403）。两处与其余 VVC fixture 不同：
    #
    # 1. **--IBC=0**：VTM 的 block statistics 遇到 IBC/Palette 会抛异常
    #    （research §8.1），带 IBC 的流取不到完整逐块数据
    # 2. **强制 MTT 划分**：`faster` 预设实测产不出任何 BT/TT
    #    （vvc_ibc_off.266 全 10 帧是纯四叉树，非方块数为 0），
    #    而 SC-403 要求「BT/TT 可区分」。medium 预设 + MaxMTTDepth=3
    #    + QtbttExtraFast=0 实测得 1141 个非方块 CU
    dst = out / "vvc_qtmt.266"
    encode_vvc(
        dst, frames=10, preset="medium",
        tools=["--IBC=0", "--MaxMTTDepth=3", "--MaxMTTDepthI=3",
               "--QtbttExtraFast=0"],
    )
    log(dst.name, dst)

    # GPM 与 Affine 的新图元（v0.4 P7）。同样必须 --IBC=0。
    #
    # `--Geo=1` 实测产不出任何几何划分 —— 该选项的默认值就是 4
    # （不是布尔开关，是「模式数」），置 1 反而把候选数压到最低。
    # 用默认的 4 才有输出：实测 77 个 GeoPartitioning + 129 个 GeoMVL0
    # + 40 个 AffineMVL0，一条流同时覆盖两类图元。
    #
    # ⚠️ GPM 只在 `D_BLOCK_STATISTICS_ALL` 通道输出（research §11.1），
    # 用默认的 `_CODED` 通道解这条流会看不到任何 Geo* 项。
    dst = out / "vvc_geo_affine.266"
    encode_vvc(
        dst, frames=10, preset="medium",
        tools=["--IBC=0", "--Geo=4", "--Affine=1", "--MaxMTTDepth=3"],
    )
    log(dst.name, dst)

    # 双树（亮度/色度独立划分，VVC 特有难点之一）
    for state in (1, 0):
        dst = out / f"vvc_dualtree_{'on' if state else 'off'}.266"
        encode_vvc(dst, frames=10, tools=[f"--DualITree={state}"])
        log(dst.name, dst)

    # 单帧（IDR only，最小语法层用例）
    dst = out / "vvc_single_frame.266"
    encode_vvc(dst, frames=1)
    log("vvc_single_frame.266", dst)

    # 坏流：语法层必须不崩溃（章程 I.2）
    data = raw.read_bytes()
    p = out / "vvc_corrupt_truncated.266"
    p.write_bytes(data[: int(len(data) * 0.6)])
    log("vvc_corrupt_truncated.266", p)

    rng = random.Random(CORRUPT_SEED)
    buf = bytearray(data)
    for _ in range(40):
        # 跳过起始的参数集区域，只翻 slice 数据的位
        pos = rng.randrange(512, len(buf))
        buf[pos] ^= 1 << rng.randrange(8)
    p = out / "vvc_corrupt_bitflip.266"
    p.write_bytes(bytes(buf))
    log("vvc_corrupt_bitflip.266", p)


GROUPS = {
    "basic": gen_basic,
    "tools": gen_tools,
    "edge": gen_edge_and_corrupt,
    "hevc": gen_hevc,
    "av1": gen_av1,
    "vvc": gen_vvc,
    "large": gen_large,
}


def main() -> int:
    ap = argparse.ArgumentParser(description="生成测试码流")
    ap.add_argument("--out", type=Path, required=True, help="输出目录")
    ap.add_argument("--large", action="store_true", help="同时生成大流（慢）")
    ap.add_argument(
        "--only",
        choices=sorted(GROUPS),
        action="append",
        help="仅生成指定组，可重复",
    )
    args = ap.parse_args()

    if shutil.which("ffmpeg") is None:
        die("PATH 中未找到 ffmpeg")

    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)

    groups = args.only or ["basic", "tools", "edge", "hevc", "av1", "vvc"]
    if args.large and "large" not in groups:
        groups.append("large")

    for g in groups:
        GROUPS[g](out)

    print(f"\n完成，输出目录：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
