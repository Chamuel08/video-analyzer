"""GUI 启动（T073、FR-044、SC-011）。

**启动期不因外部工具缺失而失败** —— 探测结果传给主窗口，
由它以非阻塞方式提示受影响能力。语法层分析在任何情况下都可用。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    from PySide6.QtWidgets import QApplication

    from video_analyzer.adapters.registry import probe
    from video_analyzer.gui.main_window import MainWindow

    args = list(argv if argv is not None else sys.argv[1:])

    app = QApplication.instance() or QApplication(["video-analyzer"])

    # 探测在建窗口前做 —— 窗口需要它来决定提示内容。
    # probe() 保证不抛异常（章程 IV.2）。
    registry = probe()

    window = MainWindow(registry=registry)
    window.show()

    if args:
        path = Path(args[0])
        if path.exists():
            window.open_file(path)
        else:
            print(f"文件不存在：{path}", file=sys.stderr)

    return app.exec()
