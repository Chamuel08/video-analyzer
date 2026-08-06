# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置。

用法（在仓库根目录）::

    pyinstaller packaging/video_analyzer.spec --noconfirm

产出 ``dist/码流分析器.app``（macOS）或 ``dist/video-analyzer/``（其它平台）。

**自包含**：PyAV 自带完整的 libav* 动态库，故 app 无需用户机器上有
ffmpeg。子进程后端会自动降级为不可用，PyAV 后端接管全部功能
（见 adapters/backend.py）。

体积控制：我们只用 QtCore/QtGui/QtWidgets 三个 Qt 模块，
但 PySide6 默认打包全部 —— 其中 QtWebEngineCore 单个就 589MB。
下方 EXCLUDE_QT 列表把用不到的排除掉。
"""

import sys
from pathlib import Path

SPEC_DIR = Path(SPECPATH)
ROOT = SPEC_DIR.parent

# ---------------------------------------------------------------- 排除项

# 用不到的 Qt 模块。QtWebEngineCore 是体积大头（589MB）。
EXCLUDE_QT = [
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQml",
    "PySide6.QtQmlModels",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DExtras",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtLocation",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSpatialAudio",
    "PySide6.QtSql",
    "PySide6.QtStateMachine",
    "PySide6.QtTest",
    "PySide6.QtTextToSpeech",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtUiTools",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtNetworkAuth",
    "PySide6.QtHttpServer",
    "PySide6.QtGraphs",
]

# 其它不需要的重型包
EXCLUDE_OTHER = [
    "tkinter",
    "matplotlib",
    "IPython",
    "jupyter",
    "pytest",
    "pytest_qt",
    "jsonschema",
    "referencing",
    "setuptools",
    "pip",
    "PyQt5",
    "PyQt6",
    "PIL",
    "scipy",
    "pandas",
]

# ---------------------------------------------------------------- 分析

a = Analysis(
    [str(ROOT / "analyze.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=[],
    hiddenimports=[
        # 惰性 import 的模块 PyInstaller 静态分析看不到
        "video_analyzer.adapters.pyav.probe",
        "video_analyzer.adapters.pyav.extract",
        "video_analyzer.adapters.pyav.decode",
        "video_analyzer.adapters.ffmpeg.blockdata",
        "video_analyzer.syntax.h264.tools",
        "video_analyzer.core.overlay_builder",
        "video_analyzer.core.statistics",
        "video_analyzer.export.json_export",
        "video_analyzer.export.yuview_csv",
        "video_analyzer.export.png_export",
        "av",
        "pyqtgraph",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDE_QT + EXCLUDE_OTHER,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="video-analyzer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # GUI 应用，不开控制台窗口
    disable_windowed_traceback=False,
    argv_emulation=False,  # macOS：允许拖拽文件到图标打开
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="video-analyzer",
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="码流分析器.app",
        icon=None,
        bundle_identifier="com.videoanalyzer.app",
        info_plist={
            "CFBundleName": "码流分析器",
            "CFBundleDisplayName": "码流分析器",
            "CFBundleShortVersionString": "0.1.0",
            "NSHighResolutionCapable": True,
            # 支持从 Finder 打开码流文件
            "CFBundleDocumentTypes": [
                {
                    "CFBundleTypeName": "视频码流",
                    "CFBundleTypeRole": "Viewer",
                    "LSItemContentTypes": [
                        "public.mpeg-4",
                        "public.movie",
                        "public.data",
                    ],
                    "CFBundleTypeExtensions": [
                        "mp4", "mov", "ts", "mkv", "h264", "264", "avc",
                    ],
                }
            ],
        },
    )
