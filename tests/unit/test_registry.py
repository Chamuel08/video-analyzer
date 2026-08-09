"""registry 探测与降级（章程 IV.2/IV.3、FR-044、SC-011）。

核心断言：**工具缺失时 probe() 不抛异常，且语法层仍报告可用。**
这是「缺 FFmpeg 也能启动」的单元级保证。
"""

from __future__ import annotations

import pytest

from video_analyzer.adapters import registry as reg_mod
from video_analyzer.adapters.registry import (
    Availability,
    Capability,
    probe,
)


def test_probe_never_raises_with_empty_path(monkeypatch):
    """PATH 为空时 probe() 必须正常返回而非抛异常。"""
    monkeypatch.setenv("PATH", "")
    reg = probe()  # 不应抛异常
    assert reg.tools["ffmpeg"].availability is Availability.TOOL_MISSING
    assert reg.tools["ffprobe"].availability is Availability.TOOL_MISSING


def test_syntax_capability_always_available(monkeypatch):
    """语法层是自研实现，无论外部工具状态如何都必须可用（章程 II）。"""
    monkeypatch.setenv("PATH", "")
    reg = probe()
    assert reg.has(Capability.SYNTAX)
    assert reg.status(Capability.SYNTAX).provider is None


def test_external_capabilities_degrade_without_ffmpeg(monkeypatch):
    monkeypatch.setenv("PATH", "")
    reg = probe()
    for cap in (
        Capability.DEMUX,
        Capability.DECODE,
        Capability.BLOCK_MV,
        Capability.BLOCK_QP,
    ):
        status = reg.status(cap)
        assert not status.ok
        assert status.availability is Availability.TOOL_MISSING
        # 章程 I：不可用必须带可读原因，不能静默
        assert status.reason_zh, f"{cap} 缺少中文原因说明"


def test_unavailable_lists_only_broken(monkeypatch):
    monkeypatch.setenv("PATH", "")
    reg = probe()
    missing = reg.unavailable()
    assert len(missing) == 4  # 四项外部能力
    assert Capability.SYNTAX not in {s.capability for s in missing}


def test_all_capabilities_present_in_result():
    """probe() 必须覆盖 Capability 枚举全部成员，避免 status() 抛 KeyError。"""
    reg = probe()
    assert set(reg.capabilities) == set(Capability)


def test_version_too_old_is_distinct_from_missing(monkeypatch):
    """版本过低与工具缺失是不同状态 —— UI 提示文案不同。"""
    monkeypatch.setattr(reg_mod, "MIN_FFMPEG_MAJOR", 999)
    reg = probe()
    if reg.tools["ffmpeg"].path is None:
        pytest.skip("本机无 ffmpeg，无法验证版本判定")
    assert reg.tools["ffmpeg"].availability is Availability.VERSION_TOO_OLD
    assert "999" in reg.tools["ffmpeg"].detail_zh


def test_probe_failure_when_tool_is_not_executable(monkeypatch, tmp_path):
    """PATH 中有同名文件但不是可执行的 ffmpeg —— 须报 PROBE_FAILED。"""
    fake = tmp_path / "ffmpeg"
    fake.write_text("#!/bin/sh\nexit 3\n")
    fake.chmod(0o755)
    (tmp_path / "ffprobe").write_text("#!/bin/sh\nexit 3\n")
    (tmp_path / "ffprobe").chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    reg = probe()
    assert reg.tools["ffmpeg"].availability is Availability.PROBE_FAILED
    assert not reg.has(Capability.DECODE)


@pytest.mark.needs_ffmpeg
def test_healthy_environment_reports_all_available():
    reg = probe()
    assert reg.tools["ffmpeg"].ok
    assert reg.tools["ffmpeg"].version is not None
    for cap in Capability:
        assert reg.has(cap), f"{cap} 不可用：{reg.status(cap).reason_zh}"


# ------------------------------------------- PyAV（逐块能力的额外依赖）


def test_pyav_probed_as_separate_tool():
    """逐块能力额外依赖 PyAV，须单独探测（章程 IV.2）。"""
    reg = probe()
    assert "pyav" in reg.tools


def test_block_capabilities_require_pyav(monkeypatch):
    """缺 PyAV 时逐块能力须报不可用，而非因 ffmpeg 可用就谎报可用。

    这是个真实修过的 bug：早期 registry 只探测 ffmpeg，
    导致缺 PyAV 时 doctor 仍显示逐块能力 ✓。
    """
    import sys
    from importlib.abc import MetaPathFinder

    class _Blocker(MetaPathFinder):
        def find_spec(self, name, path=None, target=None):
            if name == "av" or name.startswith("av."):
                raise ImportError("blocked")
            return None

    blocker = _Blocker()
    monkeypatch.setattr(sys, "meta_path", [blocker, *sys.meta_path])
    monkeypatch.delitem(sys.modules, "av", raising=False)

    reg = probe()
    assert not reg.tools["pyav"].ok
    assert not reg.has(Capability.BLOCK_MV)
    assert not reg.has(Capability.BLOCK_QP)
    assert "PyAV" in reg.status(Capability.BLOCK_MV).reason_zh
    # 但语法层与像素层不受影响
    assert reg.has(Capability.SYNTAX)


@pytest.mark.needs_ffmpeg
def test_decode_available_without_pyav(monkeypatch):
    """像素解码只需 ffmpeg —— 不应被 PyAV 缺失牵连。"""
    import sys
    from importlib.abc import MetaPathFinder

    class _Blocker(MetaPathFinder):
        def find_spec(self, name, path=None, target=None):
            if name == "av" or name.startswith("av."):
                raise ImportError("blocked")
            return None

    monkeypatch.setattr(sys, "meta_path", [_Blocker(), *sys.meta_path])
    monkeypatch.delitem(sys.modules, "av", raising=False)

    reg = probe()
    assert reg.has(Capability.DECODE)
    assert reg.has(Capability.DEMUX)


# ============================================ libaom inspect（AV1 逐块）


def test_libaom_probed_as_separate_tool():
    """libaom 的 inspect 须单独探测并出现在 doctor 清单里。

    这是个真实缺口：v0.3 接入 AV1 逐块分析后，registry 仍只探测
    ffmpeg/pyav/libde265 —— 用户装没装 libaom、AV1 逐块能不能用，
    `va doctor` 里完全看不出来，违背章程 IV.2。
    """
    reg = probe()
    assert "libaom-inspect" in reg.tools


def test_av1_blocks_capability_exists():
    reg = probe()
    assert Capability.AV1_BLOCKS in reg.capabilities


def test_libaom_reports_no_version_rather_than_guessing():
    """inspect 无 `--version`，版本须留 None 而非编一个（章程 I.1）。

    版本信息在解码输出的 configString 里，探测阶段拿不到 ——
    如实留空，并在 detail 里说明原因。
    """
    reg = probe()
    tool = reg.tools["libaom-inspect"]
    if not tool.ok:
        pytest.skip("本机未构建 inspect")
    assert tool.version is None
    assert "configString" in tool.detail_zh


def test_missing_inspect_degrades_only_av1_blocks(monkeypatch):
    """缺 inspect 时只有 AV1 逐块不可用，其余能力不受牵连（章程 IV.2）。"""
    from video_analyzer.adapters.libaom import blockdata

    def _missing(path=None):
        raise blockdata.InspectUnavailable(
            "未找到 libaom 的 inspect（运行 scripts/build_libaom.sh 构建）"
        )

    monkeypatch.setattr(blockdata, "find_inspect", _missing)

    reg = probe()
    assert not reg.tools["libaom-inspect"].ok
    assert reg.tools["libaom-inspect"].availability is Availability.TOOL_MISSING
    assert not reg.has(Capability.AV1_BLOCKS)
    # 缺失原因须给出可操作的指引
    assert "build_libaom" in reg.status(Capability.AV1_BLOCKS).reason_zh
    # AV1 的语法层与工具识别不依赖 inspect
    assert reg.has(Capability.SYNTAX)


def test_non_inspect_executable_is_probe_failed(monkeypatch, tmp_path):
    """路径指向的不是 inspect 时，须报 probe_failed 而非谎称可用。"""
    fake = tmp_path / "inspect"
    fake.write_text("#!/bin/sh\necho wrong tool\n")
    fake.chmod(0o755)

    from video_analyzer.adapters.libaom import blockdata

    monkeypatch.setattr(blockdata, "find_inspect", lambda path=None: fake)

    reg = probe()
    tool = reg.tools["libaom-inspect"]
    assert tool.availability is Availability.PROBE_FAILED
    assert not reg.has(Capability.AV1_BLOCKS)


# ==================================================== VTM（v0.4 VVC 逐块）


def test_probe_includes_vtm():
    reg = probe()
    assert "vtm-decoder" in reg.tools
    assert Capability.VVC_BLOCKS in reg.capabilities


def test_vtm_version_from_banner():
    """VTM 的版本横幅给得出版本号 —— 不像 inspect 只能留 None。"""
    reg = probe()
    tool = reg.tools["vtm-decoder"]
    if not tool.ok:
        pytest.skip("本机未构建 VTM")
    assert tool.version is not None
    assert reg.status(Capability.VVC_BLOCKS).provider.startswith("VTM ")


def test_missing_vtm_degrades_only_vvc_blocks(monkeypatch):
    """缺 VTM 时只有 VVC 逐块不可用（章程 IV.2）。

    VVC 的语法层与 40+ 项工具识别是自研实现，不依赖 VTM。
    """
    from video_analyzer.adapters.vtm import blockdata

    def _missing(path=None):
        raise blockdata.VtmUnavailable(
            "未找到 VTM 的 DecoderApp（运行 scripts/build_vtm.sh 构建）"
        )

    monkeypatch.setattr(blockdata, "find_decoder", _missing)

    reg = probe()
    assert reg.tools["vtm-decoder"].availability is Availability.TOOL_MISSING
    assert not reg.has(Capability.VVC_BLOCKS)
    assert "build_vtm" in reg.status(Capability.VVC_BLOCKS).reason_zh
    assert reg.has(Capability.SYNTAX)


def test_vtm_without_tracing_is_probe_failed(monkeypatch, tmp_path):
    """**未开 ENABLE_TRACING 的 VTM 跑得通但不产出统计** ——
    必须报 probe_failed 而非谎称可用，否则逐块分析静默失败
    （research §8.2 的实测坑）。
    """
    fake = tmp_path / "DecoderApp"
    fake.write_text(
        "#!/bin/sh\n"
        "echo 'VVCSoftware: VTM Decoder Version 24.0 [Mac OS X][64 bit]'\n"
    )
    fake.chmod(0o755)

    from video_analyzer.adapters.vtm import blockdata

    monkeypatch.setattr(blockdata, "find_decoder", lambda path=None: fake)

    reg = probe()
    tool = reg.tools["vtm-decoder"]
    assert tool.availability is Availability.PROBE_FAILED
    assert "ENABLE_TRACING" in tool.detail_zh
    assert not reg.has(Capability.VVC_BLOCKS)


def test_non_vtm_executable_is_probe_failed(monkeypatch, tmp_path):
    """路径指向的不是 VTM 时报 probe_failed。"""
    fake = tmp_path / "DecoderApp"
    fake.write_text("#!/bin/sh\necho 'ENABLE_TRACING but not vtm'\n")
    fake.chmod(0o755)

    from video_analyzer.adapters.vtm import blockdata

    monkeypatch.setattr(blockdata, "find_decoder", lambda path=None: fake)

    reg = probe()
    assert reg.tools["vtm-decoder"].availability is Availability.PROBE_FAILED
    assert not reg.has(Capability.VVC_BLOCKS)
