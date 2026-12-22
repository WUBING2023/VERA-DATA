"""Typed hypotheses and decisions for evidence-based data understanding."""

from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, JsonValue, StringConstraints, model_serializer, model_validator

from .business_contracts import BusinessReviewConfig
from .harness.contracts import AgentWorkspace, Preview
from .contracts import Contract, Digest, EntityComparison, FieldRef, KeyPair, Link, Name, Note, StandardRef


DataKind = Literal["string", "text", "integer", "number", "decimal", "boolean", "date", "datetime", "enum"]
Unit = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=24)]
Confidence = Annotated[FiniteFloat, Field(ge=0, le=1)]
EvidenceId = Annotated[str, StringConstraints(min_length=1, max_length=220)]


class Target(Contract):
    name: Name
    description: Note
    kind: DataKind
    semantic: Name | None = None
    unit: Unit | None = None
    enum: tuple[str | int | FiniteFloat | bool, ...] = Field(default=(), max_length=80)
    nullable: bool = False


class Database(Contract):
    id: Name
    connector: Literal["sqlite", "postgresql"]
    location: str
    database_schema: Name = "public"


class FieldObservation(Contract):
    comment: Note | None = None
    semantic: Name | None = None
    unit: Unit | None = None
    namespace: Name | None = None
    codes: dict[str, str] = Field(default_factory=dict, max_length=80)


class AutonomyConfig(Contract):
    organization: Name = "default"
    databases: tuple[Database, ...] = Field(default=(), max_length=16)
    notes: dict[Name, dict[Name, FieldObservation]] = Field(default_factory=dict, max_length=128)
    external_model: bool = False
    model_sources: tuple[Name, ...] = Field(default=(), max_length=128)
    allow_expert_model_guidance: bool = False
    restricted_fields: tuple[FieldRef, ...] = Field(default=(), max_length=512)
    evidence_first: bool = False
    definition_format: Literal["list", "field_map"] = "list"
    bind_output_keys: bool = False
    conditional_governance: bool = False
    proof_based_autonomy: bool = False
    dependency_governance: bool = False
    grounded_planning: bool = False
    sql_plan_validation: bool = False
    portable_role_namespaces: tuple[Name, ...] = Field(default=(), max_length=32)
    business_review: BusinessReviewConfig | None = None
    agent_workspaces: dict[Name, AgentWorkspace] = Field(default_factory=dict, max_length=32)
    harness_previews: dict[Name, Preview] = Field(default_factory=dict, max_length=32)


class Understanding(Contract):
    source: Name
    field: Name
    semantic: Name
    kind: DataKind | None = None
    entity: Name | None = None
    confidence: Confidence | None = None
    evidence: tuple[EvidenceId, ...] = Field(default=(), max_length=10)


class MappingHypothesis(Contract):
    target: Name
    op: Literal["copy", "cast", "unit", "enum", "split", "concat", "bucket", "period", "scaled_product", "elapsed"]
    inputs: tuple[FieldRef, ...] = Field(min_length=1, max_length=8)
    params: dict[str, JsonValue] = Field(default_factory=dict, max_length=10)
    confidence: Confidence | None = None
    evidence: tuple[EvidenceId, ...] = Field(default=(), max_length=10)


class KeyTransform(Contract):
    op: Literal["trim", "casefold", "split", "decimal_text"]
    separator: Annotated[str, StringConstraints(min_length=1, max_length=8)] | None = None
    index: Annotated[int, Field(strict=True, ge=0, lt=8)] | None = None
    parts: Annotated[int, Field(strict=True, ge=2, le=8)] | None = None

    @model_validator(mode="after")
    def split_definition(self):
        if self.op == "split":
            if self.separator is None or self.index is None or self.parts is None or self.index >= self.parts:
                raise ValueError("split requires a literal separator, a zero-based index and the exact part count")
        elif any(value is not None for value in (self.separator, self.index, self.parts)):
            raise ValueError("separator, index and parts are only valid for split")
        return self


class KeyPreparation(Contract):
    pair: Annotated[int, Field(strict=True, ge=0, le=3)]
    left: KeyTransform | None = None
    right: KeyTransform | None = None


class PreparedLink(Link):
    key_preparation: tuple[KeyPreparation, ...] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def check_fields(self):
        if self.method == "fuzzy" or self.supplement:
            raise ValueError("key preparation is limited to exact keys and effective equality groups")
        slots = ((self.left.field, self.right.field), *((item.left, item.right) for item in self.pairs))
        steps = {item.pair: item for item in self.key_preparation}
        if (len(steps) != len(self.key_preparation) or any(index >= len(slots) for index in steps)
                or any(item.left is None and item.right is None for item in steps.values())
                or self.method == "effective" and 0 in steps):
            raise ValueError("invalid key preparation pair")
        if self.valid_to is not None and (self.method != "effective" or self.valid_to in {b for _, b in slots}):
            raise ValueError("valid_to must be separate from the prepared pairs")
        for position, side in enumerate(("left", "right")):
            fields = {}
            for index, pair in enumerate(slots):
                fields.setdefault(pair[position], []).append(getattr(steps.get(index), side, None))
            for operations in fields.values():
                if len(operations) > 1 and (any(item is None or item.op != "split" for item in operations)
                        or len({(item.separator, item.parts) for item in operations}) != 1
                        or len({item.index for item in operations}) != len(operations)):
                    raise ValueError("a repeated source field needs different parts of the same split")
        return self


def link_from_definition(data: dict) -> Link:
    link = PreparedLink if data.get("key_preparation") else Link
    return link.model_validate(data)


class Association(Contract):
    left: FieldRef
    right: FieldRef
    method: Literal["exact", "fuzzy", "effective"] = "exact"
    pairs: tuple[KeyPair, ...] = Field(default=(), max_length=3)
    valid_to: Name | None = None
    supplement: tuple[EntityComparison, ...] = Field(default=(), max_length=8)
    cardinality: Literal["one_to_one", "many_to_one", "one_to_many"] = "many_to_one"
    use_for_delivery: bool = True
    # Distinct business roles can reference the same physical table without implying identical semantics.
    role: Name | None = None
    confidence: Confidence | None = None
    evidence: tuple[EvidenceId, ...] = Field(default=(), max_length=10)
    key_preparation: tuple[KeyPreparation, ...] = Field(default=(), max_length=4)

    @model_serializer(mode="wrap")
    def preserve_raw_format(self, handler):
        data = handler(self)
        if not self.key_preparation:
            data.pop("key_preparation", None)
        return data

    def execution_link(self) -> Link:
        left, right, pairs = self.left, self.right, self.pairs
        preparation = self.key_preparation
        if self.cardinality == "one_to_many":
            if self.method != "exact" or self.supplement:
                raise ValueError("一对多关联只支持以精确键向明细方向核验。")
            left, right = right, left
            pairs = tuple(KeyPair(left=pair.right, right=pair.left) for pair in pairs)
            preparation = tuple(KeyPreparation(pair=step.pair, left=step.right, right=step.left) for step in preparation)
        return link_from_definition({"left": left, "right": right, "method": self.method, "pairs": pairs,
                                     "valid_to": self.valid_to, "supplement": self.supplement,
                                     "cardinality": "many_to_one", "reason": "按冻结来源核验关联假设。",
                                     **({"key_preparation": preparation} if preparation else {})})


class QualityHypothesis(Contract):
    kind: Literal["not_null", "unique", "type", "range", "enum", "compare", "reference", "outlier", "cross_source_compare"]
    source: Name
    fields: tuple[Name, ...] = Field(min_length=1, max_length=8)
    params: dict[str, JsonValue] = Field(default_factory=dict, max_length=10)
    confidence: Confidence | None = None
    evidence: tuple[EvidenceId, ...] = Field(default=(), max_length=10)


class Probe(Contract):
    association: Association | None = None
    mapping: MappingHypothesis | None = None
    quality: QualityHypothesis | None = None

    @model_validator(mode="after")
    def one_operation(self):
        if sum(value is not None for value in (self.association, self.mapping, self.quality)) != 1:
            raise ValueError("每次证据查询应指定一项受支持的假设。")
        return self


class AutonomyPlan(Contract):
    standard_ref: StandardRef | None = None
    root: Name | None = None
    understanding: tuple[Understanding, ...] = Field(default=(), alias="schema", max_length=512)
    proposed_targets: tuple[Target, ...] = Field(default=(), max_length=100)
    primary_key: Name | None = None
    mappings: tuple[MappingHypothesis, ...] = Field(default=(), max_length=100)
    associations: tuple[Association, ...] = Field(default=(), max_length=24)
    quality: tuple[QualityHypothesis, ...] = Field(default=(), max_length=96)
    uncertainties: tuple[Note, ...] = Field(default=(), max_length=24)
    probes: tuple[Probe, ...] = Field(default=(), max_length=12)


class AutonomyRequest(Contract):
    requirement: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=2000)]
    purpose_ref: Name | None = None
    source_refs: tuple[Name, ...] = Field(default=(), max_length=8)
    database_refs: tuple[Name, ...] = Field(default=(), max_length=8)
    standard_ref: StandardRef | None = None
    dataset: Name | None = None
    targets: tuple[Target, ...] = Field(default=(), max_length=100)
    primary_key: Name | None = None
    semantic_vocabulary: dict[Name, Note] = Field(default_factory=dict, max_length=128)

    @model_validator(mode="after")
    def distinct_targets(self):
        names = {target.name for target in self.targets}
        if len(names) != len(self.targets) or self.primary_key and self.primary_key not in names:
            raise ValueError("目标字段应唯一，主键须属于本次显式登记的目标。")
        if self.standard_ref and self.targets:
            raise ValueError("请选择登记标准或给出本次交付目标字段。")
        return self


class AutonomyReview(Contract):
    revision: int = Field(ge=0)
    plan_digest: Digest
    note: Note
    confirmed: tuple[EvidenceId, ...] = Field(default=(), max_length=128)
    replacement: AutonomyPlan | None = None


class CatalogRefresh(Contract):
    source_refs: tuple[Name, ...] = Field(default=(), max_length=64)
    database_refs: tuple[Name, ...] = Field(default=(), max_length=16)
