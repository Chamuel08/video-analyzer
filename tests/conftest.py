"""共享测试固件。

测试码流由 ``scripts/gen_fixtures.py`` 生成（章程 VII.2：不依赖外网下载）。
未生成时，依赖 fixture 的测试会 skip 而非 fail —— 便于在无 ffmpeg 的环境
仍能跑纯单元测试。
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures"
CONTRACT_DIR = REPO_ROOT / "specs" / "001-avc-core-mvp" / "contracts"


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture(scope="session")
def fixture_dir() -> Path:
    return FIXTURE_DIR


@pytest.fixture(scope="session")
def contract_dir() -> Path:
    """JSON Schema 与格式约定文档所在目录。"""
    return CONTRACT_DIR


@pytest.fixture(scope="session")
def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


@pytest.fixture
def fixture_path(fixture_dir: Path):
    """按名取测试码流；不存在则 skip 并提示生成命令。"""

    def _get(name: str) -> Path:
        p = fixture_dir / name
        if not p.exists():
            pytest.skip(
                f"缺少测试码流 {name}；请先运行 "
                "python scripts/gen_fixtures.py --out tests/fixtures/"
            )
        return p

    return _get


def pytest_addoption(parser):
    parser.addoption(
        "--serial",
        action="store_true",
        default=False,
        help="跑 serial 标记的挂钟延迟测试（须独占机器，见 pytest_collection_modifyitems）",
    )


def pytest_collection_modifyitems(config, items):
    """为带 needs_ffmpeg / needs_gui / serial 标记的测试自动加 skip 条件。"""
    has_ffmpeg = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
    skip_ffmpeg = pytest.mark.skip(reason="PATH 中无 ffmpeg/ffprobe")

    # serial：量的是挂钟延迟（如 SC-002 的 2s 跳转预算），与机器负载强相关。
    # 与其他 600+ 个测试同进程跑时，CPU 被抢占会让实测值涨一个量级
    # （实测 0.47s → 7.4s）而误报退化。
    #
    # 阈值刻意不放宽 —— 那会让验收标准形同失效。改为默认 skip，
    # 用 `pytest --serial -m serial` 在空闲机器上单独跑。
    skip_serial = pytest.mark.skip(
        reason="挂钟延迟测试须独占机器：用 pytest --serial -m serial 单独跑"
    )
    run_serial = config.getoption("--serial")

    for item in items:
        if "needs_ffmpeg" in item.keywords and not has_ffmpeg:
            item.add_marker(skip_ffmpeg)
        if "serial" in item.keywords and not run_serial:
            item.add_marker(skip_serial)
