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
