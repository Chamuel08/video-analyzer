"""外部工具探测与能力登记（章程 IV.2 / IV.3）。

设计要点：

* **探测不抛异常**。工具缺失、版本不符、执行失败都转成 ``CapabilityStatus``，
  由调用方决定如何降级。这是「缺 FFmpeg 也能启动」的实现基础（FR-044）。
* **能力而非工具**。上层关心的是「能不能解码像素」，不是「ffmpeg 在哪」。
  故对外暴露 ``Capability`` 枚举，工具是实现细节。
* **三元组**：工具 + 版本 + 能力。后续标准的工具支持运行期自描述
  （libHM 的类型查询、libaom 的 configString、VTM 的类型声明行），
  ``ToolInfo.version`` 留给它们填，不硬编码版本检查逻辑。
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field
from enum import Enum

MIN_FFMPEG_MAJOR = 6
"""低于此主版本的 ffmpeg 视为不满足要求。

选 6 而非 8：H.264 的 export_mvs 与 venc_params 在 6.x 即可用，
本机验证环境是 8.0.1（见 research §3）。
"""


class Capability(str, Enum):
    """上层关心的能力，而非具体工具。

    逐块能力**按标准分开** —— H.264 走 FFmpeg side data，
    HEVC 走 libde265 C API，二者可用性独立（章程 IV.2：
    缺 libde265 不该影响 H.264 分析）。
    """

    SYNTAX = "syntax"
    """语法层解析。自研实现，无外部依赖，恒可用。"""

    DEMUX = "demux"
    """容器解封装（MP4/TS/MKV → ES）。"""

    DECODE = "decode"
    """像素层解码。"""

    BLOCK_MV = "block_mv"
    """H.264 逐块运动矢量。"""

    BLOCK_QP = "block_qp"
    """H.264 逐块 QP。"""

    HEVC_BLOCKS = "hevc_blocks"
    """HEVC 逐块信息（CB/PB/TU/IntraDir）。需 libde265。"""

    HEVC_BLOCK_QP = "hevc_block_qp"
    """HEVC 逐块 QP。需**打过补丁**的 libde265（见 v0.2 research §4）。"""

    AV1_BLOCKS = "av1_blocks"
    """AV1 逐块信息（blockSize/mode/MV/delta_q 等）。需 libaom 的 inspect。

    缺它时 AV1 的语法层、工具识别、像素解码照常可用 —— 只有逐块叠加
    与 CSV 导出不可用（章程 IV.2）。
    """

    VVC_BLOCKS = "vvc_blocks"
    """VVC 逐块信息（QTMT 划分深度/PredMode/QP/MV 等）。
    需**开了 ENABLE_TRACING** 的 VTM DecoderApp。

    ⚠️ 即便可用，含 IBC/Palette 的码流仍取不到数 —— 那是 VTM
    自身的缺陷（research §8.1），属逐帧的数据可用性，不是工具可用性，
    故不在此处表达，由 adapter 在取数时如实报告。
    """


CAPABILITY_LABELS_ZH: dict[Capability, str] = {
    Capability.SYNTAX: "语法层分析",
    Capability.DEMUX: "容器解封装",
    Capability.DECODE: "像素层解码",
    Capability.BLOCK_MV: "H.264 逐块运动矢量",
    Capability.BLOCK_QP: "H.264 逐块 QP",
    Capability.HEVC_BLOCKS: "HEVC 逐块信息",
    Capability.HEVC_BLOCK_QP: "HEVC 逐块 QP",
    Capability.AV1_BLOCKS: "AV1 逐块信息",
    Capability.VVC_BLOCKS: "VVC 逐块信息",
}


class Availability(str, Enum):
    AVAILABLE = "available"
    TOOL_MISSING = "tool_missing"
    VERSION_TOO_OLD = "version_too_old"
    PROBE_FAILED = "probe_failed"


@dataclass(frozen=True)
class ToolInfo:
    """一个外部工具的探测结果。"""

    name: str
    path: str | None
    version: str | None
    availability: Availability
    detail_zh: str = ""

    @property
    def ok(self) -> bool:
        return self.availability is Availability.AVAILABLE


@dataclass(frozen=True)
class CapabilityStatus:
    """一项能力的可用性。``provider`` 为 None 表示无需外部工具。"""

    capability: Capability
    availability: Availability
    provider: str | None = None
    reason_zh: str = ""

    @property
    def ok(self) -> bool:
        return self.availability is Availability.AVAILABLE

    @property
    def label_zh(self) -> str:
        return CAPABILITY_LABELS_ZH[self.capability]


@dataclass(frozen=True)
class Registry:
    """一次探测的完整结果。构造后不可变。"""

    tools: dict[str, ToolInfo] = field(default_factory=dict)
    capabilities: dict[Capability, CapabilityStatus] = field(default_factory=dict)

    def tool(self, name: str) -> ToolInfo | None:
        return self.tools.get(name)

    def status(self, cap: Capability) -> CapabilityStatus:
        return self.capabilities[cap]

    def has(self, cap: Capability) -> bool:
        return self.capabilities[cap].ok

    def unavailable(self) -> list[CapabilityStatus]:
        """不可用的能力，供 UI 提示（FR-044）。"""
        return [s for s in self.capabilities.values() if not s.ok]


_VERSION_RE = re.compile(r"version\s+n?(\d+)\.(\d+)(?:\.(\d+))?")


def _run_version(path: str) -> tuple[str | None, str]:
    """取 ``<tool> -version`` 首行的版本号。返回 (版本串, 诊断信息)。"""
    try:
        proc = subprocess.run(
            [path, "-version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"执行失败：{exc}"
    if proc.returncode != 0:
        return None, f"退出码 {proc.returncode}"
    first = (proc.stdout or proc.stderr).splitlines()
    if not first:
        return None, "无输出"
    m = _VERSION_RE.search(first[0])
    if not m:
        return None, f"无法解析版本：{first[0][:60]}"
    return ".".join(p for p in m.groups() if p), ""


def _probe_pyav() -> ToolInfo:
    """探测 PyAV。

    逐块 side data（MV / venc_params）只能经 libavcodec 的 C 结构取得 ——
    ffprobe 不导出其内容（实测 8.0.1）。故逐块能力额外依赖 PyAV，
    这一点必须在能力清单里如实反映（章程 IV.2）。
    """
    try:
        import av
    except ImportError as exc:
        return ToolInfo(
            name="pyav",
            path=None,
            version=None,
            availability=Availability.TOOL_MISSING,
            detail_zh=f"未安装 PyAV（pip install av）：{exc}",
        )
    version = getattr(av, "__version__", None)
    return ToolInfo(
        name="pyav",
        path=getattr(av, "__file__", None),
        version=version,
        availability=Availability.AVAILABLE,
    )


def _probe_libde265() -> ToolInfo:
    """探测 libde265（HEVC 逐块分析用）。

    区分三态：库缺失 / 库存在但无 QP 补丁 / 完全可用。
    中间那态很重要 —— 未打补丁的系统 libde265 能给 CB/PB/TU，
    只是拿不到 QP，此时应部分降级而非全盘不可用。
    """
    from video_analyzer.adapters.libde265 import bindings

    try:
        lib = bindings.load()
    except bindings.Libde265Error as exc:
        return ToolInfo(
            name="libde265",
            path=None,
            version=None,
            availability=Availability.TOOL_MISSING,
            detail_zh=f"{exc.message_zh}（运行 scripts/build_libde265.sh 构建）",
        )

    detail = ""
    if not lib.has_qp_export:
        detail = (
            "库未打 QP 导出补丁 —— 逐块 QP 不可用，"
            "请用 scripts/build_libde265.sh 重新构建"
        )
    return ToolInfo(
        name="libde265",
        path=str(lib.path),
        version=lib.version,
        availability=Availability.AVAILABLE,
        detail_zh=detail,
    )


def _probe_libaom_inspect() -> ToolInfo:
    """探测 libaom 的 inspect（AV1 逐块分析用）。

    与 libde265 不同，这是**子进程**形态，故只验可执行性而非加载库。

    **不报版本**：inspect 没有 `--version`，版本信息在解码输出的
    `configString` 字段里 —— 那要真解一个流才拿得到，探测阶段不该做。
    如实留 None 而非猜（章程 I.1）。
    """
    from video_analyzer.adapters.libaom import blockdata

    try:
        path = blockdata.find_inspect()
    except blockdata.InspectUnavailable as exc:
        return ToolInfo(
            name="libaom-inspect",
            path=None,
            version=None,
            availability=Availability.TOOL_MISSING,
            detail_zh=exc.message_zh,
        )

    # 确认能真正启动 —— 文件存在且有执行位仍可能因架构不符而跑不起来
    try:
        proc = subprocess.run(
            [str(path)], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return ToolInfo(
            name="libaom-inspect",
            path=str(path),
            version=None,
            availability=Availability.PROBE_FAILED,
            detail_zh=f"无法启动 inspect：{exc}",
        )

    # 无参数调用会打用法说明并以非零码退出 —— 那正是「能跑」的证据
    if "Usage" not in (proc.stdout + proc.stderr):
        return ToolInfo(
            name="libaom-inspect",
            path=str(path),
            version=None,
            availability=Availability.PROBE_FAILED,
            detail_zh="inspect 未输出预期的用法说明，可能不是 libaom 的 inspect",
        )

    return ToolInfo(
        name="libaom-inspect",
        path=str(path),
        version=None,
        availability=Availability.AVAILABLE,
        detail_zh="版本需解码时从 configString 取，探测阶段不可得",
    )


_VTM_VERSION_RE = re.compile(r"VTM\s+Decoder\s+Version\s+(\S+)")


def _probe_vtm() -> ToolInfo:
    """探测 VTM 的 DecoderApp（VVC 逐块分析用）。

    子进程形态（同 libaom inspect）。与它不同的是**必须验证
    tracing 是否编入** —— 未开 `ENABLE_TRACING` 的 VTM 跑得通
    但不产出任何统计，逐块分析会静默失败（research §8.2）。
    `--help` 的版本横幅同时给出版本号与 `[ENABLE_TRACING]` 标记，
    一次调用即可两项都验。
    """
    from video_analyzer.adapters.vtm import blockdata

    try:
        path = blockdata.find_decoder()
    except blockdata.VtmUnavailable as exc:
        return ToolInfo(
            name="vtm-decoder",
            path=None,
            version=None,
            availability=Availability.TOOL_MISSING,
            detail_zh=exc.message_zh,
        )

    try:
        proc = subprocess.run(
            [str(path), "--help"],
            capture_output=True, text=True, timeout=20, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return ToolInfo(
            name="vtm-decoder",
            path=str(path),
            version=None,
            availability=Availability.PROBE_FAILED,
            detail_zh=f"无法启动 DecoderApp：{exc}",
        )

    banner = proc.stdout + proc.stderr
    m = _VTM_VERSION_RE.search(banner)
    version = m.group(1) if m else None

    if "ENABLE_TRACING" not in banner:
        return ToolInfo(
            name="vtm-decoder",
            path=str(path),
            version=version,
            availability=Availability.PROBE_FAILED,
            detail_zh=(
                "该 VTM 未开启 ENABLE_TRACING，无法产出 block statistics"
                "（跑得通但无输出）。请用 scripts/build_vtm.sh 重新构建。"
            ),
        )

    if version is None:
        return ToolInfo(
            name="vtm-decoder",
            path=str(path),
            version=None,
            availability=Availability.PROBE_FAILED,
            detail_zh="未识别出 VTM 版本横幅，可能不是 VTM 的 DecoderApp",
        )

    return ToolInfo(
        name="vtm-decoder",
        path=str(path),
        version=version,
        availability=Availability.AVAILABLE,
    )


def _probe_ffmpeg_tool(name: str) -> ToolInfo:
    path = shutil.which(name)
    if path is None:
        return ToolInfo(
            name=name,
            path=None,
            version=None,
            availability=Availability.TOOL_MISSING,
            detail_zh=f"PATH 中未找到 {name}",
        )
    version, err = _run_version(path)
    if version is None:
        return ToolInfo(
            name=name,
            path=path,
            version=None,
            availability=Availability.PROBE_FAILED,
            detail_zh=err,
        )
    major = int(version.split(".")[0])
    if major < MIN_FFMPEG_MAJOR:
        return ToolInfo(
            name=name,
            path=path,
            version=version,
            availability=Availability.VERSION_TOO_OLD,
            detail_zh=f"需要 {MIN_FFMPEG_MAJOR}.x 或更高，实测 {version}",
        )
    return ToolInfo(name=name, path=path, version=version, availability=Availability.AVAILABLE)


def probe() -> Registry:
    """探测外部工具并推导能力可用性。**本函数不抛异常。**"""
    tools = {name: _probe_ffmpeg_tool(name) for name in ("ffmpeg", "ffprobe")}
    tools["pyav"] = _probe_pyav()
    tools["libde265"] = _probe_libde265()
    tools["libaom-inspect"] = _probe_libaom_inspect()
    tools["vtm-decoder"] = _probe_vtm()

    caps: dict[Capability, CapabilityStatus] = {
        # 语法层是自研实现，恒可用 —— 这正是章程 II 分层的收益
        Capability.SYNTAX: CapabilityStatus(
            capability=Capability.SYNTAX,
            availability=Availability.AVAILABLE,
            provider=None,
            reason_zh="自研解析器，无外部依赖",
        )
    }

    ff, fp, pyav = tools["ffmpeg"], tools["ffprobe"], tools["pyav"]
    ffmpeg_ok = ff.ok and fp.ok
    ffmpeg_broken = ff if not ff.ok else fp

    # 容器解封装与像素解码只需 ffmpeg
    for cap in (Capability.DEMUX, Capability.DECODE):
        caps[cap] = (
            CapabilityStatus(
                capability=cap,
                availability=Availability.AVAILABLE,
                provider=f"ffmpeg {ff.version}",
            )
            if ffmpeg_ok
            else CapabilityStatus(
                capability=cap,
                availability=ffmpeg_broken.availability,
                provider=None,
                reason_zh=f"{ffmpeg_broken.name}：{ffmpeg_broken.detail_zh}",
            )
        )

    # 逐块能力额外需要 PyAV —— side data 内容只能经 C 结构取得
    for cap in (Capability.BLOCK_MV, Capability.BLOCK_QP):
        if not ffmpeg_ok:
            caps[cap] = CapabilityStatus(
                capability=cap,
                availability=ffmpeg_broken.availability,
                provider=None,
                reason_zh=f"{ffmpeg_broken.name}：{ffmpeg_broken.detail_zh}",
            )
        elif not pyav.ok:
            caps[cap] = CapabilityStatus(
                capability=cap,
                availability=pyav.availability,
                provider=None,
                reason_zh=pyav.detail_zh,
            )
        else:
            caps[cap] = CapabilityStatus(
                capability=cap,
                availability=Availability.AVAILABLE,
                provider=f"ffmpeg {ff.version} + PyAV {pyav.version}",
            )

    # HEVC 逐块能力独立于 FFmpeg —— libde265 是进程内 C API，
    # 缺 ffmpeg 也能工作（只是拿不到 ES，但那是 DEMUX 的事）
    de265 = tools["libde265"]
    caps[Capability.HEVC_BLOCKS] = (
        CapabilityStatus(
            capability=Capability.HEVC_BLOCKS,
            availability=Availability.AVAILABLE,
            provider=f"libde265 {de265.version}",
        )
        if de265.ok
        else CapabilityStatus(
            capability=Capability.HEVC_BLOCKS,
            availability=de265.availability,
            provider=None,
            reason_zh=de265.detail_zh,
        )
    )
    # QP 需要补丁 —— 三态的第三态在此体现
    if not de265.ok:
        caps[Capability.HEVC_BLOCK_QP] = CapabilityStatus(
            capability=Capability.HEVC_BLOCK_QP,
            availability=de265.availability,
            provider=None,
            reason_zh=de265.detail_zh,
        )
    else:
        from video_analyzer.adapters.libde265 import bindings

        if bindings.qp_export_available():
            caps[Capability.HEVC_BLOCK_QP] = CapabilityStatus(
                capability=Capability.HEVC_BLOCK_QP,
                availability=Availability.AVAILABLE,
                provider=f"libde265 {de265.version}（含 QP 补丁）",
            )
        else:
            caps[Capability.HEVC_BLOCK_QP] = CapabilityStatus(
                capability=Capability.HEVC_BLOCK_QP,
                availability=Availability.VERSION_TOO_OLD,
                provider=None,
                reason_zh=de265.detail_zh or "库未打 QP 导出补丁",
            )

    # AV1 逐块能力：libaom 的 inspect（子进程形态，与 libde265 的 C API 不同）。
    # 同样独立于 ffmpeg —— 缺 inspect 时 AV1 的语法层与工具识别照常可用
    aom = tools["libaom-inspect"]
    caps[Capability.AV1_BLOCKS] = (
        CapabilityStatus(
            capability=Capability.AV1_BLOCKS,
            availability=Availability.AVAILABLE,
            # inspect 无 --version，故 provider 不带版本号（不猜）
            provider="libaom inspect",
        )
        if aom.ok
        else CapabilityStatus(
            capability=Capability.AV1_BLOCKS,
            availability=aom.availability,
            provider=None,
            reason_zh=aom.detail_zh,
        )
    )

    # VVC 逐块能力：VTM 的 DecoderApp（子进程 + 文本 trace）。
    # 与前三者同样独立 —— 缺 VTM 时 VVC 的语法层与 40+ 项工具识别照常可用
    vtm = tools["vtm-decoder"]
    caps[Capability.VVC_BLOCKS] = (
        CapabilityStatus(
            capability=Capability.VVC_BLOCKS,
            availability=Availability.AVAILABLE,
            provider=f"VTM {vtm.version}",
        )
        if vtm.ok
        else CapabilityStatus(
            capability=Capability.VVC_BLOCKS,
            availability=vtm.availability,
            provider=None,
            reason_zh=vtm.detail_zh,
        )
    )

    return Registry(tools=tools, capabilities=caps)
