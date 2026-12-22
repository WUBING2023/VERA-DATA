"""Contracts for semantic definition before autonomous execution."""

from typing import Literal

from pydantic import Field, JsonValue, model_validator

from .autonomy_contracts import AutonomyRequest, Confidence, DataKind, EvidenceId, MappingHypothesis, Target, Unit
from .contracts import Contract, Digest, FieldRef, Name, Note


Automation = Literal["fully_ai", "confirmation", "expert_led", "hybrid"]
Stage = Literal["schema", "variables", "semantics", "groups", "mappings", "associations", "quality",
                "cleaning", "dataset", "sensitivity"]

DEFINITION_STAGES = {"schema", "variables", "semantics", "groups", "sensitivity"}
PLAN_SECTIONS = {"mappings": ("mappings",), "associations": ("associations",), "quality": ("quality",),
                 "dataset": ("standard_ref", "root", "proposed_targets", "primary_key")}
VARIABLE_ATTRIBUTES = {
    "schema": {"kind", "key"},
    "semantics": {"semantic", "meaning", "unit", "codes", "time_role", "alternatives"},
    "sensitivity": {"sensitivity", "usage", "alternatives"},
}


class Variable(Contract):
    field: FieldRef
    name: Name
    semantic: Name | None = None
    meaning: Note
    kind: DataKind
    unit: Unit | None = None
    codes: dict[str, Note] = Field(default_factory=dict, max_length=80)
    time_role: Note | None = None
    key: bool = False
    sensitivity: Literal["unclassified", "internal", "restricted"] = "unclassified"
    usage: Literal["governance", "analysis", "identifier", "exclude"] = "governance"
    alternatives: tuple[Note, ...] = Field(default=(), max_length=8)
    confidence: Confidence | None = None
    evidence: tuple[EvidenceId, ...] = Field(default=(), max_length=10)


class Group(Contract):
    id: Name
    label: Note
    basis: Note
    fields: tuple[FieldRef, ...] = Field(min_length=1, max_length=8)
    selected: bool = False
    output: Target | None = None
    operation: Literal["copy", "enum", "concat", "bucket", "period"] = "copy"
    params: dict[str, JsonValue] = Field(default_factory=dict, max_length=8)
    alternatives: tuple[Note, ...] = Field(default=(), max_length=8)
    confidence: Confidence | None = None
    evidence: tuple[EvidenceId, ...] = Field(default=(), max_length=10)

    @model_validator(mode="after")
    def output_contract(self):
        if self.selected and self.output is None:
            raise ValueError("选定分组须指定输出字段。")
        return self

    def mapping(self) -> MappingHypothesis:
        return MappingHypothesis(target=self.output.name, op=self.operation, inputs=self.fields,
                                 params=self.params, confidence=self.confidence, evidence=self.evidence)


class Definition(Contract):
    variables: tuple[Variable, ...] = Field(default=(), max_length=128)
    groups: tuple[Group, ...] = Field(default=(), max_length=32)
    uncertainties: tuple[Note, ...] = Field(default=(), max_length=24)

    @model_validator(mode="after")
    def unique_items(self):
        variables = {(item.field.source, item.field.field) for item in self.variables}
        groups = {item.id for item in self.groups}
        outputs = [item.output.name for item in self.groups if item.selected]
        if len(variables) != len(self.variables) or len(groups) != len(self.groups) or len(set(outputs)) != len(outputs):
            raise ValueError("源字段定义、分组标识及已选分组的输出名必须唯一。")
        return self


class OptimizationRequest(AutonomyRequest):
    automation: Automation = "hybrid"
    governance_mode: Literal["autonomous", "expert", "strict"] | None = None
    business_facts_first: bool = False


class Cleanup(Contract):
    enforce: tuple[EvidenceId, ...] = Field(default=(), max_length=96)


class Intervention(Contract):
    action: Literal["edit", "instruct", "confirm"]
    stage: Stage
    revision: int = Field(ge=0)
    definition_digest: Digest
    reason: Note
    changes: dict[str, JsonValue] | None = None
    confirmed: tuple[EvidenceId, ...] = Field(default=(), max_length=128)

    @model_validator(mode="after")
    def action_input(self):
        if (self.action == "edit") != (self.changes is not None):
            raise ValueError("直接修改须提交当前阶段的结构化变更。")
        if self.action == "instruct" and self.confirmed:
            raise ValueError("AI 修订和专家确认为独立操作。")
        return self
