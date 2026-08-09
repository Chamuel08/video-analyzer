"""架构扩展性验收（v0.2 SC-204/206）。

**这组测试度量的是抽象质量，不是功能** —— 它们回答一个问题：
「v0.1 建立的抽象，接入新标准时需要改多少既有代码？」

v0.2 的实测答案：`gui/` 零改动，`core/` 68 行，`adapters/base` 零改动。
这些测试把该结果固化，防止 v0.3/v0.4 时悄悄退化成一堆 if-else。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "video_analyzer"


def _files(*subdirs: str) -> list[Path]:
    out: list[Path] = []
    for sub in subdirs:
        out.extend(sorted((SRC / sub).rglob("*.py")))
    return out


def _codec_literals(path: Path) -> list[tuple[int, str]]:
    """找出文件里出现的具体标准名字面量（不含注释与 docstring）。"""
    tree = ast.parse(path.read_text(), filename=str(path))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)):
            doc = ast.get_docstring(node, clean=False)
            if doc is not None and node.body:
                first = node.body[0]
                if isinstance(first, ast.Expr):
                    docstrings.add(id(first.value))

    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        if id(node) in docstrings:
            continue
        low = node.value.lower()
        if low in ("h264", "hevc", "h265", "av1", "vvc", "h266"):
            out.append((node.lineno, node.value))
    return out


# ============================================ SC-206：adapter 协议


def test_adapter_protocol_has_no_subprocess_concepts():
    """协议签名不得出现子进程概念。

    这是 SC-206 的实质：HEVC 的 provider 是 ctypes 绑定，
    若协议里有 cmd/argv/timeout/tmpdir 这类参数，它就没法实现。
    """
    tree = ast.parse((SRC / "adapters" / "base.py").read_text())
    forbidden = {"cmd", "argv", "timeout", "tmpdir", "tmp_dir", "executable", "shell"}
    offenders = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            names = {a.arg for a in node.args.args} | {
                a.arg for a in node.args.kwonlyargs
            }
            bad = names & forbidden
            if bad:
                offenders.append(f"{node.name}({sorted(bad)})")
    assert not offenders, (
        "adapters/base 协议泄漏了子进程概念，C API 形态的 adapter 无法实现："
        f"{offenders}"
    )


def test_both_block_providers_satisfy_protocol():
    """四个形态完全不同的 provider 满足同一协议。

    * FFmpeg —— 子进程 + PyAV 读 side data
    * libde265 —— 进程内 ctypes C API
    * libaom inspect —— 子进程 + JSON
    * VTM —— 子进程 + VTMBMS 文本 trace

    这是 v0.1「adapter 不能假定子进程形态」那条约束的兑现。
    """
    from video_analyzer.adapters.base import BlockDataProvider
    from video_analyzer.adapters.ffmpeg.blockdata import FfmpegBlockDataProvider
    from video_analyzer.adapters.libaom.blockdata import LibaomBlockDataProvider
    from video_analyzer.adapters.libde265.blockdata import Libde265BlockDataProvider
    from video_analyzer.adapters.vtm.blockdata import VtmBlockDataProvider

    for cls in (
        FfmpegBlockDataProvider,
        Libde265BlockDataProvider,
        LibaomBlockDataProvider,
        VtmBlockDataProvider,
    ):
        inst = cls(Path("/dev/null"))
        assert isinstance(inst, BlockDataProvider), f"{cls.__name__} 不满足协议"
        assert inst.codec, f"{cls.__name__} 未声明 codec"


def test_vvc_dual_tree_api_stays_out_of_protocol():
    """双树取数**不得**进 BlockDataProvider 协议（SC-206）。

    `get_chroma_blocks` 是 VVC 独有的概念 —— 进协议会让其余三个
    标准背上一个空实现。上层按能力（hasattr）判断是否调用。
    """
    from video_analyzer.adapters.base import BlockDataProvider

    assert not hasattr(BlockDataProvider, "get_chroma_blocks")
    assert not hasattr(BlockDataProvider, "get_geometry")


def test_core_dispatches_new_capabilities_by_hasattr_not_codec():
    """`core/` 分发 VVC 特有能力时**按能力而非按 codec**。

    v0.4 的 `core/`+`gui/` 改动 325 行，超了 SC-204 的 200 行预算
    （plan 的 Complexity Tracking 有归因）。但真正该守的不变量是
    「不随标准增长的 if-else」—— 故此处锁住分发方式：
    `blocks_for_overlay` / `chroma_blocks` 里不得出现 codec 字面量。

    若有人把它们改成 `if codec == "vvc"`，加第五个标准时就要再改一次。
    """
    import inspect
    import textwrap

    from video_analyzer.core.session import AnalysisSession

    for name in ("blocks_for_overlay", "chroma_blocks"):
        fn = getattr(AnalysisSession, name)
        src = textwrap.dedent(inspect.getsource(fn))
        # 走 AST 而非字符串搜索 —— 说明性的 docstring 里会提到
        # 「不要写 if codec == "vvc"」，那不是真的分支
        tree = ast.parse(src)
        literals = {
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value in ("h264", "hevc", "av1", "vvc")
        }
        assert not literals, (
            f"{name} 里出现了 codec 字面量 {literals} —— 应按能力分发"
        )
        assert "hasattr" in src or "getattr" in src


# ============================================ SC-204：改动局部化


def test_gui_contains_no_codec_specific_logic():
    """**gui/ 不得出现任何具体标准的名字。**

    v0.2 的实测结果是零 —— GUI 完全通过 session/models 工作，
    不知道自己在显示 H.264 还是 HEVC。
    这条守住了，v0.3/v0.4 接入时 GUI 就不用动。
    """
    offenders = []
    for f in _files("gui"):
        hits = _codec_literals(f)
        if hits:
            rel = f.relative_to(SRC)
            offenders.append(f"{rel}: {hits[:3]}")
    assert not offenders, (
        "gui/ 出现了标准特有的分支 —— 应通过 session 抽象访问：\n  "
        + "\n  ".join(offenders)
    )


def test_core_codec_branches_are_bounded():
    """core/ 允许少量 codec 分支，但必须有限且集中。

    v0.2 实测 4 处（session 的 provider 选择与 slice 补充、
    index_builder 的 IRAP 判定）。设上限 12 是留余量给 v0.3/v0.4，
    超过就说明该把逻辑推到 syntax/registry 或 adapters 里了。
    """
    hits = []
    for f in _files("core"):
        for line, value in _codec_literals(f):
            hits.append(f"{f.relative_to(SRC)}:{line} {value!r}")
    assert len(hits) <= 12, (
        f"core/ 的 codec 分支过多（{len(hits)} 处）—— "
        f"应集中到 syntax/registry 或 adapters：\n  " + "\n  ".join(hits)
    )


def test_core_depends_on_syntax_registry_not_concrete_codecs():
    """core/ 只能通过 registry 访问语法层，不得直接 import 某个标准。

    这是 SC-204 能达成的机制保证 —— 若 core 直接 import
    syntax.hevc.parser，每加一个标准都要改 core。
    """
    offenders = []
    for f in _files("core"):
        tree = ast.parse(f.read_text())
        for node in ast.walk(tree):
            mod = None
            if isinstance(node, ast.ImportFrom):
                mod = node.module
            elif isinstance(node, ast.Import):
                mod = node.names[0].name
            if not mod:
                continue
            for codec in ("h264", "hevc", "av1", "vvc"):
                if f"syntax.{codec}" in mod:
                    offenders.append(f"{f.relative_to(SRC)} -> {mod}")
    assert not offenders, (
        "core/ 直接依赖了具体标准的语法层，应改走 syntax/registry：\n  "
        + "\n  ".join(offenders)
    )


def test_syntax_registry_covers_all_implemented_codecs():
    """registry 必须覆盖所有已实现的标准 —— 漏注册会导致运行时才发现。"""
    from video_analyzer.syntax import registry

    implemented = {
        d.name for d in (SRC / "syntax").iterdir()
        if d.is_dir() and (d / "parser.py").exists()
    }
    registered = set(registry.supported_codecs())
    assert implemented == registered, (
        f"已实现 {implemented} 但注册了 {registered}"
    )


def test_tools_common_shared_by_all_codecs():
    """工具识别的 varies 判定必须只有一处实现（FR-016）。

    每个标准各写一遍的话，四个标准会有四种 varies 行为。
    """
    users = []
    for f in _files("syntax"):
        if "tools.py" not in f.name:
            continue
        if "tools_common" in f.read_text():
            users.append(f.relative_to(SRC).parts[-2])
    assert len(users) >= 2, f"tools_common 未被共用，仅 {users}"
