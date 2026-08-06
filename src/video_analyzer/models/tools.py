"""编码工具识别结果。

每个工具项**必须**带 ``evidence``（判定依据：语法元素名 + 取值 + 所在结构），
这是 FR-015 的硬要求，也是章程 I 在工具面板上的落点 ——
用户能追问「你凭什么说这条流用了 CABAC」并得到答案。
"""

from __future__ import annotations

from pydantic import BaseModel, Field, model_validator

from video_analyzer.models.enums import SourceKind, ToolCategory, ToolState


class ToolEvidence(BaseModel):
    """判定依据：某语法元素在某结构中的实际取值。"""

    model_config = {"frozen": True}

    element_name: str = Field(description="标准原文元素名")
    element_value: int | str | bool | list[int] | None
    structure: str = Field(pattern=r"^(sps|pps|slice_header|sei|vui|derived)$")
    ps_id: int | None = None
    ps_version: int | None = None
    bit_offset: int | None = Field(default=None, ge=0)

    def describe_zh(self) -> str:
        loc = self.structure
        if self.ps_id is not None:
            loc += f" id={self.ps_id}"
            if self.ps_version is not None:
                loc += f" v{self.ps_version}"
        value = "缺失" if self.element_value is None else self.element_value
        return f"{loc}.{self.element_name}={value}"


class ToolVariation(BaseModel):
    """工具取值随参数集/帧变化时的一种取值分布（FR-016）。"""

    model_config = {"frozen": True}

    value_display: str
    scope: str = Field(description="生效范围描述，如 'PPS id=0 v1'")
    frame_count: int | None = Field(default=None, ge=0)
    evidence: tuple[ToolEvidence, ...] = ()


class CodingToolReport(BaseModel):
    """一个编码工具的识别结果。"""

    model_config = {"frozen": True}

    tool_id: str = Field(pattern=r"^[a-z0-9_]+$")
    name_zh: str = Field(min_length=1)
    name_std: str
    category: ToolCategory
    state: ToolState
    value_display: str
    evidence: tuple[ToolEvidence, ...] = Field(min_length=1)
    variations: tuple[ToolVariation, ...] = ()
    source: SourceKind = SourceKind.INTERNAL
    notes_zh: str | None = None

    @model_validator(mode="after")
    def _varies_needs_variations(self) -> "CodingToolReport":
        """state=varies 时必须列出至少两种取值 —— 否则「变化」无从谈起。"""
        if self.state is ToolState.VARIES and len(self.variations) < 2:
            raise ValueError(
                f"工具 {self.tool_id} 状态为 varies，但 variations 少于 2 项"
            )
        return self

    @property
    def state_zh(self) -> str:
        return {
            ToolState.ENABLED: "启用",
            ToolState.DISABLED: "禁用",
            ToolState.VARIES: "变化",
            ToolState.NOT_APPLICABLE: "不适用",
            ToolState.UNKNOWN: "未知",
        }[self.state]

    def evidence_zh(self) -> str:
        return ", ".join(e.describe_zh() for e in self.evidence)


class CodingToolSet(BaseModel):
    """一条流的完整工具清单。"""

    model_config = {"frozen": True}

    codec: str = "h264"
    tools: tuple[CodingToolReport, ...] = ()

    def by_id(self, tool_id: str) -> CodingToolReport | None:
        for t in self.tools:
            if t.tool_id == tool_id:
                return t
        return None

    def by_category(self, category: ToolCategory) -> list[CodingToolReport]:
        return [t for t in self.tools if t.category is category]

    def to_contract_dict(self) -> dict:
        """转为符合 coding-tools.v1.schema.json 的结构。"""
        return {
            "schema_version": "1.0",
            "codec": self.codec,
            "tools": [
                {
                    "tool_id": t.tool_id,
                    "name_zh": t.name_zh,
                    "name_std": t.name_std,
                    "category": t.category.value,
                    "state": t.state.value,
                    "value_display": t.value_display,
                    "evidence": [
                        {
                            "element_name": e.element_name,
                            "element_value": e.element_value,
                            "structure": e.structure,
                            "ps_id": e.ps_id,
                            "ps_version": e.ps_version,
                            "bit_offset": e.bit_offset,
                        }
                        for e in t.evidence
                    ],
                    **(
                        {
                            "variations": [
                                {
                                    "value_display": v.value_display,
                                    "scope": v.scope,
                                    "frame_count": v.frame_count,
                                    "evidence": [
                                        {
                                            "element_name": e.element_name,
                                            "element_value": e.element_value,
                                            "structure": e.structure,
                                            "ps_id": e.ps_id,
                                            "ps_version": e.ps_version,
                                            "bit_offset": e.bit_offset,
                                        }
                                        for e in v.evidence
                                    ],
                                }
                                for v in t.variations
                            ]
                        }
                        if t.variations
                        else {}
                    ),
                    "source": t.source.value,
                    **({"notes_zh": t.notes_zh} if t.notes_zh else {}),
                }
                for t in self.tools
            ],
        }
