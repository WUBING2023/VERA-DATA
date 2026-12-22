"""Measure competing exact keys on the rows an upstream association can reach."""

import polars as pl

from .autonomy_contracts import link_from_definition
from .contracts import Link
from .relationships import relationship_id, resolve
from .store import digest
from .table_io import ROW, TableSnapshot
from .table_relationships import TARGET, resolve_table


SELECTED_TARGET = "__selected_target"
MAX_ALTERNATIVES = 12
MAX_PLAN_ALTERNATIVES = 24
REACH_FIELDS = {"reachable_records", "reachable_matches", "reachable_disagreements", "reachable_search_limited", "reachable_scope"}


def target_rows(left, right, link: Link) -> pl.LazyFrame:
    if isinstance(left, TableSnapshot):
        return resolve_table(left, right, link).rows.select(ROW, TARGET)
    result = resolve(left, right, link)
    return pl.DataFrame({TARGET: pl.Series(result.targets, dtype=pl.UInt32)}).with_row_index(ROW).lazy()


def selected_rows(resolution: pl.LazyFrame, reached: pl.DataFrame | None) -> pl.LazyFrame:
    if reached is None:
        return resolution
    return resolution.join(reached.lazy(), on=ROW, how="semi")


def usable(item: dict) -> bool:
    return (item["types_match"] and item["namespace_matches"] is not False and not item["right_duplicate_keys"]
            and not item.get("comparison_limit") and item["matches"] > 0)


def measure_reached(left, right, chosen, selected, reach_count, evidence, budget: int) -> int:
    keys = set(chosen.get("equivalent_ids", ())) | {chosen["id"]}
    rivals = [item for item in evidence.values() if item["id"] not in keys
              and chosen["id"] not in item.get("equivalent_ids", ())
              and item["left"]["source"] == left.source and item["right"]["source"] == right.source
              and item.get("definition", {}).get("method", "exact") == "exact"
              and not item.get("definition", {}).get("supplement") and usable(item)
              and item["matches"] >= min(3, reach_count) and item["matches"] * 2 >= reach_count]
    rivals.sort(key=lambda item: (item["namespace_matches"] is not True, -item["matches"], item["id"]))
    chosen.update(reachable_records=reach_count, reachable_matches=reach_count - selected[TARGET].null_count())
    limit = min(MAX_ALTERNATIVES, budget)
    if len(rivals) > limit:
        chosen["reachable_search_limited"] = True
    reference = selected.lazy().rename({TARGET: SELECTED_TARGET})
    for item in rivals[:limit]:
        definition = item.get("definition") or {
            "left": item["left"], "right": item["right"], "cardinality": "many_to_one",
        }
        link = link_from_definition({**definition, "reason": "Measure against rows reached by the upstream path."})
        targets = target_rows(left, right, link).join(reference, on=ROW, how="inner")
        target = pl.col(TARGET)
        matches, disagreements = targets.select(
            target.count().alias("matches"),
            (target.is_not_null() & target.ne_missing(pl.col(SELECTED_TARGET))).sum().alias("disagreements"),
        ).collect(engine="streaming").row(0)
        item.update(reachable_records=reach_count, reachable_matches=matches, reachable_disagreements=disagreements)
    return min(len(rivals), limit)


def measure_chain(links: list[Link], snapshots: dict, evidence: list[dict]) -> list[dict]:
    root = links[0].left.source if links else None
    intermediate = {item.left.source for item in links} - {root}
    if not intermediate and not any("reachable_scope" in item for item in evidence):
        return evidence
    indexed = {item["id"]: {key: value for key, value in item.items() if key not in REACH_FIELDS} for item in evidence}
    reached = {root: None}
    paths = {root: ()}
    budget = MAX_PLAN_ALTERNATIVES
    for link in links:
        a, b = link.left.source, link.right.source
        key = relationship_id(link)
        current = indexed.get(key)
        if a not in reached or b in reached or not current or not usable(current):
            continue
        left, right = snapshots[a], snapshots[b]
        cohort = reached[a]
        size = left.record_count if isinstance(left, TableSnapshot) else len(left.records)
        measure = cohort is not None and 0 < cohort.height < size and link.method == "exact" and not link.supplement
        if cohort is not None:
            scope = digest(paths[a])
            for item in indexed.values():
                if item["left"]["source"] == a and item["right"]["source"] == b:
                    item["reachable_scope"] = scope
        if measure or b in intermediate:
            selected = selected_rows(target_rows(left, right, link), cohort)
            if measure:
                selected_frame = selected.collect(engine="streaming")
                budget -= measure_reached(left, right, current, selected_frame, cohort.height, indexed, budget)
                selected = selected_frame.lazy()
            if b in intermediate:
                reached[b] = selected.drop_nulls(TARGET).select(pl.col(TARGET).alias(ROW)).unique().collect(engine="streaming")
                paths[b] = (*paths[a], key)
    return list(indexed.values())
