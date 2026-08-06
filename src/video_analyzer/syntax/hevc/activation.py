"""HEVC 参数集激活状态（对应 v0.1 的 h264/activation.py）。

多一级 VPS，其余机制相同：同 id 重定义时 version 递增，
帧通过 (id, version) 二元组引用（FR-012）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from video_analyzer.syntax.hevc.pps import Pps
from video_analyzer.syntax.hevc.sps import Sps
from video_analyzer.syntax.hevc.vps import Vps


@dataclass
class HevcParameterSetStore:
    """VPS/SPS/PPS 仓库，按 (id, version) 存全部历史版本。"""

    vps_versions: dict[tuple[int, int], Vps] = field(default_factory=dict)
    sps_versions: dict[tuple[int, int], Sps] = field(default_factory=dict)
    pps_versions: dict[tuple[int, int], Pps] = field(default_factory=dict)
    _vps_latest: dict[int, int] = field(default_factory=dict)
    _sps_latest: dict[int, int] = field(default_factory=dict)
    _pps_latest: dict[int, int] = field(default_factory=dict)
    vps_nal_index: dict[tuple[int, int], int] = field(default_factory=dict)
    sps_nal_index: dict[tuple[int, int], int] = field(default_factory=dict)
    pps_nal_index: dict[tuple[int, int], int] = field(default_factory=dict)

    # ---------------------------------------------------------- 登记

    def _add(
        self, obj, ps_id: int, nal_index: int, versions, latest, nal_map
    ) -> tuple[int, int]:
        """通用登记逻辑：内容相同的重发不递增版本。"""
        current = latest.get(ps_id)
        if current is not None:
            existing = versions[(ps_id, current)]
            if _same_syntax(existing, obj):
                return (ps_id, current)
        version = (current or 0) + 1
        versions[(ps_id, version)] = obj
        latest[ps_id] = version
        nal_map[(ps_id, version)] = nal_index
        return (ps_id, version)

    def add_vps(self, vps: Vps, nal_index: int) -> tuple[int, int]:
        return self._add(
            vps, vps.vps_video_parameter_set_id, nal_index,
            self.vps_versions, self._vps_latest, self.vps_nal_index,
        )

    def add_sps(self, sps: Sps, nal_index: int) -> tuple[int, int]:
        return self._add(
            sps, sps.sps_seq_parameter_set_id, nal_index,
            self.sps_versions, self._sps_latest, self.sps_nal_index,
        )

    def add_pps(self, pps: Pps, nal_index: int) -> tuple[int, int]:
        return self._add(
            pps, pps.pps_pic_parameter_set_id, nal_index,
            self.pps_versions, self._pps_latest, self.pps_nal_index,
        )

    # ---------------------------------------------------------- 查询

    def active_sps(self, ps_id: int) -> tuple[tuple[int, int], Sps] | None:
        v = self._sps_latest.get(ps_id)
        return ((ps_id, v), self.sps_versions[(ps_id, v)]) if v else None

    def active_pps(self, ps_id: int) -> tuple[tuple[int, int], Pps] | None:
        v = self._pps_latest.get(ps_id)
        return ((ps_id, v), self.pps_versions[(ps_id, v)]) if v else None

    def resolve_for_slice(
        self, pps_id: int
    ) -> tuple[tuple[int, int], Pps, tuple[int, int], Sps] | None:
        """解析 slice 引用的 PPS 及其 SPS。任一缺失返回 None。"""
        pps_entry = self.active_pps(pps_id)
        if pps_entry is None:
            return None
        pps_key, pps = pps_entry
        sps_entry = self.active_sps(pps.pps_seq_parameter_set_id)
        if sps_entry is None:
            return None
        sps_key, sps = sps_entry
        return pps_key, pps, sps_key, sps

    @property
    def vps_count(self) -> int:
        return len(self.vps_versions)

    @property
    def sps_count(self) -> int:
        return len(self.sps_versions)

    @property
    def pps_count(self) -> int:
        return len(self.pps_versions)

    def has_redefinition(self) -> bool:
        return any(
            v > 1
            for latest in (self._vps_latest, self._sps_latest, self._pps_latest)
            for v in latest.values()
        )


def _same_syntax(a, b) -> bool:
    """比较语法内容（忽略比特偏移）—— 同一参数集在流中重发时偏移不同。"""
    return [(n, v) for n, v, _ in a.root.leaf_rbsp_triples()] == [
        (n, v) for n, v, _ in b.root.leaf_rbsp_triples()
    ]
