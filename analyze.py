#!/usr/bin/env python3
"""GUI 入口。

用法::

    python analyze.py                 # 空窗口，从菜单打开文件
    python analyze.py path/to/in.mp4   # 直接打开

分析能力本身不依赖 GUI —— 若只需 headless 分析请用 ``va`` 命令
（见 specs/001-avc-core-mvp/contracts/cli-contract.md）。
"""

from __future__ import annotations

import sys


def main() -> int:
    try:
        from video_analyzer.gui.app import main as gui_main
    except ImportError as exc:  # pragma: no cover - 依赖缺失路径
        print(
            f"无法启动图形界面：{exc}\n"
            "GUI 依赖未安装。请执行  pip install -e '.[gui]'\n"
            "或使用命令行工具：va --help",
            file=sys.stderr,
        )
        return 5
    return gui_main(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
