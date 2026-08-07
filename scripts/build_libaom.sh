#!/usr/bin/env bash
# 构建带 inspection 的 libaom（v0.3 AV1 逐块分析用）。
#
# CONFIG_INSPECTION 默认关闭，必须显式开启才会编出 examples/inspect。
# 关闭编码器（CONFIG_AV1_ENCODER=0）能显著缩短构建 —— 我们只需解码侧。
#
# 详见 specs/003-av1-analysis/research.md §1。

set -euo pipefail

REPO_URL="${LIBAOM_REPO:-https://aomedia.googlesource.com/aom}"
MIRROR_URL="https://github.com/AOMediaCodec/libaom.git"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="${1:-$ROOT/vendor/libaom}"
WORK="$DEST/src"

echo "==> 目标: $DEST"
mkdir -p "$DEST"

if [ ! -d "$WORK/.git" ]; then
    echo "==> 克隆 libaom"
    git clone --depth 1 "$REPO_URL" "$WORK" 2>/dev/null || {
        echo "    上游不可达，改用 GitHub 镜像"
        git clone --depth 1 "$MIRROR_URL" "$WORK"
    }
fi

BUILD="$WORK/_build_inspect"
echo "==> CMake 配置（CONFIG_INSPECTION=1）"
cmake -S "$WORK" -B "$BUILD" \
    -DCMAKE_BUILD_TYPE=Release \
    -DCONFIG_INSPECTION=1 \
    -DCONFIG_AV1_ENCODER=0 \
    -DENABLE_TESTS=0 \
    -DENABLE_EXAMPLES=1 \
    -DENABLE_DOCS=0 \
    -DENABLE_TOOLS=0 \
    >/dev/null

echo "==> 编译 inspect"
cmake --build "$BUILD" --target inspect \
    -j "$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 4)" 2>&1 \
    | grep -iE "error:" && { echo "编译失败" >&2; exit 1; } || true

# 产物在 examples/ 子目录，不在构建根目录（踩过的坑）
BIN=""
for cand in "$BUILD/examples/inspect" "$BUILD/examples/inspect.exe" \
            "$BUILD/inspect" "$BUILD/Release/inspect.exe"; do
    [ -f "$cand" ] && BIN="$cand" && break
done

if [ -z "$BIN" ]; then
    echo "错误：未找到 inspect 可执行文件" >&2
    find "$BUILD" -name "inspect*" -type f | head -5 >&2
    exit 1
fi

cp "$BIN" "$DEST/"
echo "==> 已安装: $DEST/$(basename "$BIN")"

echo "==> 验证"
if "$DEST/$(basename "$BIN")" --help 2>&1 | grep -q "motionVectors"; then
    echo "    ✓ inspect 可用（含逐块导出选项）"
else
    echo "    ⚠ inspect 输出异常" >&2
fi

echo
echo "完成。路径可用环境变量 VIDEO_ANALYZER_LIBAOM_INSPECT 覆盖。"
