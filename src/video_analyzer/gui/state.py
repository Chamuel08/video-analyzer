"""可序列化视图状态（T075、章程 V.3）。

用途：会话恢复、截图复现（「我看到的问题在第 N 帧、开着这几个叠加层、
缩放到 4 倍的这个位置」应该可以完整表达出来）。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from video_analyzer.models.enums import OverlayKind


@dataclass
class ViewState:
    """当前视图状态。"""

    source_path: str | None = None
    track_index: int | None = None
    current_frame: int = 0
    display_order: bool = False
    scale: float = 1.0
    center_x: float = 0.0
    center_y: float = 0.0
    overlays: list[str] = field(default_factory=list)
    overlay_opacity: float = 0.6
    selected_nal: int | None = None
    show_chroma_tree: bool = False
    """按色度树而非亮度树画叠加层（VVC 双树，v0.4 P7）。

    双树时两棵树的划分不同，同屏叠会互相遮盖，故做**分量切换**
    而非同屏显示。非双树的流或其余标准下该开关无效果 ——
    取不到色度树时叠加层会如实提示。
    """

    def enabled_overlays(self) -> list[OverlayKind]:
        out = []
        for name in self.overlays:
            try:
                out.append(OverlayKind(name))
            except ValueError:
                continue  # 未知叠加层（版本升级后）静默忽略
        return out

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)

    @classmethod
    def from_json(cls, text: str) -> "ViewState":
        data = json.loads(text)
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_json())

    @classmethod
    def load(cls, path: Path) -> "ViewState":
        """加载状态。文件损坏时返回默认值而非抛异常。"""
        try:
            return cls.from_json(path.read_text())
        except (OSError, json.JSONDecodeError, TypeError):
            return cls()
