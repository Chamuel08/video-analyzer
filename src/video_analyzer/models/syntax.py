"""语法层数据模型。

``SyntaxNode.bit_offset`` 是**相对 ES 起点的绝对比特偏移**（章程 I.3），
不是 NAL 内相对偏移 —— 这样 UI 可以直接 ``byte = bit_offset // 8``
定位到文件字节并取十六进制上下文（FR-013）。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from video_analyzer.models.enums import NalType, ParseState, SourceKind, nal_type_label_zh
from video_analyzer.models.issues import AnalysisIssue


class SyntaxNode(BaseModel):
    """语法树节点。叶节点有 value，结构节点有 children。"""

    name: str = Field(description="标准原文元素名，如 frame_mbs_only_flag")
    value: int | list[int] | bytes | None = None
    bit_offset: int = Field(ge=0, description="ES 内绝对比特偏移")
    bit_length: int = Field(ge=0, description="结构节点为其子节点跨度")
    descriptor: str | None = Field(
        default=None, description="u(n) / ue(v) / se(v) / f(n) / b(8)"
    )
    rbsp_bit_offset: int = Field(
        default=0,
        ge=0,
        description=(
            "RBSP 内比特偏移（EPB 去除后的坐标系）。"
            "与 ffmpeg trace_headers 的偏移可直接比对；"
            "bit_offset 则是 ES 绝对坐标，用于定位文件字节。"
        ),
    )
    children: list["SyntaxNode"] = Field(default_factory=list)
    source: SourceKind = SourceKind.INTERNAL

    @property
    def is_leaf(self) -> bool:
        return not self.children

    @property
    def byte_offset(self) -> int:
        return self.bit_offset // 8

    @property
    def end_bit(self) -> int:
        return self.bit_offset + self.bit_length

    def find(self, name: str) -> "SyntaxNode | None":
        """深度优先查首个同名节点。"""
        if self.name == name:
            return self
        for child in self.children:
            found = child.find(name)
            if found is not None:
                return found
        return None

    def find_all(self, name: str) -> list["SyntaxNode"]:
        out: list[SyntaxNode] = []
        if self.name == name:
            out.append(self)
        for child in self.children:
            out.extend(child.find_all(name))
        return out

    def get_int(self, name: str) -> int | None:
        """取同名节点的整数值；不存在或非整数返回 None。

        返回 None 而非 0 —— 章程 I.1：字段不存在与值为 0 是两件事。
        """
        node = self.find(name)
        if node is None or not isinstance(node.value, int):
            return None
        return node.value

    def walk(self):
        """前序遍历全部节点。"""
        yield self
        for child in self.children:
            yield from child.walk()

    def leaf_triples(self) -> list[tuple[str, int, int]]:
        """全部叶节点的 (名称, 值, ES 绝对比特偏移)。"""
        out = []
        for node in self.walk():
            if node.is_leaf and isinstance(node.value, int):
                out.append((node.name, node.value, node.bit_offset))
        return out

    def leaf_rbsp_triples(self) -> list[tuple[str, int, int]]:
        """全部叶节点的 (名称, 值, RBSP 比特偏移) —— SC-004 比对用。

        推导值（descriptor == "derived"）不参与比对 ——
        它们不在码流里，trace_headers 自然没有。
        """
        out = []
        for node in self.walk():
            if node.is_leaf and isinstance(node.value, int) and node.descriptor != "derived":
                out.append((node.name, node.value, node.rbsp_bit_offset))
        return out


SyntaxNode.model_rebuild()


class NalUnit(BaseModel):
    """一个 NAL 单元及其解析结果。

    命名偏向 H.26x —— v0.3 接入 AV1 的 OBU 时需要决定是泛化为 CodedUnit
    还是并列引入 ObuUnit（见 specs/003 的 plan 风险表）。
    """

    index: int = Field(ge=0)
    au_index: int = Field(default=-1)
    nal_type: int = Field(ge=0)
    nal_ref_idc: int = Field(ge=0, le=3)
    forbidden_zero_bit: int = Field(default=0, ge=0, le=1)

    byte_offset: int = Field(ge=0, description="起始码首字节在 ES 中的偏移")
    payload_offset: int = Field(ge=0, description="NAL 头首字节偏移")
    length_bytes: int = Field(ge=0)

    parse_state: ParseState = ParseState.SKIPPED_UNKNOWN
    syntax_root: SyntaxNode | None = None
    issues: list[AnalysisIssue] = Field(default_factory=list)

    @property
    def nal_type_enum(self) -> NalType:
        return NalType.from_value(self.nal_type)

    @property
    def label_zh(self) -> str:
        return nal_type_label_zh(self.nal_type)

    @property
    def is_vcl(self) -> bool:
        return self.nal_type in (1, 2, 3, 4, 5, 19, 20, 21)

    @property
    def is_idr(self) -> bool:
        return self.nal_type == 5

    @property
    def is_parameter_set(self) -> bool:
        return self.nal_type in (7, 8, 13, 15)


class ParameterSet(BaseModel):
    """SPS 或 PPS 的一个实例。

    **关键设计**：同一 ``ps_id`` 被重定义时 ``version`` 递增。
    帧通过 ``(ps_id, version)`` 二元组引用，而非仅 ps_id ——
    这是「多 SPS/PPS 且 id 复用」边界场景不出错的前提（FR-012）。
    """

    model_config = {"frozen": True}

    kind: str = Field(pattern=r"^(sps|pps)$")
    ps_id: int = Field(ge=0)
    version: int = Field(ge=1, description="同 ps_id 重定义时递增")
    first_nal_index: int = Field(ge=0)
    bit_offset: int = Field(ge=0)
    syntax_root: SyntaxNode
    referenced_sps_version: int | None = None

    @property
    def key(self) -> tuple[int, int]:
        return (self.ps_id, self.version)

    def get_int(self, name: str) -> int | None:
        return self.syntax_root.get_int(name)
