from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, model_serializer, model_validator


Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")]
StandardRef = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,63}@[1-9][0-9]{0,8}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]
Operator = Literal["copy", "code_map", "minor_to_decimal"]
Connector = Literal["sqlite", "postgresql", "http-json", "csv", "tsv", "ndjson", "parquet"]
ScalarType = Literal["text", "integer", "number", "boolean"]
MAX_SOURCES = 8


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceField(Contract):
    path: tuple[str, ...] = Field(min_length=1, max_length=8)
    type: ScalarType
    semantic: str | None = None
    description: str | None = None
    namespace: str | None = None
    codes: dict[str, str] = Field(default_factory=dict)
    currency_field: Name | None = None


class SourceLimits(Contract):
    model_config = ConfigDict(frozen=True)

    max_records: int = Field(default=10_000, ge=1, le=2**32 - 2)
    max_file_bytes: int = Field(default=32 * 1024**2, ge=1)
    max_http_bytes: int = Field(default=4 * 1024**2, ge=1)
    max_fields: int = Field(default=96, ge=1)


class ColumnarSource(Contract):
    has_header: bool = True
    row_number: Name | None = None


class Source(Contract):
    id: Name
    connector: Connector
    location: str
    fields: dict[Name, SourceField] = Field(default_factory=dict)
    table: Name | None = None
    database_schema: Name = "public"
    order_by: tuple[Name, ...] = ()
    records_path: tuple[str, ...] = ()
    columnar: ColumnarSource | None = None

    @model_validator(mode="after")
    def check_columnar(self):
        if self.columnar is not None:
            if self.connector not in {"csv", "tsv", "parquet"}:
                raise ValueError("列式接入支持 CSV、TSV 和 Parquet。")
            if any(len(field.path) != 1 for field in self.fields.values()):
                raise ValueError("列式接入的字段路径须为单层列名。")
        return self


class Snapshot(Contract):
    source: Name
    connector: Connector
    schema_version: Literal[1] = 1
    resource: str
    fields: dict[Name, SourceField]
    records: list[dict]


class TargetField(Contract):
    id: Name
    type: Literal["text", "integer", "number", "boolean", "decimal"]
    semantic: str
    description: str
    operator: Operator = "copy"
    values: tuple[str | int | FiniteFloat | bool, ...] = ()
    minimum: int | FiniteFloat | None = None
    maximum: int | FiniteFloat | None = None
    nullable: bool = False
    currency: str | None = None

    @model_validator(mode="after")
    def check_quality_rules(self):
        allowed_types = {"text": (str,), "integer": (int,), "number": (int, float),
                         "decimal": (int, float), "boolean": (bool,)}[self.type]
        if any(type(value) not in allowed_types for value in self.values):
            raise ValueError("枚举值类型须与目标字段类型一致。")
        if self.minimum is not None or self.maximum is not None:
            if self.type not in {"integer", "number", "decimal"}:
                raise ValueError("数值范围须用于数值字段。")
            if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
                raise ValueError("数值下限不能大于上限。")
        return self

    @model_serializer(mode="wrap")
    def omit_new_defaults(self, handler):
        data = handler(self)
        if self.maximum is None:
            data.pop("maximum", None)
        if not self.nullable:
            data.pop("nullable", None)
        return data


class Equality(Contract):
    field: Name
    equals: Annotated[str, StringConstraints(min_length=1, max_length=100)]


class Standard(Contract):
    ref: StandardRef
    dataset: Name
    title: str
    description: str
    row_grain: str
    primary_key: Name
    fields: tuple[TargetField, ...] = Field(min_length=1, max_length=100)
    required_filters: tuple[Equality, ...] = ()


class FieldRef(Contract):
    source: Name
    field: Name


class Mapping(FieldRef):
    operator: Operator
    reason: Note
    currency_field: Name | None = None


class KeyPair(Contract):
    left: Name
    right: Name


class EntityComparison(KeyPair):
    comparator: Literal["exact", "name", "edit", "date_yyyymmdd"]


class Link(Contract):
    left: FieldRef
    right: FieldRef
    cardinality: Literal["many_to_one"]
    reason: Note
    method: Literal["exact", "fuzzy", "effective"] = "exact"
    pairs: tuple[KeyPair, ...] = Field(default=(), max_length=3)
    valid_to: Name | None = None
    supplement: tuple[EntityComparison, ...] = Field(default=(), max_length=8)

    @model_validator(mode="after")
    def check_fields(self):
        left = {self.left.field, *(pair.left for pair in self.pairs)}
        right = {self.right.field, *(pair.right for pair in self.pairs)}
        if len(left) != len(self.pairs) + 1 or len(right) != len(self.pairs) + 1:
            raise ValueError("An association cannot reuse a field within either side.")
        if self.valid_to is not None and (self.method != "effective" or self.valid_to in right):
            raise ValueError("valid_to must be a separate right-side field on an effective association.")
        if self.supplement and (self.method != "exact" or len(self.supplement) < 3
                                or len({field.left for field in self.supplement}) != len(self.supplement)
                                or len({field.right for field in self.supplement}) != len(self.supplement)):
            raise ValueError("概率补匹配需要精确主关联及至少三个不同的对比字段。")
        return self

    @model_serializer(mode="wrap")
    def preserve_exact_format(self, handler):
        data = handler(self)
        if self.method == "exact":
            data.pop("method", None)
        if not self.pairs:
            data.pop("pairs", None)
        if self.valid_to is None:
            data.pop("valid_to", None)
        if not self.supplement:
            data.pop("supplement", None)
        return data


class Proposal(Contract):
    standard_ref: StandardRef | None
    standard_reason: Note
    objective: Note
    row_grain: Note
    filters: list[Equality] = Field(max_length=12)
    mappings: dict[Name, Mapping] = Field(max_length=100)
    join: Link | None
    questions: list[Note] = Field(max_length=12)
    extra_joins: list[Link] = Field(default_factory=list, max_length=MAX_SOURCES - 2)


class RunRequest(Contract):
    requirement: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=2000)]
    source_refs: tuple[Name, ...] | None = Field(default=None, min_length=2, max_length=MAX_SOURCES)
    standard_ref: StandardRef | None = None
    purpose_ref: Name | None = None
    ai_review: bool = False


class MappingDecision(Contract):
    kind: Literal["mapping"]
    decision: Literal["approve", "reject"]
    plan_digest: Digest
    note: Note
    replacement: Proposal | None = None
    confirmed_joins: list[str] = Field(default_factory=list, max_length=MAX_SOURCES - 1)


class ExpertAnswer(Contract):
    question_id: Name
    answer: Note
    candidate: Annotated[str, StringConstraints(min_length=1, max_length=300)] | None = None


class ClarificationRequest(Contract):
    plan_digest: Digest
    revision: int = Field(ge=0)
    answers: tuple[ExpertAnswer, ...] = Field(min_length=1, max_length=12)


class AIReviewRequest(Contract):
    plan_digest: Digest
    revision: int = Field(ge=0)


class AIAnswer(Contract):
    question_id: Name
    basis: Literal["relationship", "probabilistic", "quality_policy", "unresolved"]
    answer: Note
    evidence_ref: Annotated[str, StringConstraints(min_length=1, max_length=300)] | None = None


class AIReviewProposal(Contract):
    answers: tuple[AIAnswer, ...] = Field(default=(), max_length=40)
    supplement: tuple[EntityComparison, ...] = Field(default=(), max_length=8)
    anchor_candidate: Annotated[str, StringConstraints(min_length=1, max_length=300)] | None = None


class ReleaseDecision(Contract):
    kind: Literal["release"]
    decision: Literal["approve", "reject"]
    version: str
    content_digest: Digest
    purpose_ref: Name
    note: Note


Decision = Annotated[MappingDecision | ReleaseDecision, Field(discriminator="kind")]
