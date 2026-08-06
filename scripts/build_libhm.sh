#!/usr/bin/env bash
# 构建 libHMDecoder（v0.2 交叉验证基准，SC-205）。
#
# 这是**可选**依赖 —— 缺失时 HEVC 分析完全正常，只是无法做双源交叉验证。
# libHM 基于 HM 参考软件因而权威，但解码速度远低于 libde265，
# 故只用于验证不进交互路径。
#
# 需要三处补丁（packaging/patches/libhm-vector-accessors.patch）：
#
# 1. 导出 vector 的 size/item 访问器 —— libHMDEC_get_internal_info 返回
#    std::vector*，其内存布局是 libstdc++/libc++ 的实现细节，
#    语言绑定无法安全遍历
# 2. 修 get_picture 的差一错误 —— 上游用 `>` 而非 `>=` 判界，
#    readIdx == size() 时会解引用 end 迭代器导致段错误
#
# 另注：本项目的 build/linux/makefile 是 Linux 专用的
# （macOS clang 会把编译期的 -shared 当错误），故此处直接调编译器。

set -euo pipefail

REPO_URL="https://github.com/ChristianFeldmann/libHM.git"
BRANCH="master"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PATCH="$ROOT/packaging/patches/libhm-vector-accessors.patch"
DEST="${1:-$ROOT/vendor/libhm}"
WORK="$DEST/src"

case "$(uname -s)" in
    Darwin) LIBNAME="libHMDecoder.dylib" ;;
    Linux)  LIBNAME="libHMDecoder.so" ;;
    *)      LIBNAME="libHMDecoder.so" ;;
esac

echo "==> 目标: $DEST/$LIBNAME"
mkdir -p "$DEST"

if [ ! -d "$WORK/.git" ]; then
    echo "==> 克隆 libHM"
    git clone --depth 1 --branch "$BRANCH" "$REPO_URL" "$WORK"
fi

cd "$WORK"
echo "==> 应用补丁"
if git apply --check "$PATCH" 2>/dev/null; then
    git apply "$PATCH"
    echo "    已应用"
elif grep -q "libHMDEC_get_internal_info_size" source/App/libHMDecoder/libHMDecoder.h; then
    echo "    已存在，跳过"
else
    echo "错误：补丁无法应用。上游代码可能已变化。" >&2
    exit 1
fi

BUILD="$WORK/_build"
mkdir -p "$BUILD"
cd "$BUILD"

echo "==> 编译 libmd5（C，不能用 C++ 编译器 —— 符号名会不匹配）"
cc -O2 -fPIC -w -c "$WORK"/source/Lib/libmd5/*.c -o libmd5.o

echo "==> 编译 C++ 部分"
find "$WORK/source/Lib/TLibCommon" "$WORK/source/Lib/TLibDecoder" \
     "$WORK/source/App/libHMDecoder" -name "*.cpp" > srcs.txt
echo "    $(wc -l < srcs.txt | tr -d ' ') 个编译单元"

c++ -std=c++11 -O2 -fPIC -shared -w \
    -I"$WORK/source/Lib" -I"$WORK/source/App/libHMDecoder" \
    -DMSYS_UNIX_LARGEFILE -D_LARGEFILE64_SOURCE -D_FILE_OFFSET_BITS=64 \
    @srcs.txt libmd5.o -o "$LIBNAME"

cp "$LIBNAME" "$DEST/"
echo "==> 已安装: $DEST/$LIBNAME"

if command -v nm >/dev/null; then
    if nm -gU "$DEST/$LIBNAME" 2>/dev/null | grep -q "libHMDEC_get_internal_info_size"; then
        echo "    ✓ vector 访问器已导出"
    else
        echo "    ⚠ 未找到访问器符号" >&2
    fi
fi

echo
echo "完成。库路径可用环境变量 VIDEO_ANALYZER_LIBHM 覆盖。"
