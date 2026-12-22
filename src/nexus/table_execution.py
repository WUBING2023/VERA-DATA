"""Govern flat tables without collecting row data or lineage into application memory."""

from pathlib import Path

import polars as pl

from .contracts import Proposal, Standard
from .governance import PlanError, links_for, plan_issues
from .relationships import advanced, relationship_id
from .store import Store, canonical, file_digest
from .table_io import ROW, TableSnapshot, table_rows, valid_value, write_table
from .table_relationships import FAILURE, MARGIN, SCORE, TARGET, resolve_table


TABLE_EXECUTOR = "nexus-columnar-1"
FIRST = "__first"
CONFLICT = "__conflict"
DISPOSITION = "__disposition"
REASONS = "__reasons"
FAILED_RELATION = "__failed_relationship"
ACCEPTED, FILTERED, QUARANTINED, DUPLICATE = range(4)


def table_plan_issues(plan, standard, snapshots, evidence, confirmations=(), *, include_close=False,
                      strict_relationships=False) -> list[str]:
    issues = plan_issues(plan, standard, snapshots, evidence, confirmations, include_close=include_close,
                         strict_relationships=strict_relationships)
    if any(link.supplement for link in links_for(plan)):
        issues.append("概率补匹配目前使用行式执行。")
    if any(item.operator != "copy" for item in plan.mappings.values()):
        issues.append("列式执行当前支持直接字段映射。")
    return issues


def ref(source: str, column: str = ROW) -> str:
    return f"{source}.{column}"


def qualified(snapshot: TableSnapshot) -> pl.LazyFrame:
    return snapshot.scan().select(pl.col(name).alias(ref(snapshot.source, name)) for name in (ROW, *snapshot.fields))


def classify_keys(frame: pl.LazyFrame, base: TableSnapshot, primary) -> pl.LazyFrame:
    key = pl.col(ref(base.source, primary.field))
    valid = valid_value(key, base.fields[primary.field].type)
    distinct = frame.select(key.filter(valid).n_unique()).collect(engine="streaming").item()
    if distinct == base.record_count:
        return frame.with_columns(pl.lit(True).alias(FIRST), pl.lit(False).alias(CONFLICT))
    columns = [ref(base.source, column) for column in base.fields]
    frame = frame.with_columns(pl.struct(columns).is_first_distinct().alias(FIRST))
    return frame.with_columns((valid & (pl.col(FIRST).cast(pl.UInt32).sum().over(key) > 1)).alias(CONFLICT))


def target_error(field, value: pl.Expr) -> pl.Expr:
    invalid = ~valid_value(value, field.type)
    if field.nullable:
        invalid = invalid & value.is_not_null()
    reason = pl.when(invalid).then(pl.lit(f"{field.id}:missing_or_wrong_type"))
    if field.values:
        reason = reason.when(value.is_not_null() & ~value.is_in(field.values)).then(pl.lit(f"{field.id}:out_of_domain"))
    if field.minimum is not None:
        reason = reason.when(value < field.minimum).then(pl.lit(f"{field.id}:below_minimum"))
    if field.maximum is not None:
        reason = reason.when(value > field.maximum).then(pl.lit(f"{field.id}:above_maximum"))
    return reason.otherwise(pl.lit(None, dtype=pl.String))


def fuzzy_score_columns(plan: Proposal) -> list[dict]:
    return [{"id": relationship_id(link), "score": f"__link_score_{index}", "margin": f"__link_margin_{index}"}
            for index, link in enumerate(links_for(plan)) if link.method == "fuzzy"]


def table_outcomes(plan: Proposal, standard: Standard, snapshots: dict[str, TableSnapshot]) -> pl.LazyFrame:
    base = snapshots[plan.join.left.source]
    primary = plan.mappings[standard.primary_key]
    rows = classify_keys(qualified(base), base, primary)
    links = links_for(plan)
    has_advanced = any(advanced(link) for link in links)
    scores = {entry["id"]: entry for entry in fuzzy_score_columns(plan)}
    failures = []
    for index, link in enumerate(links):
        left_source, right_source = snapshots[link.left.source], snapshots[link.right.source]
        relation = relationship_id(link)
        missing = pl.col(ref(right_source.source)).is_null()
        if not advanced(link):
            left = ref(left_source.source, link.left.field)
            right = ref(right_source.source, link.right.field)
            kind = right_source.fields[link.right.field].type
            lookup = qualified(right_source).filter(valid_value(pl.col(right), kind))
            rows = rows.join(lookup, left_on=left, right_on=right, how="left", maintain_order="left", coalesce=False)
            failures.append(pl.when(missing).then(pl.lit("unmatched_relationship")))
            continue
        target_column, failure_column = f"__link_target_{index}", f"__link_failure_{index}"
        columns = [pl.col(ROW), pl.col(TARGET).alias(target_column), pl.col(FAILURE).alias(failure_column)]
        if relation in scores:
            columns.extend([pl.col(SCORE).alias(scores[relation]["score"]), pl.col(MARGIN).alias(scores[relation]["margin"])])
        resolved = resolve_table(left_source, right_source, link).rows.select(columns)
        rows = rows.join(resolved, left_on=ref(left_source.source), right_on=ROW,
                         how="left", maintain_order="left")
        rows = rows.join(qualified(right_source), left_on=target_column, right_on=ref(right_source.source),
                         how="left", maintain_order="left", coalesce=False)
        failures.append(pl.when(missing).then(pl.coalesce(pl.col(failure_column), pl.lit("unmatched_relationship"))))
    mapped = {field.id: pl.col(ref(plan.mappings[field.id].source, plan.mappings[field.id].field))
              for field in standard.fields}
    targets = rows.with_columns(value.alias(name) for name, value in mapped.items())
    errors = pl.concat_list(target_error(field, pl.col(field.id)) for field in standard.fields).list.drop_nulls()
    is_duplicate = ~pl.col(FIRST)
    is_conflict = pl.col(CONFLICT)
    has_no_match = pl.any_horizontal(pl.col(ref(link.right.source)).is_null() for link in links)
    is_invalid = errors.list.len() > 0
    filters = [(pl.col(item.field) == item.equals).fill_null(False) for item in plan.filters]
    keep = pl.all_horizontal(filters) if filters else pl.lit(True)
    disposition = (
        pl.when(is_duplicate).then(pl.lit(DUPLICATE))
        .when(is_conflict | has_no_match | is_invalid).then(pl.lit(QUARANTINED))
        .when(keep).then(pl.lit(ACCEPTED)).otherwise(pl.lit(FILTERED))
    )
    unmatched = pl.concat_list(pl.coalesce(failures)) if has_advanced else pl.lit(["unmatched_relationship"])
    reasons = (
        pl.when(is_duplicate).then(pl.lit(["exact_duplicate"]))
        .when(is_conflict).then(pl.lit(["conflicting_primary_key"]))
        .when(has_no_match).then(unmatched).otherwise(errors)
    )
    row_refs = [ref(base.source), *(ref(link.right.source) for link in links)]
    details = [name for score in scores.values() for name in (score["score"], score["margin"])]
    if has_advanced:
        missing_at = pl.coalesce(pl.when(pl.col(ref(link.right.source)).is_null()).then(pl.lit(relationship_id(link)))
                                 for link in links)
        details.append(pl.when(~is_duplicate & ~is_conflict).then(missing_at).alias(FAILED_RELATION))
    return targets.select(*mapped, *row_refs, disposition.alias(DISPOSITION), reasons.alias(REASONS), *details)


def execute_tables(
    store: Store, plan: Proposal, standard: Standard, snapshots: dict[str, TableSnapshot], refs: dict[str, str],
    evidence: list[dict], confirmations=(), *, persist: bool = True, strict_relationships: bool = False,
) -> dict:
    issues = table_plan_issues(plan, standard, snapshots, evidence, confirmations, strict_relationships=strict_relationships)
    if issues:
        raise PlanError("；".join(issues))
    links = links_for(plan)
    sources = [plan.join.left.source, *(link.right.source for link in links)]
    targets = [field.id for field in standard.fields]
    scores = fuzzy_score_columns(plan)
    details = [column for score in scores for column in (score["score"], score["margin"])]
    advanced_ids = {relationship_id(link) for link in links if advanced(link)}
    files = {}
    with store.file_workspace() as scratch:
        workspace = Path(scratch)
        outcomes = workspace / "outcomes.parquet"
        write_table(table_outcomes(plan, standard, snapshots), outcomes)
        view = pl.scan_parquet(outcomes, glob=False, low_memory=True)
        accepted = view.filter(pl.col(DISPOSITION) == ACCEPTED)
        counts = dict(view.group_by(DISPOSITION).len().collect(engine="streaming").iter_rows())
        lineage_count, keys = accepted.select(pl.len(), pl.col(standard.primary_key).n_unique()).collect(engine="streaming").row(0)
        files_to_write = {
            "data": accepted.select(targets),
            "lineage": accepted.select(standard.primary_key, *(ref(source) for source in sources), *details),
            "exceptions": view.filter(pl.col(DISPOSITION).is_in([QUARANTINED, DUPLICATE])).select(
                pl.col(ref(sources[0])).alias("row_number"),
                pl.when(pl.col(DISPOSITION) == QUARANTINED).then(pl.lit("quarantined"))
                .otherwise(pl.lit("duplicate_removed")).alias("disposition"),
                pl.col(REASONS).alias("reasons"),
                *([pl.col(FAILED_RELATION).alias("relationship")] if advanced_ids else []),
            ),
        }
        for name, artifact in files_to_write.items():
            path = workspace / f"{name}.parquet"
            write_table(artifact, path)
            files[name] = store.put_file(path) if persist else file_digest(path)

    total = snapshots[sources[0]].record_count
    accepted_rows = counts.get(ACCEPTED, 0)
    recheck = {
        "row_accounting": sum(counts.values()) == total,
        "primary_key_unique": keys == accepted_rows,
        "source_lineage_complete": lineage_count == accepted_rows,
        "has_rows": accepted_rows > 0,
    }
    measurement_fields = (
        "id", "label", "definition", "matches", "left_records", "right_key_count", "right_distinct",
        "right_duplicate_keys", "invalid_right_rows", "conflicting_groups", "comparison_limit",
        "exceptions_by_reason", "nonidentical_text_matches",
    )
    relationships = [{key: item[key] for key in measurement_fields} for item in evidence if item["id"] in advanced_ids]
    return {
        "files": files,
        "dictionary": {"standard_ref": standard.ref, "row_grain": standard.row_grain,
                       "primary_key": standard.primary_key,
                       "fields": [item.model_dump(mode="json") for item in standard.fields]},
        "quality": {"standard_ref": standard.ref, "source_records": total,
                    "lookup_records": sum(snapshots[source].record_count for source in sources[1:]),
                    "accepted": accepted_rows, "filtered": counts.get(FILTERED, 0),
                    "quarantined": counts.get(QUARANTINED, 0), "duplicates_removed": counts.get(DUPLICATE, 0),
                    "recheck": recheck, "passed": all(recheck.values()),
                    **({"relationships": relationships} if relationships else {})},
        "lineage": {"executor": TABLE_EXECUTOR, "source_snapshots": {source: refs[source] for source in sources},
                    "source_order": sources,
                    "columns": [{"target": field.id, "source": mapping.source, "field": mapping.field,
                                 "path": list(snapshots[mapping.source].fields[mapping.field].path),
                                 "operator": mapping.operator}
                                for field in standard.fields for mapping in [plan.mappings[field.id]]],
                    **({"relationship_score_columns": scores} if scores else {})},
    }


def lineage_entry(row: dict, bundle: dict) -> dict:
    primary = bundle["dictionary"]["primary_key"]
    lineage = bundle["lineage"]
    scores = [{"id": item["id"], "score": row[item["score"]], "margin": row[item["margin"]]}
              for item in lineage.get("relationship_score_columns", []) if row.get(item["score"]) is not None]
    return {"output_key": row[primary], "inputs": [
        {"source": source, "snapshot": lineage["source_snapshots"][source], "record": f"row:{row[ref(source)]}"}
        for source in lineage["source_order"]
    ], **({"relationship_scores": scores} if scores else {})}


def artifact_rows(path: Path, bundle: dict, kind: str):
    if kind == "data":
        yield from table_rows(path)
    elif kind == "quality":
        for row in table_rows(path):
            yield {"ref": f"row:{row['row_number']}", "disposition": row["disposition"], "reasons": row["reasons"],
                   **({"relationship": row["relationship"]} if row.get("relationship") else {})}
    else:
        for row in table_rows(path):
            yield lineage_entry(row, bundle)


def json_table_artifact(path: Path, bundle: dict, kind: str):
    if kind == "data":
        yield "["
    else:
        name = "exceptions" if kind == "quality" else "rows"
        yield canonical(bundle[kind])[:-1] + f',"{name}":['
    chunk = []
    separator = ""
    for row in artifact_rows(path, bundle, kind):
        chunk.append(canonical(row))
        if len(chunk) == 1024:
            yield separator + ",".join(chunk)
            separator = ","
            chunk.clear()
    if chunk:
        yield separator + ",".join(chunk)
    yield "]" if kind == "data" else "]}"
