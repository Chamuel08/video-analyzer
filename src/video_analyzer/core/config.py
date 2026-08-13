"""配置加载（T065）。

配置文件位于 ``~/.config/video_analyzer/config.toml``，全部项可选。
缺失时用内置默认值 —— 无配置也要能正常工作。
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


def default_config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / "video_analyzer" / "config.toml"


@dataclass
class CacheConfig:
    """缓存上限（章程 VI.3：必须有显式上限）。"""

    max_frames: int = 48
    max_frame_bytes: int = 640 * 1024 * 1024
    """帧缓存字节上限（v0.5 从 1GB 下调到 640MB）。

    原来的 1GB 与逐块缓存加起来就把 2GB 预算用光，
    没给索引与解析结果（1080p 实测约 190MB、UHD 约 440MB）留位置。
    新预算：帧 640MB + 逐块 512MB + 常驻 440MB ≈ 1.6GB。

    像素帧是 numpy 数组，`numpy_frame_sizeof` 算的是精确的 `nbytes` ——
    与逐块的估算不同，这个值可信。
    """
    max_block_sets: int = 96
    """逐块缓存的项数上限。

    ⚠️ **原注释「逐块数据比帧数据小得多，可多缓存」是错的**（v0.5 实测推翻）：
    1080p 逐块每帧 26MB、像素每帧 11.4MB —— **逐块是像素的 2.3 倍**。
    假设反了，于是项数给到了像素的两倍（96 vs 48），
    而当时又没有字节上限，96 项能涨到 2.5GB。

    项数上限保留（小流下多缓存无害），真正的约束是下面的字节上限。
    """
    max_block_bytes: int = 512 * 1024 * 1024
    """逐块缓存字节上限，默认 512MB（v0.5 新增）。

    此前该缓存**没有字节上限**（`max_bytes=None` 且 `sizeof` 恒返回 0），
    故 96 项无论多大都不淘汰 —— 实测 1080p 浏览 150 帧后独占 2.1GB。

    512MB 配 `BLOCK_INFO_BYTES=3300` 的换算：

    | 分辨率 | 每帧估算 | 可缓存 |
    |---|---|---|
    | 320x240 | 0.26 MB | 全部 |
    | 1080p | 26 MB | 19 帧 |
    | UHD | 102 MB | 5 帧 |

    UHD 能存 5 帧是这个值的下限要求 —— 少于 2 帧「前后帧对比」就失效，
    而那是本工具的核心交互。

    ⚠️ 这个上限管的是 **Python 持有量**，不是进程 RSS。
    macOS 的 libmalloc 不归还已释放的小块，故 RSS 会显著高于此值
    （实测浏览 240 帧：持有 214MB、RSS 3155MB）。
    见 `models/cache.BLOCK_INFO_BYTES` 的说明与 v0.5 spec 的判据决定。
    """


@dataclass
class ToolPaths:
    """外部工具路径覆盖。空表示用 PATH 查找。"""

    ffmpeg: str | None = None
    ffprobe: str | None = None


@dataclass
class DecodeConfig:
    batch_frames: int = 16
    """一次批量解码的帧数（见 frame_locator.DEFAULT_BATCH）。"""


@dataclass
class Config:
    cache: CacheConfig = field(default_factory=CacheConfig)
    tools: ToolPaths = field(default_factory=ToolPaths)
    decode: DecodeConfig = field(default_factory=DecodeConfig)
    source_path: Path | None = None

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        """加载配置。文件不存在或格式错误时返回默认值（不抛异常）。"""
        target = path or default_config_path()
        if not target.exists():
            return cls()
        try:
            data = tomllib.loads(target.read_text())
        except (OSError, tomllib.TOMLDecodeError):
            return cls()

        cache_raw = data.get("cache", {})
        tools_raw = data.get("tools", {})
        decode_raw = data.get("decode", {})

        return cls(
            cache=CacheConfig(
                max_frames=int(cache_raw.get("max_frames", 48)),
                max_frame_bytes=int(
                    cache_raw.get("max_frame_bytes", 640 * 1024 * 1024)
                ),
                max_block_sets=int(cache_raw.get("max_block_sets", 96)),
                max_block_bytes=int(
                    cache_raw.get("max_block_bytes", 512 * 1024 * 1024)
                ),
            ),
            tools=ToolPaths(
                ffmpeg=tools_raw.get("ffmpeg"),
                ffprobe=tools_raw.get("ffprobe"),
            ),
            decode=DecodeConfig(
                batch_frames=int(decode_raw.get("batch_frames", 16)),
            ),
            source_path=target,
        )
