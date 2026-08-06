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
    max_frame_bytes: int = 1024 * 1024 * 1024
    """帧缓存字节上限，默认 1GB —— 配合 SC-009 的 2GB 常驻内存目标。"""
    max_block_sets: int = 96
    """逐块数据比帧数据小得多，可多缓存。"""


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
                    cache_raw.get("max_frame_bytes", 1024 * 1024 * 1024)
                ),
                max_block_sets=int(cache_raw.get("max_block_sets", 96)),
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
