#!/usr/bin/env bash
# 构建带 QP 导出补丁的 libde265（v0.2 HEVC 逐块分析用）。
#
# 为什么需要打补丁：libde265 的 internal 分支提供了 de265_internals_*
# 系列 API 取 CB/PB/TU/IntraDir 信息，但**不含 QP**。而 QP 就存在
# CB_ref_info.QP_Y 里（int8_t，非位域，且 set_QPY 用 SET_CB_BLK 填满整块），
# 只是没有导出函数。补丁加一个 de265_internals_get_QP_info。
#
# 详见 specs/002-hevc-analysis/research.md §4。
#
# 用法：
#   scripts/build_libde265.sh [安装目录]
# 默认安装到 vendor/libde265/

set -euo pipefail

REPO_URL="https://github.com/ChristianFeldmann/libde265.git"
BRANCH="internal"
# 固定 commit —— 这是个人 fork，有漂移风险（章程 IV.3）
COMMIT="26b3b253aa74e8057f8ac3e6697cb7ef41e2e21c"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PATCH="$ROOT/packaging/patches/libde265-export-qp.patch"
DEST="${1:-$ROOT/vendor/libde265}"
WORK="$DEST/src"

echo "==> 目标目录: $DEST"
mkdir -p "$DEST"

if [ ! -d "$WORK/.git" ]; then
    echo "==> 克隆 $BRANCH 分支"
    git clone --branch "$BRANCH" "$REPO_URL" "$WORK"
fi

cd "$WORK"
echo "==> 检出固定 commit $COMMIT"
git fetch --depth 50 origin "$BRANCH" 2>/dev/null || true
git checkout -q "$COMMIT" 2>/dev/null || {
    echo "错误：无法检出 $COMMIT —— 上游可能已重写历史。" >&2
    echo "      请核对 research.md 记录的 commit 并更新本脚本。" >&2
    exit 1
}

echo "==> 应用 QP 导出补丁"
if git apply --check "$PATCH" 2>/dev/null; then
    git apply "$PATCH"
    echo "    已应用"
elif grep -q "internals_get_QP_info" libde265/de265_internals.h; then
    echo "    已存在，跳过"
else
    echo "错误：补丁无法应用且 QP 导出不存在。" >&2
    echo "      上游代码可能已变化，需重新制作补丁。" >&2
    exit 1
fi

echo "==> CMake 配置"
# CMAKE_POLICY_VERSION_MINIMUM 是必需的 —— 该项目用了已废弃的策略版本，
# 新版 CMake 会直接拒绝配置
cmake -S . -B build \
    -DCMAKE_BUILD_TYPE=Release \
    -DBUILD_SHARED_LIBS=ON \
    -DCMAKE_POLICY_VERSION_MINIMUM=3.5 \
    >/dev/null

echo "==> 编译"
cmake --build build -j "$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 4)" 2>&1 \
    | grep -iE "error:" && { echo "编译失败" >&2; exit 1; } || true

# 找出产物（各平台后缀不同）
LIB=""
for candidate in \
    "build/libde265/libde265.dylib" \
    "build/libde265/libde265.so" \
    "build/libde265/libde265.dll" \
    "build/libde265/Release/de265.dll"
do
    [ -f "$candidate" ] && LIB="$candidate" && break
done

if [ -z "$LIB" ]; then
    echo "错误：未找到构建产物" >&2
    find build -name "libde265*" -o -name "de265*.dll" | head -5 >&2
    exit 1
fi

cp "$LIB" "$DEST/"
echo "==> 已安装: $DEST/$(basename "$LIB")"

echo "==> 验证 QP 导出符号"
if command -v nm >/dev/null; then
    if nm -gU "$DEST/$(basename "$LIB")" 2>/dev/null | grep -q "de265_internals_get_QP_info"; then
        echo "    ✓ de265_internals_get_QP_info 已导出"
    else
        echo "    ✗ QP 导出符号缺失 —— 补丁未生效" >&2
        exit 1
    fi
fi

echo
echo "完成。库路径可通过配置项 tools.libde265 指定，或放在默认位置："
echo "  $DEST/$(basename "$LIB")"
