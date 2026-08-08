#!/usr/bin/env bash
# 构建带 block statistics 的 VTM DecoderApp（v0.4 VVC 逐块分析用）。
#
# **要开的宏是 ENABLE_TRACING，不是 K0149_BLOCK_STATISTICS** ——
# 后者在 TypeDef.h 里默认已是 1，而 tracing 设施默认关闭
# （源码注释自承「开启后解码慢 15%」）。block statistics 依赖 tracing，
# 故必须 -DENABLE_TRACING=ON。
#
# ⚠️ 已知限制：VTM 的统计设施遇到 IBC 或 Palette 编码的 CU 会抛异常
# （dtrace_blockstatistics.cpp 的 switch 只覆盖 MODE_INTRA/MODE_INTER）。
# 这是 VTM 自身的缺陷，不打补丁绕过 —— 详见
# specs/004-vvc-analysis/research.md §8.1。
#
# 详见 specs/004-vvc-analysis/research.md §8.2。

set -euo pipefail

REPO_URL="${VTM_REPO:-https://vcgit.hhi.fraunhofer.de/jvet/VVCSoftware_VTM.git}"
MIRROR_URL="https://github.com/jvet-vvc/VVCSoftware_VTM.git"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="${1:-$ROOT/vendor/vtm}"
WORK="$DEST/src"

echo "==> 目标: $DEST"
mkdir -p "$DEST"

if [ ! -d "$WORK/.git" ]; then
    echo "==> 克隆 VTM（仓库较大，需数分钟）"
    git clone --depth 1 "$REPO_URL" "$WORK" 2>/dev/null || {
        echo "    上游不可达，改用 GitHub 镜像"
        git clone --depth 1 "$MIRROR_URL" "$WORK"
    }
fi

BUILD="$WORK/_build_stats"
echo "==> CMake 配置（ENABLE_TRACING=ON）"
cmake -S "$WORK" -B "$BUILD" \
    -DCMAKE_BUILD_TYPE=Release \
    -DENABLE_TRACING=ON \
    >/dev/null

echo "==> 编译 DecoderApp（较慢）"
cmake --build "$BUILD" --target DecoderApp \
    -j "$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 4)" >/dev/null

# 产物路径含编译器与架构（如 bin/umake/clang-17.0/arm64/release/），
# 故用 find 而非拼死路径 —— 换机器换编译器时那个路径会变
BIN="$(find "$WORK/bin" "$BUILD" -name "DecoderApp" -type f -perm -u+x 2>/dev/null | head -1)"

if [ -z "$BIN" ]; then
    echo "错误：未找到 DecoderApp 可执行文件" >&2
    find "$WORK/bin" "$BUILD" -name "DecoderApp*" -type f 2>/dev/null | head -5 >&2
    exit 1
fi

cp "$BIN" "$DEST/"
echo "==> 已安装: $DEST/DecoderApp"

# 自检：确认 tracing 真的编进去了。没有 --TraceRule 说明宏没生效，
# 那时逐块分析会静默失败（跑得通但没有统计输出）
if "$DEST/DecoderApp" --help 2>&1 | grep -q "TraceRule"; then
    echo "==> 自检通过：tracing 已启用"
else
    echo "错误：DecoderApp 无 --TraceRule 选项 —— ENABLE_TRACING 未生效" >&2
    exit 1
fi
