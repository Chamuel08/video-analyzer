"""libHMDecoder 的 ctypes 绑定 —— **仅用于交叉验证**（v0.2 SC-205）。

libHM 基于 HM 参考软件，因而权威；但解码速度远低于 libde265，
故不进交互路径（章程 VI）。它的职责是回答一个问题：
「libde265 给出的逐块数据对不对？」

两个实现给出冲突值时按章程 I.4 同时展示并标注，不静默择一。
"""

from __future__ import annotations

import ctypes as C
import os
import platform
from enum import IntEnum
from pathlib import Path

_LIB_NAMES = {
    "Darwin": "libHMDecoder.dylib",
    "Linux": "libHMDecoder.so",
    "Windows": "libHMDecoder.dll",
}


class InfoType(IntEnum):
    """libHMDec_info_type（libHMDecoder.h:253）。"""

    CTU_SLICE_INDEX = 0
    CU_PREDICTION_MODE = 1
    CU_TRQ_BYPASS = 2
    CU_SKIP_FLAG = 3
    CU_PART_MODE = 4
    CU_INTRA_MODE_LUMA = 5
    CU_INTRA_MODE_CHROMA = 6
    CU_ROOT_CBF = 7
    PU_MERGE_FLAG = 8
    PU_MERGE_INDEX = 9
    PU_UNI_BI_PREDICTION = 10
    PU_REFERENCE_POC_0 = 11
    PU_MV_0 = 12
    PU_REFERENCE_POC_1 = 13
    PU_MV_1 = 14
    TU_CBF_Y = 15
    TU_CBF_CB = 16
    TU_CBF_CR = 17
    TU_COEFF_TR_SKIP = 18
    TU_COEFF_ENERGY_Y = 19
    TU_COEFF_ENERGY_CB = 20
    TU_COEFF_ENERGY_CR = 21


class BlockValue(C.Structure):
    """libHMDec_BlockValue（libHMDecoder.h:242）。

    注意 x/y/w/h 是 unsigned short 而非 int —— 结构体大小 16 字节，
    错用 int 会读出垃圾。
    """

    _fields_ = [
        ("x", C.c_ushort),
        ("y", C.c_ushort),
        ("w", C.c_ushort),
        ("h", C.c_ushort),
        ("value", C.c_int),
        ("value2", C.c_int),
    ]


class LibHMError(Exception):
    def __init__(self, message_zh: str) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh


def default_library_path() -> Path:
    name = _LIB_NAMES.get(platform.system(), "libHMDecoder.so")
    root = Path(__file__).resolve().parents[3].parent
    return root / "vendor" / "libhm" / name


def candidate_paths() -> list[Path]:
    out = []
    env = os.environ.get("VIDEO_ANALYZER_LIBHM")
    if env:
        out.append(Path(env))
    out.append(default_library_path())
    return out


class LibHM:
    """加载后的 libHM 句柄。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path, self._lib = _load(path)
        _declare(self._lib)

    @property
    def version(self) -> str:
        raw = self._lib.libHMDec_get_version()
        return raw.decode("utf8", "replace") if raw else "unknown"

    def new_decoder(self):
        h = self._lib.libHMDec_new_decoder()
        if not h:
            raise LibHMError("无法创建 libHM 解码器")
        return h

    def free_decoder(self, dec) -> None:
        if dec:
            self._lib.libHMDec_free_decoder(dec)

    def push_nal(self, dec, data: bytes, *, eof: bool = False):
        """推入一个 NAL 单元。

        :param data: **不含起始码但含 NAL 头**的载荷（API 契约）
        :return: (错误码, 是否新图像, 是否应取图像)

        后两个是**输出参数** —— 只有 check_output 为真时才可调
        get_picture，否则段错误（官方示例 libHMDecoder.h:43 的循环）。
        """
        buf = (C.c_ubyte * len(data)).from_buffer_copy(data)
        new_picture = C.c_bool(False)
        check_output = C.c_bool(False)
        rc = self._lib.libHMDec_push_nal_unit(
            dec, buf, len(data), eof,
            C.byref(new_picture), C.byref(check_output),
        )
        return rc, new_picture.value, check_output.value

    def get_picture(self, dec):
        return self._lib.libHMDec_get_picture(dec)

    def picture_size(self, pic) -> tuple[int, int]:
        return (
            self._lib.libHMDEC_get_picture_width(pic, 0),
            self._lib.libHMDEC_get_picture_height(pic, 0),
        )

    def internal_info(self, dec, pic, info_type: InfoType) -> list[BlockValue]:
        """取指定类型的逐块信息。

        返回的 vector 由库持有 —— 下次调用会覆盖，故此处立即拷出。
        """
        vec = self._lib.libHMDEC_get_internal_info(dec, pic, int(info_type))
        if not vec:
            return []
        size = self._lib.libHMDEC_get_internal_info_size(vec)
        out = []
        for i in range(size):
            bv = self._lib.libHMDEC_get_internal_info_item(vec, i)
            out.append(
                BlockValue(x=bv.x, y=bv.y, w=bv.w, h=bv.h, value=bv.value, value2=bv.value2)
            )
        return out

    def clear_internal_info(self, dec) -> None:
        self._lib.libHMDEC_clear_internal_info(dec)


def _load(path: Path | None):
    candidates = [path] if path else candidate_paths()
    errors = []
    for cand in candidates:
        if cand is None or not Path(cand).exists():
            errors.append(f"{cand}：不存在")
            continue
        try:
            return Path(cand), C.CDLL(str(cand))
        except OSError as exc:
            errors.append(f"{cand}：{exc}")
    raise LibHMError(
        "未找到可用的 libHMDecoder（仅交叉验证需要，缺失不影响 HEVC 分析）。"
        "构建方式见 scripts/build_libhm.sh。尝试过：" + "；".join(errors)
    )


def _declare(lib) -> None:
    lib.libHMDec_get_version.restype = C.c_char_p
    lib.libHMDec_new_decoder.restype = C.c_void_p
    lib.libHMDec_free_decoder.argtypes = [C.c_void_p]
    lib.libHMDec_push_nal_unit.argtypes = [
        C.c_void_p, C.c_void_p, C.c_int, C.c_bool,
        C.POINTER(C.c_bool), C.POINTER(C.c_bool),
    ]
    lib.libHMDec_push_nal_unit.restype = C.c_int
    lib.libHMDec_get_picture.argtypes = [C.c_void_p]
    lib.libHMDec_get_picture.restype = C.c_void_p
    for fn in ("libHMDEC_get_picture_width", "libHMDEC_get_picture_height"):
        getattr(lib, fn).argtypes = [C.c_void_p, C.c_int]
        getattr(lib, fn).restype = C.c_int
    lib.libHMDEC_get_internal_info.argtypes = [C.c_void_p, C.c_void_p, C.c_int]
    lib.libHMDEC_get_internal_info.restype = C.c_void_p
    lib.libHMDEC_clear_internal_info.argtypes = [C.c_void_p]

    # 两个 ctypes 友好的访问器（由我们的补丁加入）。
    # **必须声明 restype** —— _item 返回 16 字节结构体，
    # ctypes 默认按 int 处理会崩（这是实测踩过的坑）。
    lib.libHMDEC_get_internal_info_size.argtypes = [C.c_void_p]
    lib.libHMDEC_get_internal_info_size.restype = C.c_int
    lib.libHMDEC_get_internal_info_item.argtypes = [C.c_void_p, C.c_int]
    lib.libHMDEC_get_internal_info_item.restype = BlockValue


def available(path: Path | None = None) -> bool:
    try:
        _load(path)
    except LibHMError:
        return False
    return True
