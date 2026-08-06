"""分层隔离的自动化门禁（章程 II / IV / V）。

这些约束是架构的骨架。用 AST 扫描而非人工审查，因为一次意外的 import
就能让「缺 FFmpeg 也能分析语法」这类保证悄悄失效。

违反时的处理不是加白名单，而是修代码 —— 或者在对应 feature 的
plan.md 的 Complexity Tracking 里记录豁免理由。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "video_analyzer"


def _module_name(path: Path) -> str:
    rel = path.relative_to(SRC).with_suffix("")
    parts = [p for p in rel.parts if p != "__init__"]
    return ".".join(["video_analyzer", *parts])


def _imports(path: Path) -> list[str]:
    """该文件 import 的全部模块名（含 from ... import 的模块部分）。"""
    tree = ast.parse(path.read_text(), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.level == 0:
                names.append(node.module)
    return names


def _files_under(*subdirs: str) -> list[Path]:
    out: list[Path] = []
    for sub in subdirs:
        out.extend(sorted((SRC / sub).rglob("*.py")))
    return out


def _all_files() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


# ------------------------------------------------- 章程 II：语法/像素分离


def test_syntax_does_not_import_adapters():
    """语法层不得依赖外部工具 —— 这是「坏流也能分析」的前提。"""
    offenders = []
    for f in _files_under("syntax"):
        bad = [i for i in _imports(f) if "video_analyzer.adapters" in i]
        if bad:
            offenders.append(f"{_module_name(f)} -> {bad}")
    assert not offenders, (
        "syntax/ 不得 import adapters/（章程 II.1）：\n  " + "\n  ".join(offenders)
    )


def test_syntax_does_not_import_gui_or_core():
    offenders = []
    for f in _files_under("syntax"):
        bad = [
            i
            for i in _imports(f)
            if "video_analyzer.gui" in i or "video_analyzer.core" in i
        ]
        if bad:
            offenders.append(f"{_module_name(f)} -> {bad}")
    assert not offenders, "syntax/ 只应依赖 models/：\n  " + "\n  ".join(offenders)


def test_models_import_nothing_from_upper_layers():
    """models/ 是最底层，不得依赖任何上层包。"""
    forbidden = ("syntax", "demux", "adapters", "core", "export", "cli", "gui")
    offenders = []
    for f in _files_under("models"):
        bad = [
            i
            for i in _imports(f)
            if any(f"video_analyzer.{p}" in i for p in forbidden)
        ]
        if bad:
            offenders.append(f"{_module_name(f)} -> {bad}")
    assert not offenders, "models/ 不得依赖上层：\n  " + "\n  ".join(offenders)


# ------------------------------------------------- 章程 IV：adapter 隔离


SUBPROCESS_MODULES = ("subprocess", "os.system", "asyncio.subprocess")


def test_subprocess_only_in_adapters():
    """子进程调用只允许出现在 adapters/ 下（章程 IV.1）。"""
    offenders = []
    for f in _all_files():
        rel = f.relative_to(SRC)
        if rel.parts and rel.parts[0] == "adapters":
            continue
        bad = [i for i in _imports(f) if i in SUBPROCESS_MODULES]
        if bad:
            offenders.append(f"{_module_name(f)} -> {bad}")
    assert not offenders, (
        "子进程调用只能在 adapters/ 内（章程 IV.1）：\n  " + "\n  ".join(offenders)
    )


def test_ffmpeg_invocations_confined_to_adapters():
    """构造 ffmpeg 命令行只允许在 adapters/ 内（章程 IV.1）。

    判据是「字面量出现在列表/元组里」—— 那是构造 argv 的形态。
    仅作为配置字段名、dict 键或 getattr 参数出现的不算违规
    （如 core/config.py 的 ToolPaths.ffmpeg 是配置项，不是调用）。
    """
    offenders = []
    for f in _all_files():
        rel = f.relative_to(SRC)
        if rel.parts and rel.parts[0] == "adapters":
            continue
        tree = ast.parse(f.read_text(), filename=str(f))
        hits = set()
        for node in ast.walk(tree):
            # argv 构造的典型形态：["ffmpeg", "-i", ...]
            if isinstance(node, (ast.List, ast.Tuple)):
                for elt in node.elts:
                    if (
                        isinstance(elt, ast.Constant)
                        and isinstance(elt.value, str)
                        and elt.value.lower() in ("ffmpeg", "ffprobe")
                    ):
                        hits.add(elt.value)
        if hits:
            offenders.append(f"{_module_name(f)} -> {sorted(hits)}")
    assert not offenders, (
        "构造 ffmpeg 命令行只能在 adapters/ 内（章程 IV.1）：\n  "
        + "\n  ".join(offenders)
    )


ADAPTER_PROTOCOL_FORBIDDEN = {
    "cmd",
    "argv",
    "args",
    "timeout",
    "tmpdir",
    "tmp_dir",
    "temp_dir",
    "cwd",
    "executable",
}


def test_adapter_base_protocol_has_no_subprocess_concepts():
    """adapters/base.py 的公开签名不得泄漏子进程概念。

    理由（plan.md「逐块 adapter 接口的前瞻性约束」第 1 条）：
    v0.2 的 HEVC adapter 是 ctypes 绑定 C API 而非子进程。
    若协议里出现命令行/超时/临时目录，v0.2 就得重构 adapters/base。
    """
    base = SRC / "adapters" / "base.py"
    if not base.exists():
        pytest.skip("adapters/base.py 尚未创建（T029b）")

    tree = ast.parse(base.read_text(), filename=str(base))
    offenders = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("_"):
                continue
            params = {a.arg for a in node.args.args + node.args.kwonlyargs}
            bad = params & ADAPTER_PROTOCOL_FORBIDDEN
            if bad:
                offenders.append(f"{node.name}({', '.join(sorted(bad))})")
    assert not offenders, (
        "adapters/base.py 协议签名含子进程概念：\n  " + "\n  ".join(offenders)
    )


# ----------------------------------------------------- 章程 V：薄 GUI


def test_core_cli_export_do_not_import_gui():
    """依赖方向单向：gui/ 可以用 core/，反之禁止（章程 V.1）。"""
    offenders = []
    for f in _files_under("core", "cli", "export", "syntax", "demux", "adapters", "models"):
        bad = [i for i in _imports(f) if "video_analyzer.gui" in i]
        if bad:
            offenders.append(f"{_module_name(f)} -> {bad}")
    assert not offenders, (
        "非 GUI 层不得 import gui/（章程 V.1）：\n  " + "\n  ".join(offenders)
    )


def test_no_qt_imports_outside_gui():
    """Qt 只能出现在 gui/ —— 保证 headless 环境下核心功能可用。"""
    offenders = []
    for f in _all_files():
        rel = f.relative_to(SRC)
        if rel.parts and rel.parts[0] == "gui":
            continue
        bad = [
            i
            for i in _imports(f)
            if i.startswith(("PySide6", "PyQt", "pyqtgraph"))
        ]
        if bad:
            offenders.append(f"{_module_name(f)} -> {bad}")
    assert not offenders, (
        "Qt/pyqtgraph 只能在 gui/ 内（章程 V）：\n  " + "\n  ".join(offenders)
    )


def test_cli_does_not_import_qt_transitively_at_module_level():
    """``va`` 命令必须在无 PySide6 的环境可用。

    CLI 模块顶层不得出现 Qt import；GUI 相关 import 应在函数内延迟执行。
    """
    for f in _files_under("cli"):
        tree = ast.parse(f.read_text(), filename=str(f))
        for node in tree.body:  # 只看顶层
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                mod = (
                    node.module
                    if isinstance(node, ast.ImportFrom)
                    else node.names[0].name
                )
                assert not (mod or "").startswith(
                    ("PySide6", "PyQt", "pyqtgraph", "video_analyzer.gui")
                ), f"{_module_name(f)} 顶层 import 了 GUI 依赖：{mod}"


# ------------------------------------------------------------- 结构自检


def test_every_package_has_init():
    """漏掉 __init__.py 会让 setuptools 打包时静默丢包。"""
    missing = [
        str(d.relative_to(SRC))
        for d in SRC.rglob("*")
        if d.is_dir() and not d.name.startswith("__") and not (d / "__init__.py").exists()
    ]
    assert not missing, f"缺少 __init__.py：{missing}"
