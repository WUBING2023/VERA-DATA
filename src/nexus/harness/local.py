"""Plan freely over authorized local files or run a registered goal. No service, publication or source writes."""
import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from pydantic import Field, ValidationError, model_serializer, model_validator

from ..contracts import Contract, Name, Note, Source
from ..governance_dag import DagScope
from ..model import ChatModel
from ..sources import SourceError, read_source
from ..store import digest
from .contracts import TableTask
from .event_counts import EventCount, project_csv
from .databases import (RuleStore, load_tables, path_below, principal, readonly, sqlite_snapshot,
                        postgres_snapshot, postgres_readonly)
from .request import for_goal, select_goal
from .runtime import LocalModelPolicy, Result
from .tables import run_table


class LocalSource(Contract):
    file: str | None = None
    service: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]{0,47}$")
    database_schema: Name = "public"
    table: str | None = Field(default=None, min_length=1, max_length=256)
    primary: tuple[Name, ...] = Field(default=(), max_length=10)
    # Only these columns enter the harness. Non-null values declare identifier namespaces.
    columns: dict[Name, Name | None] = Field(min_length=1, max_length=96)
    # Explicitly map model-safe aliases to original top-level headers. An inferred
    # field_N must never silently select the Nth column of a changed file.
    headers: dict[Name, str] = Field(default_factory=dict, max_length=96)
    label: str | None = Field(default=None, min_length=1, max_length=160)
    labels: dict[Name, str] = Field(default_factory=dict, max_length=96)
    event_count: EventCount | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        # Preserve existing grants, revision tokens and knowledge fingerprints.
        data = handler(self)
        if self.event_count is None:
            data.pop("event_count", None)
        return data

    @model_validator(mode="after")
    def one_location(self):
        if (self.file is None)==(self.service is None) or (self.service and not self.table):
            raise ValueError("Choose one file or one registered PostgreSQL service with its physical table.")
        if self.file is not None and (not self.file.strip() or self.database_schema!="public"):
            raise ValueError("Invalid local source.")
        if not self.labels.keys() <= self.columns.keys() or any(not 0<len(v)<=160 for v in self.labels.values()):
            raise ValueError("Only labels of explicitly granted columns are permitted.")
        if self.event_count:
            result = self.event_count.output
            if (not self.file or self.table or not self.file.lower().removesuffix(".gz").endswith((".csv",".tsv"))
                    or not self.primary or len(set(self.primary)) != len(self.primary)
                    or result in self.primary or set(self.columns) != {*self.primary, result}
                    or self.columns[result] is not None or not self.headers.keys() <= set(self.primary)):
                raise ValueError("Event projection requires only group keys and a new numeric count.")
        return self

    def load(self, root, role, *, reader=None):
        path = None if self.service else path_below(root, self.file)
        connector = "postgresql" if self.service else path.suffix.lower().lstrip(".")
        if not self.headers.keys() <= self.columns.keys():
            raise ValueError("Every header alias must be granted.")
        if self.event_count or (path and not self.table and path.name.lower().endswith((".csv.gz",".tsv.gz"))):
            return project_csv(path, role, self)
        physical = {name: self.headers.get(name, name) for name in self.columns}
        if len(set(physical.values())) != len(physical):
            raise ValueError("Duplicate source column.")
        if self.service:
            if reader is None:
                with postgres_readonly(self.service) as db:
                    snapshot = postgres_snapshot(db,self.database_schema,self.table,role,physical)
            else:
                snapshot = postgres_snapshot(reader,self.database_schema,self.table,role,physical)
            physical = {col: col for col in physical}
        elif connector in {"db", "sqlite", "sqlite3"} and self.table:
            if reader is None:
                with readonly(path) as db:
                    snapshot = sqlite_snapshot(db, self.table, role, physical)
            else:
                snapshot = sqlite_snapshot(reader, self.table, role, physical)
            physical = {col: col for col in physical}
        elif connector in {"csv", "tsv", "ndjson", "parquet"} and not self.table:
            snapshot = read_source(Source(id=role, location=str(path), connector=connector))
        else:
            raise ValueError("Choose CSV, TSV, NDJSON, Parquet or an authorized database table.")
        by_path = {field.path: field for field in snapshot.fields.values()}
        fields = {}
        for name, namespace in self.columns.items():
            header = physical[name]
            field = by_path.get((header,))
            if field is None or any(header not in r["data"] for r in snapshot.records):
                raise ValueError(f"Missing or non-flat column {role}.{name}.")
            fields[name] = field.model_copy(update={"path": (name,), "namespace": namespace})
        records = [{"data": {key: row["data"][physical[key]] for key in fields}} for row in snapshot.records]
        return snapshot.model_copy(update={"fields": fields, "records": records})


class LocalWorkspace(Contract):
    sources: dict[Name, LocalSource] = Field(min_length=1, max_length=8)
    organization: Name | None = None
    purpose: Name | None = None
    rulebook: RuleStore | None = None
    writable: dict[Name, frozenset[Name]] = Field(default_factory=dict)
    max_steps: int = Field(default=18, ge=1, le=32)
    allow_row_tables: bool = Field(default=True, strict=True)

    @model_validator(mode="after")
    def readonly_projection(self):
        derived = {key for key, src in self.sources.items() if src.event_count}
        if derived.intersection(self.writable) or (
            self.rulebook and any(rule.source in derived for rule in self.rulebook.standards)
        ):
            raise ValueError("Event count projections are read-only.")
        return self


def _local_scope(workspace):
    policy = {name: sorted(names) for name, names in workspace.writable.items()}
    return DagScope(organization=workspace.organization or "local", principal=principal(),
                    purpose=workspace.purpose or "planning", policy_fingerprint=digest([workspace.model_dump(
                        mode="json", exclude={"writable", "max_steps"}), policy]))


def plan_files(workspace, root, requirement, planner, *, grouping_answer=None):
    from .agent import plan_request, LocalPlanner
    from .event_windows import relevant

    if not requirement.strip() or len(requirement) > 4000 or not workspace.writable.keys() <= workspace.sources.keys():
        raise ValueError("Invalid requirement or writable source.")
    tables = load_tables(workspace, root)
    timed=relevant(workspace,requirement)
    if isinstance(planner, LocalPlanner) and isinstance(getattr(planner, "model", None), ChatModel):
        from .ordinary import run, Transport
        # Scripted harnesses still have their original method contracts. Normal
        # questions are automatically bound to the shared algorithm first.
        if workspace.allow_row_tables or workspace.rulebook:
            # Adding new derived columns uses the original transformation
            # planner. It can preserve raw values and handle chained steps.
            derived = any(set(k)-tables[t].fields.keys() for t,k in workspace.writable.items())
            if derived and not timed and not grouping_answer and not workspace.rulebook and not any(x.table for x in workspace.sources.values()):
                return plan_request(requirement, tables, planner=planner, scope=_local_scope(workspace),
                                    writable=workspace.writable, max_steps=workspace.max_steps,
                                    allow_row_tables=workspace.allow_row_tables)
            ask = Transport(planner, workspace.max_steps)
            result = run(workspace, root, tables, _local_scope(workspace), requirement, ask,
                         allow_legacy=not workspace.rulebook,grouping_answer=grouping_answer)
            if result is not None:
                return result
            if timed:
                raise ValueError("event_window_not_applied")
            from dataclasses import replace
            legacy = plan_request(requirement, tables, planner=planner, scope=_local_scope(workspace),
                                  writable=workspace.writable, max_steps=workspace.max_steps-len(ask.receipts),
                                  allow_row_tables=workspace.allow_row_tables)
            return replace(legacy, planning={**legacy.planning, "intent_calls":ask.receipts})
    if timed:
        raise ValueError("event_window_not_applied")
    if grouping_answer:
        raise ValueError("category_context_changed")
    return plan_request(requirement, tables, planner=planner, scope=_local_scope(workspace),
                        writable=workspace.writable, max_steps=workspace.max_steps,
                        allow_row_tables=workspace.allow_row_tables)


class LocalGoal(Contract):
    description: Note
    task: TableTask
    max_steps: int = Field(default=8, ge=1, le=32)


class Job(Contract):
    base: LocalSource
    reference: LocalSource | None = None
    writable: frozenset[Name] = frozenset()
    goals: dict[Name, LocalGoal] = Field(min_length=1, max_length=32)


def execute(job: Job, root: Path, *, goal=None, requirement=None, policy=None):
    if (goal is None) == (requirement is None):
        raise ValueError("Choose a goal or provide a requirement.")
    if requirement is not None:
        if policy is None:
            raise ValueError("A local model is required for a natural language request.")
        goal = select_goal(requirement, {k: g.description for k, g in job.goals.items()}, policy)
        if isinstance(goal, Result):
            return None, goal
    if goal not in job.goals:
        raise ValueError("Unknown goal.")
    selected = job.goals[goal]
    base = job.base.load(root, "base")
    reference = None
    if selected.task.needs_reference:
        if job.reference is None:
            raise ValueError("This goal requires a reference file.")
        reference = job.reference.load(root, "reference")
    scope = DagScope(organization="local", principal="operator", purpose="preview",
                     policy_fingerprint=digest([goal, selected.model_dump(mode="json"), sorted(job.writable),
                                                job.base.columns, job.base.headers,
                                                job.reference.columns if reference else None,
                                                job.reference.headers if reference else None]))
    result = run_table(selected.task, base, reference, scope=scope, allowed=frozenset({"read_frozen", "transform"}),
                       writable=job.writable, max_steps=selected.max_steps,
                       policy=for_goal(policy, selected.description) if policy is not None else None)
    return goal, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--goal", help="Run a named goal with the deterministic policy.")
    mode.add_argument("--ask", action="store_true", help="Read a request from stdin and use the configured local model.")
    parser.add_argument("--output", type=Path, help="Write candidate values to a new private JSON file.")
    args = parser.parse_args()
    try:
        path = args.config.resolve(strict=True)
        payload = path.read_bytes()
        requirement = sys.stdin.read(4001) if args.ask else None
        config = json.loads(payload)
        if args.ask and isinstance(config, dict) and "sources" in config:
            from .agent import LocalPlanner
            workspace = LocalWorkspace.model_validate_json(payload)
            name = "agent"
            result = plan_files(workspace, path.parent, requirement, LocalPlanner(ChatModel.from_env()))
        else:
            job = Job.model_validate_json(payload)
            name, result = execute(job, path.parent, goal=args.goal, requirement=requirement,
                                   policy=LocalModelPolicy(ChatModel.from_env()) if args.ask else None)
        if args.output and result.status == "candidate":
            with open(args.output, "x", encoding="utf-8", opener=_private_file) as stream:
                json.dump(result.value, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.write("\n")
    except ValidationError as error:
        problems = error.errors(include_input=False, include_context=False, include_url=False)
        parser.error(json.dumps(problems, ensure_ascii=False))
    except (SourceError, ValueError, OSError, sqlite3.Error) as error:
        parser.error(str(error))
    visible = ("turn", "stage", "dependencies", "repair", "helper", "automatic", "revised", "deliverable",
                "method", "origin", "handles", "params", "following", "tool", "preset",
               "decision", "usable", "counts", "result_handle")
    steps = [{k: row[k] for k in visible if k in row} for row in result.trace]
    print(json.dumps({"goal": name, "status": result.status, "reason": result.reason,
                      "planning": result.planning, "steps": steps},
                     ensure_ascii=False, indent=2))
    return {"candidate": 0, "review": 3, "blocked": 4}[result.status]


def _private_file(path, flags):
    return os.open(path, flags, 0o600)


if __name__ == "__main__":
    sys.exit(main())
