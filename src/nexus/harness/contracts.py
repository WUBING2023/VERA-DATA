"""Server-bound goals. Only the deployment chooses the permitted inputs and outputs."""
from pydantic import Field, model_validator

from ..contracts import Contract, KeyPair, Name, Note


class Lookup(Contract):
    keys: tuple[KeyPair, ...] = Field(default=(), max_length=4)
    discover_by: tuple[Name, ...] = Field(default=(), max_length=4)
    value: Name
    target: Name
    corroborate: Name | None = None

    @model_validator(mode="after")
    def check_identity(self):
        if bool(self.keys) == bool(self.discover_by) or len(set(self.discover_by)) != len(self.discover_by):
            raise ValueError("Specify explicit keys or distinct identifier namespaces, exclusively.")
        return self


class Summary(Contract):
    group: Name
    sum_integer: Name | None = None


class TableTask(Contract):
    """An empty task profiles the base snapshot."""
    date_column: Name | None = None
    lookup: Lookup | None = None
    summary: Summary | None = None
    discover: bool = False
    compare_by: Name | None = None

    @model_validator(mode="after")
    def validate_goal(self):
        if sum(map(bool, (self.discover, self.compare_by, self.date_column or self.lookup or self.summary))) > 1:
            raise ValueError("Discovery and batch comparison are standalone goals.")
        return self

    @property
    def needs_reference(self):
        return bool(self.lookup or self.discover or self.compare_by)


class PreviewRequest(Contract):
    requirement: str = Field(min_length=1, max_length=4000, pattern=r"\S")


class Preview(Contract):
    """A named, purpose-bound recipe permitted by the deployment."""
    purpose: Name
    base: Name
    reference: Name | None = None
    columns: dict[Name, tuple[Name, ...]]
    description: Note
    task: TableTask
    max_steps: int = Field(default=8, ge=1, le=32)
    local_model: bool = False
    allow_request: bool = False

    @model_validator(mode="after")
    def check_reference(self):
        if self.allow_request and not self.local_model:
            raise ValueError("Natural language routing requires an approved local model.")
        sources = {self.base} | ({self.reference} if self.reference else set())
        if set(self.columns) != sources or any(not c or len(set(c)) != len(c) for c in self.columns.values()):
            raise ValueError("List the approved fields for each bound source.")
        if self.base == self.reference or self.task.needs_reference != bool(self.reference):
            raise ValueError("Bind a distinct reference exactly when required.")
        return self


class AgentWorkspace(Contract):
    """One opt-in workspace per authorized purpose. No tasks or output recipes."""
    columns: dict[Name, tuple[Name, ...]] = Field(min_length=1, max_length=8)
    writable: dict[Name, frozenset[Name]] = Field(default_factory=dict)
    max_steps: int = Field(default=18, ge=1, le=32)

    @model_validator(mode="after")
    def check_fields(self):
        if not self.writable.keys() <= self.columns.keys() or any(
            not 1 <= len(cols) <= 96 or len(set(cols)) != len(cols) for cols in self.columns.values()
        ):
            raise ValueError("Invalid agent workspace projection.")
        return self
