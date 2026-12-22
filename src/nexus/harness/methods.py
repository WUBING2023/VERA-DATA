"""Host-installed planning methods. A method compiles into a verified tool or a table task."""
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from ..contracts import Contract, Name, Snapshot, SourceField
from .contracts import Lookup, Summary, TableTask
from .investigation import (EntityFields, Hint, Probe, QA, entity_tool, excerpt_tool, probe_tool,
                            qa_tool, statistics_tool)
from .warehouse import (Balance, Edges, Reconcile, Sync, balance_field, balance_tool, dependency_review, layers_tool,
                        sync_tool, totals_tool)
from .research_tools import parse_integer, rank_links, vote_labels
from .runtime import Tool


class Empty(Contract):
    pass


class Column(Contract):
    column: Name


class Parse(Column):
    target: Name


class Vote(Contract):
    first: Name
    second: Name
    third: Name
    target: Name


class Append(Contract):
    value: Name
    target: Name


class Fuse(Append):
    corroborate: Name


@dataclass(frozen=True)
class Method:
    name: str
    description: str
    origin: str
    params: type[Contract]
    arity: tuple[int, int]
    build: Callable[[list[Snapshot], Contract], TableTask | Tool]
    output: Literal["report", "table", "summary", "subset"] = "report"
    # Newly added fields must be authorized by the host. Existing fields are immutable
    # except for the explicit date normalization task.
    additions: Callable[[list[Snapshot], Contract], dict[str, SourceField]] | None = None
    observe: Callable | None = None
    revision: str = "1"
    # The host declares effects and zero-based positions that cannot consume aggregates.
    edit_param: str | None = None
    detail_inputs: tuple[int, ...] = ()

    # Per input, map parameter roles to accepted field types. Empty types accept any column.
    bindings: tuple[dict[str, tuple[str, ...]], ...] = ()

    # Public names only. Never send report values or data-derived dictionary keys.
    report_fields: tuple[str, ...] = ()
    # Input meanings in positional order. Never inferred from source names.
    input_roles: tuple[str, ...] = ()
    # Return only public role names and counts when a verified computation needs a scope check.
    review_roles: Callable | None = None

    @property
    def field_roles(self):
        return self.bindings or getattr(self.build, "bindings", ())

    def describe(self):
        return {"description": self.description, "inputs_min_max": self.arity,
                "params": self.params.model_json_schema(), "output": self.output,
                **({"edits_existing": self.edit_param} if self.edit_param else {}),
                **({"adds_column": True} if self.additions else {}),
                **({"input_roles": self.input_roles} if self.input_roles else {}),
                **({"field_roles": self.field_roles} if self.field_roles else {}),
                **({"detail_inputs": self.detail_inputs} if self.detail_inputs else {})}


class MissingIdentityRole(ValueError):
    """The two inputs have no common host-declared key role."""


def _lookup(tables, params):
    base, reference = tables
    # A model may choose sources, never omit a shared identity boundary.
    roles = {f.namespace for f in base.fields.values() if f.namespace} & {
        f.namespace for f in reference.fields.values() if f.namespace}
    if not roles:
        raise MissingIdentityRole
    if len(roles) > 4:
        raise ValueError("Unresolved identifier scope.")
    return TableTask(lookup=Lookup(discover_by=tuple(sorted(roles)), **params.model_dump()))


def _attribute(tables, params):
    if params.value not in tables[1].fields:
        raise ValueError("Missing attribute.")
    field = tables[1].fields[params.value]
    return {params.target: field.model_copy(update={"path": (params.target,)})}


def _labels(tables, params):
    fields = tables[0].fields
    names = {params.first, params.second, params.third}
    if len(names) != 3 or any(n not in fields or fields[n].type != "text" or fields[n].namespace for n in names):
        raise ValueError("Expected three distinct non-identifier text labels.")
    return {params.target: SourceField(type="text", path=(params.target,))}


def _numeric(tables, params):
    field = tables[0].fields.get(params.column)
    if not field or field.type != "text" or field.namespace:
        raise ValueError("Expected a non-identifier text field.")
    return {params.target: SourceField(type="integer", path=(params.target,))}


def _ranking(tables, params):
    field = tables[0].fields.get(params.column)
    if not field or field.type not in {"integer", "text"}:
        raise ValueError("Expected a text or integer field.")
    return rank_links


def default_methods():
    text, number = ("text",), ("integer",)
    key = ("integer", "text")
    return [
        Method("profile_table", "Missing/distinct counts only. Unneeded for known schemas.", "Nexus", Empty, (1, 1),
               lambda t, p: TableTask(), observe=lambda value: value),
        Method("rank_links", "Rank column overlap vs later tables. No matching or join.",
               "LakeBench", Column, (2, 8), _ranking, observe=lambda value: value, bindings=({"column": key},)),
        Method("discover_keys", "Suggest exact key pairs when keys are unknown.",
               "Nexus", Empty, (2, 2), lambda t, p: TableTask(discover=True), observe=lambda value: value[:10]),
        Method("normalize_date", "Edit non-ISO text dates in place. Reject ambiguity.",
               "Nexus", Column, (1, 1), lambda t, p: TableTask(date_column=p.column), "table", edit_param="column", bindings=({"column": text},)),
        Method("parse_integer", "Signed text with optional thousands commas → integer target. No ID or decimal.",
               "AutoDCWorkflow", Parse, (1, 1), lambda t, p: parse_integer, "table", _numeric, bindings=({"column": text},)),
        Method("vote_labels", "Three text columns → majority target. Require two normalized votes per row.",
               "MaDI-Bench", Vote, (1, 1), lambda t, p: vote_labels, "table", _labels,
               bindings=({"first": text, "second": text, "third": text},)),
        Method("append_lookup", "[base, reference] append reference value as target. Requires complete nonblank reference values for every base row. Uses all shared ID roles. Costs 3–4 steps.",
               "Nexus", Append, (2, 2), _lookup, "table", _attribute, input_roles=("base_table", "reference_table"), bindings=({}, {"value": ()})),
        Method("fuse_values", "Like append_lookup with mandatory corroboration by base text.",
               "Nexus foundation_values", Fuse, (2, 2), _lookup, "table", _attribute,
               input_roles=("base_table", "reference_table"), bindings=({"corroborate": text}, {"value": text})),
        Method("summarize_groups", "Returns group and rows. Optional sum_integer adds a sum column to EVERY output row. For counts alone omit it.", "Nexus", Summary, (1, 1),
               lambda t, p: TableTask(summary=p), "summary",
               bindings=({"group": key, "sum_integer": number},)),
        Method("compare_batches", "[current, prior] changed IDs by unique key. Inserted = only in current, removed = only in prior.",
               "Nexus", Column, (2, 2), lambda t, p: TableTask(compare_by=p.column),
               bindings=({"column": key}, {"column": key}),
               input_roles=("current_table", "prior_table"), report_fields=("inserted", "removed", "updated")),
        *track_methods(),
    ]


def _checked(tool, *bindings):
    """Validate model-supplied field roles before an operator sees the data."""
    def build(tables, params):
        for i, roles in enumerate(bindings):
            fields = tables[i].fields
            for role, kinds in roles.items():
                field = fields.get(getattr(params, role))
                if field is None or (kinds and field.type not in kinds):
                    raise ValueError("Incompatible field.")
        if tool is totals_tool:
            left, right = tables
            if (left.fields[params.group].type != right.fields[params.output_group].type
                    or len({params.output_group, params.output_count, params.output_sum}) != 3):
                raise ValueError("Incompatible aggregate fields.")
        return tool if isinstance(tool, Tool) else tool(tables, params)
    build.bindings = bindings
    return build


def track_methods():
    key, text, number = ("integer", "text"), ("text",), ("integer",)
    jobs = {"connection": key, "job": key, "status": text}
    return [
        Method("link_entities", "[left, right] final unique ID pairs by normalized name and exact type. Excludes ambiguous matches.",
               "KGI-Bench", EntityFields, (2, 2), _checked(entity_tool,
                   {"left_id": key, "left_label": text, "left_type": key},
                   {"right_id": key, "right_label": text, "right_type": key}),
               input_roles=("left_table", "right_table"), report_fields=("left", "right")),
        Method("column_stats", "Row count, finite numeric count and median, plus mode of nonempty raw values "
               "(ties use the smallest string representation). Comma text is nonnumeric.",
               "DataGovBench", Column, (1, 1), _checked(statistics_tool, {"column": (*key, "number")}),
               report_fields=("rows", "numeric", "median", "mode")),
        Method("qa_signals", "Counts all input rows, complete question-answer pairs, and complete pairs "
               "with reasoning or conclusion markers separately. Retain incomplete pairs in the input total.",
               "DataPrep", QA, (1, 1), _checked(qa_tool, {"question": text, "answer": text}),
               report_fields=("rows", "complete", "with_relations", "conclusions")),
        Method("probe_relation", "Keep rows where column is present or missing (null or blank).", "DataAgentBench", Probe, (1, 1),
               _checked(probe_tool, {"column": ()}), "subset"),
        Method("schema_excerpt", "Produce a requested schema excerpt, retaining IDs. Each hint is one literal identifier.",
               "BIRD", Hint, (1, 8), lambda t, p: excerpt_tool, observe=lambda v: v),
        Method("dependency_layers", "Earliest parallel layers, each sorted by node identifier (model). "
               "parent names prerequisites in the SAME identifier domain. Repeated edges allowed. "
               "Blank parent means root. Referenced but undeclared nodes are external roots.",
               "Spider 2.0", Edges, (1, 1), _checked(layers_tool, {"model": text, "parent": text}),
               review_roles=dependency_review),
        Method("reconcile_sync", "[before, after] For every connection across both snapshots, report the unique "
               "new job ID with terminal state or pending, ambiguous for several new jobs, no_new_job for none.",
               "ELT", Sync, (2, 2), _checked(sync_tool, jobs, jobs),
               input_roles=("before_table", "after_table"), report_fields=("connection", "job", "state")),
        Method("reconcile_totals", "Audit the second table against the eligible detail rows in the FIRST input. "
               "Internally counts rows and sums amount per group. Returns discrepancy counts. "
               "Missing = absent from second, unexpected = only in second.", "data-eng-bench", Reconcile, (2, 2),
               _checked(totals_tool, {"group": key, "amount": number},
                        {"output_group": key, "output_count": number, "output_sum": number}),
               observe=lambda v: v, detail_inputs=(0,),
               input_roles=("baseline_detail", "audited_summary"),
               report_fields=("passed", "missing", "unexpected", "count_mismatch", "sum_mismatch")),
        Method("daily_balance", "Per-row daily closing balance target by account. Needs ISO day, integer delta and complete history.",
               "TPC-DI", Balance, (1, 1), _checked(balance_tool, {"account": key, "day": text, "amount": number}),
               "table", balance_field, detail_inputs=(0,)),
    ]
