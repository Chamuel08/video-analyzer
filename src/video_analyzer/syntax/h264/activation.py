"""参数集激活状态管理（T046、FR-012）。

**核心设计**：同一 ``ps_id`` 被重定义时 ``version`` 递增，
帧通过 ``(ps_id, version)`` 二元组引用其实际使用的参数集版本。

为什么必须这样：H.264 允许流中途用同一个 id 重新定义 SPS/PPS
（分辨率切换、参数调整）。若只按 id 索引，第 30 帧会拿到第 40 帧才生效的
参数集，导致宏块几何、QP 基准全错，而且错得很隐蔽。
这正是 edge_multi_sps.h264 这个 fixture 要覆盖的场景。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from video_analyzer.syntax.h264.pps import Pps
from video_analyzer.syntax.h264.sps import Sps


@dataclass
class ParameterSetStore:
    """参数集仓库，按 (id, version) 存储全部历史版本。"""

    sps_versions: dict[tuple[int, int], Sps] = field(default_factory=dict)
    pps_versions: dict[tuple[int, int], Pps] = field(default_factory=dict)
    _sps_latest: dict[int, int] = field(default_factory=dict)
    _pps_latest: dict[int, int] = field(default_factory=dict)
    sps_nal_index: dict[tuple[int, int], int] = field(default_factory=dict)
    pps_nal_index: dict[tuple[int, int], int] = field(default_factory=dict)

    def add_sps(self, sps: Sps, nal_index: int) -> tuple[int, int]:
        """登记一个 SPS。返回其 (id, version)。

        内容完全相同的重复参数集**不递增版本** —— 流里反复重发同一个 SPS
        是常规做法（便于随机接入），不应被当作重定义。
        """
        ps_id = sps.seq_parameter_set_id
        current = self._sps_latest.get(ps_id)
        if current is not None:
            existing = self.sps_versions[(ps_id, current)]
            if _same_syntax(existing, sps):
                return (ps_id, current)
        version = (current or 0) + 1
        self.sps_versions[(ps_id, version)] = sps
        self._sps_latest[ps_id] = version
        self.sps_nal_index[(ps_id, version)] = nal_index
        return (ps_id, version)

    def add_pps(self, pps: Pps, nal_index: int) -> tuple[int, int]:
        ps_id = pps.pic_parameter_set_id
        current = self._pps_latest.get(ps_id)
        if current is not None:
            existing = self.pps_versions[(ps_id, current)]
            if _same_syntax(existing, pps):
                return (ps_id, current)
        version = (current or 0) + 1
        self.pps_versions[(ps_id, version)] = pps
        self._pps_latest[ps_id] = version
        self.pps_nal_index[(ps_id, version)] = nal_index
        return (ps_id, version)

    def active_sps(self, ps_id: int) -> tuple[tuple[int, int], Sps] | None:
        """当前激活的 SPS（该 id 的最新版本）。"""
        version = self._sps_latest.get(ps_id)
        if version is None:
            return None
        return (ps_id, version), self.sps_versions[(ps_id, version)]

    def active_pps(self, ps_id: int) -> tuple[tuple[int, int], Pps] | None:
        version = self._pps_latest.get(ps_id)
        if version is None:
            return None
        return (ps_id, version), self.pps_versions[(ps_id, version)]

    def resolve_for_slice(
        self, pps_id: int
    ) -> tuple[tuple[int, int], Pps, tuple[int, int], Sps] | None:
        """解析 slice 引用的 PPS 及其 SPS。

        返回 (pps_key, pps, sps_key, sps)；任一缺失返回 None
        （调用方据此上报 MISSING_PPS / MISSING_SPS）。
        """
        pps_entry = self.active_pps(pps_id)
        if pps_entry is None:
            return None
        pps_key, pps = pps_entry
        sps_entry = self.active_sps(pps.seq_parameter_set_id)
        if sps_entry is None:
            return None
        sps_key, sps = sps_entry
        return pps_key, pps, sps_key, sps

    @property
    def sps_count(self) -> int:
        return len(self.sps_versions)

    @property
    def pps_count(self) -> int:
        return len(self.pps_versions)

    def has_redefinition(self) -> bool:
        """是否存在 id 复用（同 id 多版本）。"""
        return any(v > 1 for v in self._sps_latest.values()) or any(
            v > 1 for v in self._pps_latest.values()
        )


def _same_syntax(a, b) -> bool:
    """比较两个参数集的语法内容是否相同（忽略比特偏移）。

    比对 (名称, 值) 序列而非整棵树 —— 同一参数集在流中不同位置重发时
    比特偏移必然不同，但语法内容相同。
    """
    return [(n, v) for n, v, _ in a.root.leaf_rbsp_triples()] == [
        (n, v) for n, v, _ in b.root.leaf_rbsp_triples()
    ]
