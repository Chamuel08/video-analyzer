"""libde265 的 ctypes 绑定。

**与 v0.1 的 FFmpeg adapter 形态完全不同** —— 那个是子进程 + 解析输出，
这个是进程内 C API 调用。二者满足同一个 `BlockDataProvider` 协议，
这正是 plan「adapter 不能假定子进程形态」那条约束的检验（v0.2 SC-206）。

库需自行构建（`scripts/build_libde265.sh`）—— 因为逐块 QP 需要打补丁导出，
见 specs/002-hevc-analysis/research.md §4。
"""

from __future__ import annotations

import ctypes as C
import os
import platform
from pathlib import Path

# ---------------------------------------------------------------- 库定位

_LIB_NAMES = {
    "Darwin": "libde265.dylib",
    "Linux": "libde265.so",
    "Windows": "de265.dll",
}


def default_library_path() -> Path:
    """默认库位置：仓库内 vendor/libde265/。"""
    name = _LIB_NAMES.get(platform.system(), "libde265.so")
    root = Path(__file__).resolve().parents[3].parent
    return root / "vendor" / "libde265" / name


def candidate_paths() -> list[Path]:
    """按优先级列出候选路径。"""
    out: list[Path] = []
    env = os.environ.get("VIDEO_ANALYZER_LIBDE265")
    if env:
        out.append(Path(env))
    out.append(default_library_path())
    # 系统安装位置（未打补丁的话 QP 会不可用，但其余功能仍可用）
    name = _LIB_NAMES.get(platform.system(), "libde265.so")
    for prefix in ("/opt/homebrew/lib", "/usr/local/lib", "/usr/lib"):
        out.append(Path(prefix) / name)
    return out


class Libde265Error(Exception):
    def __init__(self, message_zh: str) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh


# ---------------------------------------------------------------- 常量

DE265_OK = 0

# de265_internals_param
SAVE_PREDICTION = 0
SAVE_RESIDUAL = 1
SAVE_TR_COEFF = 2


class Libde265:
    """加载后的库句柄，函数签名已声明。

    :param path: 库路径；None 表示按 candidate_paths 顺序尝试
    :raises Libde265Error: 找不到库或缺少 internals API
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path, self._lib = _load(path)
        self.has_qp_export = hasattr(self._lib, "de265_internals_get_QP_info")
        _declare(self._lib, self.has_qp_export)

    # ---------------------------------------------------------- 版本

    @property
    def version(self) -> str:
        try:
            raw = self._lib.de265_get_version()
        except Exception:  # noqa: BLE001
            return "unknown"
        return raw.decode("utf8", "replace") if raw else "unknown"

    # ---------------------------------------------------------- 解码器

    def new_decoder(self):
        handle = self._lib.de265_new_decoder()
        if not handle:
            raise Libde265Error("无法创建 libde265 解码器")
        return handle

    def free_decoder(self, dec) -> None:
        self._lib.de265_free_decoder(dec)

    def push_data(self, dec, data: bytes) -> None:
        self._lib.de265_push_data(dec, data, len(data), 0, None)

    def flush_data(self, dec) -> None:
        self._lib.de265_flush_data(dec)

    def decode(self, dec) -> int:
        more = C.c_int(0)
        return self._lib.de265_decode(dec, C.byref(more))

    def next_picture(self, dec):
        return self._lib.de265_get_next_picture(dec)

    def image_size(self, img) -> tuple[int, int]:
        return (
            self._lib.de265_get_image_width(img, 0),
            self._lib.de265_get_image_height(img, 0),
        )

    def set_internals_param(self, dec, param: int, value: bool) -> None:
        self._lib.de265_internals_set_parameter_bool(dec, param, 1 if value else 0)

    # ------------------------------------------------------ 布局查询

    def _layout(self, fn_name: str, img) -> tuple[int, int, int]:
        w, h, log2 = C.c_int(), C.c_int(), C.c_int()
        getattr(self._lib, fn_name)(img, C.byref(w), C.byref(h), C.byref(log2))
        return w.value, h.value, log2.value

    def ctb_layout(self, img) -> tuple[int, int, int]:
        return self._layout("de265_internals_get_CTB_Info_Layout", img)

    def cb_layout(self, img) -> tuple[int, int, int]:
        return self._layout("de265_internals_get_CB_Info_Layout", img)

    def pb_layout(self, img) -> tuple[int, int, int]:
        return self._layout("de265_internals_get_PB_Info_layout", img)

    def intra_dir_layout(self, img) -> tuple[int, int, int]:
        return self._layout("de265_internals_get_IntraDir_Info_layout", img)

    def tu_layout(self, img) -> tuple[int, int, int]:
        return self._layout("de265_internals_get_TUInfo_Info_layout", img)

    # ------------------------------------------------------ 数据提取

    def cb_info(self, img, count: int):
        """CB 信息数组（uint16 位域，见 research §3）。"""
        arr = (C.c_uint16 * count)()
        self._lib.de265_internals_get_CB_info(img, arr)
        return arr

    def qp_info(self, img, count: int):
        """逐 CB 单元的 QP。

        需要打过补丁的库（见 research §4）；未打补丁时返回 None，
        调用方须据此把 qp_granularity 标为 UNAVAILABLE（章程 I.1）。
        """
        if not self.has_qp_export:
            return None
        arr = (C.c_int8 * count)()
        self._lib.de265_internals_get_QP_info(img, arr)
        return arr

    def ctb_slice_index(self, img, count: int):
        arr = (C.c_uint16 * count)()
        self._lib.de265_internals_get_CTB_sliceIdx(img, arr)
        return arr

    def pb_info(self, img, count: int):
        """PB 运动信息。返回六个数组：refPOC0/1, x0/y0, x1/y1。"""
        arrays = [(C.c_int16 * count)() for _ in range(6)]
        self._lib.de265_internals_get_PB_info(img, *arrays)
        return tuple(arrays)

    def intra_dir_info(self, img, count: int):
        luma = (C.c_uint8 * count)()
        chroma = (C.c_uint8 * count)()
        self._lib.de265_internals_get_intraDir_info(img, luma, chroma)
        return luma, chroma

    def tu_info(self, img, count: int):
        arr = (C.c_uint8 * count)()
        self._lib.de265_internals_get_TUInfo_info(img, arr)
        return arr


# ---------------------------------------------------------------- 加载

_REQUIRED = (
    "de265_new_decoder",
    "de265_free_decoder",
    "de265_push_data",
    "de265_decode",
    "de265_get_next_picture",
    "de265_internals_get_CB_Info_Layout",
    "de265_internals_get_CB_info",
    "de265_internals_get_PB_info",
)


def _load(path: Path | None) -> tuple[Path, C.CDLL]:
    tried: list[str] = []
    for candidate in ([path] if path else candidate_paths()):
        if candidate is None or not candidate.exists():
            tried.append(f"{candidate}（不存在）")
            continue
        try:
            lib = C.CDLL(str(candidate))
        except OSError as exc:
            tried.append(f"{candidate}（加载失败：{exc}）")
            continue
        missing = [n for n in _REQUIRED if not hasattr(lib, n)]
        if missing:
            tried.append(
                f"{candidate}（缺少 internals API：{missing[0]} 等 {len(missing)} 个，"
                "可能不是 internal 分支构建的）"
            )
            continue
        return candidate, lib

    raise Libde265Error(
        "未找到可用的 libde265。请运行 scripts/build_libde265.sh 构建，"
        "或用环境变量 VIDEO_ANALYZER_LIBDE265 指定路径。\n  尝试过：\n    "
        + "\n    ".join(tried)
    )


def _declare(lib: C.CDLL, has_qp: bool) -> None:
    """声明函数签名。ctypes 默认返回 int，指针返回值必须显式声明。"""
    lib.de265_new_decoder.restype = C.c_void_p
    lib.de265_new_decoder.argtypes = []
    lib.de265_free_decoder.argtypes = [C.c_void_p]
    lib.de265_free_decoder.restype = C.c_int
    lib.de265_push_data.argtypes = [C.c_void_p, C.c_void_p, C.c_int, C.c_int64, C.c_void_p]
    lib.de265_push_data.restype = C.c_int
    lib.de265_flush_data.argtypes = [C.c_void_p]
    lib.de265_flush_data.restype = C.c_int
    lib.de265_decode.argtypes = [C.c_void_p, C.POINTER(C.c_int)]
    lib.de265_decode.restype = C.c_int
    lib.de265_get_next_picture.argtypes = [C.c_void_p]
    lib.de265_get_next_picture.restype = C.c_void_p
    lib.de265_get_image_width.argtypes = [C.c_void_p, C.c_int]
    lib.de265_get_image_width.restype = C.c_int
    lib.de265_get_image_height.argtypes = [C.c_void_p, C.c_int]
    lib.de265_get_image_height.restype = C.c_int

    if hasattr(lib, "de265_get_version"):
        lib.de265_get_version.restype = C.c_char_p
        lib.de265_get_version.argtypes = []

    lib.de265_internals_set_parameter_bool.argtypes = [C.c_void_p, C.c_int, C.c_int]
    lib.de265_internals_set_parameter_bool.restype = None

    layout_args = [C.c_void_p] + [C.POINTER(C.c_int)] * 3
    for name in (
        "de265_internals_get_CTB_Info_Layout",
        "de265_internals_get_CB_Info_Layout",
        "de265_internals_get_PB_Info_layout",
        "de265_internals_get_IntraDir_Info_layout",
        "de265_internals_get_TUInfo_Info_layout",
    ):
        getattr(lib, name).argtypes = layout_args
        getattr(lib, name).restype = None

    lib.de265_internals_get_CB_info.argtypes = [C.c_void_p, C.POINTER(C.c_uint16)]
    lib.de265_internals_get_CB_info.restype = None
    lib.de265_internals_get_CTB_sliceIdx.argtypes = [C.c_void_p, C.POINTER(C.c_uint16)]
    lib.de265_internals_get_CTB_sliceIdx.restype = None
    lib.de265_internals_get_PB_info.argtypes = [C.c_void_p] + [
        C.POINTER(C.c_int16)
    ] * 6
    lib.de265_internals_get_PB_info.restype = None
    lib.de265_internals_get_intraDir_info.argtypes = [
        C.c_void_p, C.POINTER(C.c_uint8), C.POINTER(C.c_uint8)
    ]
    lib.de265_internals_get_intraDir_info.restype = None
    lib.de265_internals_get_TUInfo_info.argtypes = [C.c_void_p, C.POINTER(C.c_uint8)]
    lib.de265_internals_get_TUInfo_info.restype = None

    if has_qp:
        lib.de265_internals_get_QP_info.argtypes = [C.c_void_p, C.POINTER(C.c_int8)]
        lib.de265_internals_get_QP_info.restype = None


_cached: Libde265 | None = None


def load(path: Path | None = None) -> Libde265:
    """加载库（进程内缓存）。"""
    global _cached
    if _cached is not None and path is None:
        return _cached
    lib = Libde265(path)
    if path is None:
        _cached = lib
    return lib


def available(path: Path | None = None) -> bool:
    """探测可用性。**不抛异常**（章程 IV.2）。"""
    try:
        load(path)
    except Libde265Error:
        return False
    return True


def qp_export_available(path: Path | None = None) -> bool:
    """库是否打了 QP 导出补丁。"""
    try:
        return load(path).has_qp_export
    except Libde265Error:
        return False
