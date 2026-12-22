from collections import Counter
from decimal import Decimal

import polars as pl

from .contracts import Link, Mapping, Proposal, Snapshot, Standard, TargetField
from .relationship_discovery import discover_advanced, include_proposed
from .relationships import RelationshipResult, advanced, compatible, relationship_id, resolve
from .sources import observed_numbering, record_value, series_for, typed
from .store import canonical


EXECUTOR_VERSION = "nexus-0.1"
DISCOVERY_EXECUTOR = "nexus-0.2"
RELATIONSHIP_EXECUTOR = "nexus-0.5"
EVIDENCE_EXECUTOR = "nexus-0.6"
SUPPORTED_EXECUTORS = {EXECUTOR_VERSION, DISCOVERY_EXECUTOR, RELATIONSHIP_EXECUTOR, EVIDENCE_EXECUTOR}
QUALITY_POLICY = {
    "exact_duplicate": "Keep the first occurrence. Record the other copies in the quality report.",
    "conflicting_primary_key": "Quarantine the conflicting records.",
    "unmatched_relationship": "Quarantine the base record with no valid related record.",
    "invalid_field": "Quarantine missing or wrong types, unregistered codes, unsupported currency, out-of-domain "
                     "values, and values below declared minimums.",
    "required_filters": "Apply the declared standard filters to valid rows.",
}


class PlanError(Exception):
    pass


class InvalidValue(Exception):
    pass


def single_candidate(left: Snapshot, a: str, left_values: Counter, right: Snapshot, b: str, right_values: Counter,
                     dense_numbering: bool, *, include_empty: bool = True) -> dict | None:
    lf, rf = left.fields[a], right.fields[b]
    declared = bool(lf.namespace and rf.namespace)
    types_match = lf.type == rf.type and lf.type in {"text", "integer"}
    matches = sum(left_values[value] for value in left_values.keys() & right_values.keys()) if types_match else 0
    if not include_empty and not declared and not matches:
        return None
    count = right_values.total()
    different_meanings = bool(lf.semantic and rf.semantic and lf.semantic != rf.semantic)
    return {
        "id": f"{left.source}.{a}->{right.source}.{b}",
        "left": {"source": left.source, "field": a}, "right": {"source": right.source, "field": b},
        "left_namespace": lf.namespace, "right_namespace": rf.namespace,
        "namespace_matches": lf.namespace == rf.namespace if declared else None,
        "types_match": types_match, "matches": matches, "left_records": len(left.records),
        "right_key_count": count, "right_distinct": len(right_values), "right_duplicate_keys": count - len(right_values),
        **({"unverified_identifier_scope": True} if not declared and dense_numbering else {}),
        **({"conflicting_identifier_meanings": True} if not declared and different_meanings else {}),
    }


def join_evidence(snapshots: dict[str, Snapshot], *, discover: bool = False) -> list[dict]:
    fields = {}
    for source_id, snapshot in snapshots.items():
        fields[source_id] = {
            name: Counter(series_for(snapshot, name).drop_nulls().to_list())
            for name, item in snapshot.fields.items()
            if item.type in {"text", "integer"} and (item.namespace or item.semantic is None)
        }
    candidates = []
    numbering = {source: {name: observed_numbering(values) for name, values in columns.items()}
                 for source, columns in fields.items()}
    for left_id, left in snapshots.items():
        for left_name, left_values in fields[left_id].items():
            for right_id, right in snapshots.items():
                if right_id == left_id:
                    continue
                for right_name, right_values in fields[right_id].items():
                    item = single_candidate(left, left_name, left_values, right, right_name, right_values,
                                            numbering[right_id][right_name], include_empty=False)
                    if item:
                        candidates.append(item)
    if discover:
        candidates.extend(discover_advanced(snapshots, candidates))
    return candidates


def include_exact_proposals(snapshots: dict[str, Snapshot], evidence: list[dict], links: list[Link]) -> list[dict]:
    known = {item["id"]: item for item in evidence}
    exact = (link for link in links if not advanced(link))
    for link in exact:
        key = relationship_id(link)
        left, right = snapshots.get(link.left.source), snapshots.get(link.right.source)
        a, b = link.left.field, link.right.field
        if left is None or right is None or a not in left.fields or b not in right.fields:
            continue
        if key not in known:
            left_values = Counter(series_for(left, a).drop_nulls())
            right_values = Counter(series_for(right, b).drop_nulls())
            known[key] = single_candidate(left, a, left_values, right, b, right_values, observed_numbering(right_values))
        selected = known[key]
        if not selected["types_match"] or selected["right_duplicate_keys"] or not selected["matches"]:
            continue
        rivals = [item for item in known.values() if "definition" not in item and item["id"] != key
                  and item["matches"] == selected["matches"] and item["types_match"]
                  and item["namespace_matches"] is not False and not item["right_duplicate_keys"]
                  and item["left"]["source"] == left.source and item["right"]["source"] == right.source]
        aliases = []
        left_key, right_key = series_for(left, a), series_for(right, b)
        for other in rivals[:16]:
            if (left_key.equals(series_for(left, other["left"]["field"]))
                    and right_key.equals(series_for(right, other["right"]["field"]))):
                aliases.append(other["id"])
        if aliases:
            known[key] = {**selected, "equivalent_ids": aliases}
    return list(known.values())


def links_for(proposal: Proposal) -> list[Link]:
    return [proposal.join, *proposal.extra_joins] if proposal.join is not None else []


def chosen_candidate(link: Link, evidence: list[dict]) -> dict | None:
    key = relationship_id(link)
    return next((item for item in evidence if item["id"] == key), None)


def adds_relationship_scope(candidate: dict, base: dict) -> bool:
    child, parent = candidate.get("definition", {}), base.get("definition", {})
    if parent.get("method", "exact") == "exact":
        return base["id"] in candidate.get("scope_for", ())
    if (parent["method"] not in {"effective", "fuzzy"} or child.get("method") != parent["method"]
            or (candidate["left"], candidate["right"]) != (base["left"], base["right"])):
        return False
    before = {(item["left"], item["right"]) for item in parent.get("pairs", [])}
    after = {(item["left"], item["right"]) for item in child.get("pairs", [])}
    old_end, new_end = parent.get("valid_to"), child.get("valid_to")
    return (not old_end or new_end == old_end) and before <= after and (before < after or old_end != new_end)


def different_relationship_outcome(first: dict, second: dict) -> bool:
    return (first["matches"] != second["matches"] or first.get("resolution_digest") != second.get("resolution_digest")
            or (first["left"], first["right"]) != (second["left"], second["right"]))


def exact_fields(evidence: dict) -> frozenset[tuple[str, str]]:
    return frozenset(((evidence["left"]["field"], evidence["right"]["field"]),
                      *((pair["left"], pair["right"]) for pair in evidence.get("definition", {}).get("pairs", ()))))


def comparable_candidate(candidate: dict, item: dict, link: Link, strict: bool) -> bool:
    definition = candidate.get("definition", {})
    if definition.get("method", "exact") != link.method:
        return False
    if strict and link.method == "exact" and not link.supplement and not definition.get("supplement"):
        return True
    return ("definition" in candidate) == advanced(link)


def joins_needing_review(proposal: Proposal, evidence: list[dict], *, include_close: bool = False,
                         strict_relationships: bool = False) -> list[dict]:
    return links_needing_review(links_for(proposal), evidence, include_close=include_close,
                                strict_relationships=strict_relationships)


def links_needing_review(links, evidence: list[dict], *, include_close: bool, strict_relationships: bool) -> list[dict]:
    reviews = []
    for link in links:
        item = chosen_candidate(link, evidence)
        if (not item or item["namespace_matches"] is False or
                (not strict_relationships and item["namespace_matches"] is not None) or not item["types_match"]
                or item["right_duplicate_keys"] or item.get("comparison_limit")):
            continue
        alternatives, stronger = [], []
        reachable_alternatives = []
        for candidate in evidence:
            if (candidate["id"] == item["id"] or candidate["id"] in item.get("equivalent_ids", ())
                    or item["id"] in candidate.get("equivalent_ids", ()) or candidate["left"]["source"] != link.left.source
                    or candidate["right"]["source"] != link.right.source or
                    not comparable_candidate(candidate, item, link, strict_relationships)
                    or candidate["namespace_matches"] is False or not candidate["types_match"]
                    or candidate["right_duplicate_keys"] or candidate.get("comparison_limit")):
                continue
            if strict_relationships and adds_relationship_scope(candidate, item):
                changed = candidate["matches"] != item["matches"] if link.method == "exact" else different_relationship_outcome(candidate, item)
                if changed:
                    stronger.append(candidate["id"])
                continue
            if strict_relationships and adds_relationship_scope(item, candidate):
                continue
            if strict_relationships and candidate.get("reachable_disagreements"):
                reached = candidate["reachable_records"]
                matched = candidate["reachable_matches"]
                if matched >= min(3, reached) and matched * 2 >= reached:
                    reachable_alternatives.append(candidate["id"])
                    continue
            matches = candidate["matches"]
            if (strict_relationships and link.method == "exact" and not link.supplement and matches == item["matches"]
                    and not getattr(link, "key_preparation", ()) and not candidate.get("definition", {}).get("key_preparation")):
                # Extra predicates can only discard matches from a unique exact key. Equal totals prove identical rows.
                other_fields, chosen_fields = exact_fields(candidate), exact_fields(item)
                if other_fields <= chosen_fields or chosen_fields <= other_fields:
                    continue
            if not matches or (advanced(link) and candidate.get("resolution_digest") == item.get("resolution_digest")
                               and (link.method != "effective" or
                                    (candidate["left"], candidate["right"]) == (item["left"], item["right"]))):
                continue
            close = include_close and matches >= 3 and matches * 5 >= item["left_records"] * 4 and matches * 10 >= item["matches"] * 9
            credible = strict_relationships and (candidate["namespace_matches"] is True or
                                                  (matches >= 3 and matches * 2 >= item["left_records"]))
            if matches >= item["matches"] or close or credible:
                alternatives.append(candidate["id"])
        observed_matches = item.get("reachable_matches", item["matches"])
        observed_rows = item.get("reachable_records", item["left_records"])
        low_evidence = item["namespace_matches"] is not True and (
            observed_matches < 3 or observed_matches * 5 < observed_rows * 4
        )
        reason = None
        if stronger:
            # Same-name fields are evidence of a competing definition. Their business role can differ.
            reason = "competing_key" if link.method == "exact" else "missing_relationship_constraint"
            alternatives = stronger
        elif item.get("conflicting_groups") or item.get("invalid_right_rows"):
            reason = "conflicting_validity"
        elif item.get("exceptions_by_reason", {}).get("ambiguous_relationship"):
            reason = "ambiguous_entities"
        elif reachable_alternatives:
            reason = "competing_reachable_keys"
            alternatives = [*reachable_alternatives, *alternatives]
        elif alternatives or low_evidence:
            reason = "competing_key" if alternatives else "insufficient_overlap"
        elif strict_relationships and item.get("reachable_search_limited"):
            reason = "incomplete_reachable_search"
        elif strict_relationships and item.get("search_limited"):
            reason = "incomplete_candidate_search"
        elif strict_relationships and item.get("conflicting_identifier_meanings"):
            reason = "conflicting_identifier_meanings"
        elif strict_relationships and item.get("unverified_identifier_scope"):
            reason = "unverified_identifier_scope"
        if reason:
            review = {"id": item["id"], "alternatives": alternatives, "reason": reason}
            if advanced(link):
                review["label"] = item["label"]
            reviews.append(review)
    return reviews


def operator_compatible(snapshot: Snapshot, mapping: Mapping, target: TargetField) -> bool:
    source = snapshot.fields[mapping.field]
    if (source.semantic is not None and source.semantic != target.semantic) or mapping.operator != target.operator:
        return False
    if mapping.operator == "copy":
        return source.type == target.type
    if mapping.operator == "code_map":
        return (
            source.type == target.type == "text" and bool(source.codes)
            and (not target.values or set(source.codes.values()).issubset(target.values))
        )
    if source.currency_field and mapping.currency_field and source.currency_field != mapping.currency_field:
        return False
    currency = snapshot.fields.get(source.currency_field or mapping.currency_field)
    return source.type == "integer" and target.type == "decimal" and bool(target.currency) and (
        currency is not None and currency.type == "text"
    )


def plan_issues(
    proposal: Proposal, standard: Standard | None, snapshots: dict[str, Snapshot], evidence: list[dict],
    confirmed_joins: tuple[str, ...] | list[str] = (), *, include_close: bool = False,
    strict_relationships: bool = False,
) -> list[str]:
    issues = list(proposal.questions)
    if standard is None or proposal.standard_ref != standard.ref:
        return [*issues, "需要选择一个已登记的数据标准。"]
    targets = {field.id: field for field in standard.fields}
    if proposal.row_grain != standard.row_grain:
        issues.append("计划的行粒度与标准不同。")
    if len(proposal.filters) != len(standard.required_filters) or {
        (item.field, item.equals) for item in proposal.filters
    } != {(item.field, item.equals) for item in standard.required_filters}:
        issues.append("计划的筛选条件与标准不同。")
    if proposal.mappings.keys() != targets.keys():
        issues.append("请为标准中的每个目标字段提供映射。")
    for target_id, mapping in proposal.mappings.items():
        if target_id not in targets:
            continue
        snapshot = snapshots.get(mapping.source)
        if snapshot is None or mapping.field not in snapshot.fields or not operator_compatible(
            snapshot, mapping, targets[target_id]
        ):
            issues.append(f"{target_id} 的源字段、业务含义或转换算子需要复核。")

    primary = proposal.mappings.get(standard.primary_key)
    links = links_for(proposal)
    if not links or primary is None or primary.source != links[0].left.source:
        return [*issues, "需从主键来源开始建立关联。"]
    reached = {primary.source}
    for link in links:
        if link.left.source not in reached or link.right.source in reached or link.right.source not in snapshots:
            issues.append("每条关联须从已接入的表指向一个尚未关联的来源。")
        reached.add(link.right.source)
        chosen = chosen_candidate(link, evidence)
        if not chosen or not chosen["types_match"] or chosen["namespace_matches"] is False:
            issues.append("关联键需要同类型和同业务命名空间的证据。")
        elif chosen.get("comparison_limit"):
            issues.append("模糊关联的比较量超出上限，请选择可核实的精确分组字段。")
        elif chosen["right_duplicate_keys"] or not chosen["matches"]:
            issues.append("目标键有重复值或当前批次没有匹配，需先复核。")
        elif link.supplement and chosen.get("probabilistic", {}).get("state") != "measured":
            issues.append("概率补匹配未获得可复核的运行证据。")
    if reached != snapshots.keys() or len(links) != len(snapshots) - 1:
        issues.append("关联树须覆盖本次登记的全部来源。")
    for review in joins_needing_review(proposal, evidence, include_close=include_close,
                                      strict_relationships=strict_relationships):
        if review["reason"] == "missing_relationship_constraint" or review["id"] not in confirmed_joins:
            if "label" in review:
                issues.append(f"关联 {review['label']} 需要业务确认（{review['reason']}）。")
            else:
                issues.append(f"关联 {review['id']} 需要业务键确认（{review['reason']}）。")
    return issues


def join_rows(left: Snapshot, right: Snapshot, link: Link) -> list[int | None]:
    if advanced(link):
        return resolve(left, right, link).targets
    left_frame = pl.DataFrame({"key": series_for(left, link.left.field)})
    right_frame = pl.DataFrame({"key": series_for(right, link.right.field)}).with_row_index("target")
    return left_frame.join(
        right_frame, on="key", how="left", validate="m:1", maintain_order="left",
    )["target"].to_list()


def convert(record: dict, mapping: Mapping, snapshot: Snapshot, target: TargetField):
    field = snapshot.fields[mapping.field]
    value = record_value(record, field)
    if value is None and target.nullable:
        return None
    if not typed(value, field.type):
        raise InvalidValue("missing_or_wrong_type")
    if target.operator == "code_map":
        value = field.codes.get(value)
        if value is None:
            raise InvalidValue("unmapped_code")
    if target.operator == "minor_to_decimal":
        currency = record_value(record, snapshot.fields[field.currency_field or mapping.currency_field])
        if currency != target.currency:
            raise InvalidValue("currency_mismatch")
        value = Decimal(value).scaleb(-2)
    domain = tuple(Decimal(str(item)) for item in target.values) if isinstance(value, Decimal) else target.values
    minimum, maximum = target.minimum, target.maximum
    if isinstance(value, Decimal):
        minimum = Decimal(str(minimum)) if minimum is not None else None
        maximum = Decimal(str(maximum)) if maximum is not None else None
    if domain and value not in domain:
        raise InvalidValue("out_of_domain")
    if minimum is not None and value < minimum:
        raise InvalidValue("below_minimum")
    if maximum is not None and value > maximum:
        raise InvalidValue("above_maximum")
    return format(value, ".2f") if isinstance(value, Decimal) else value


def execute(
    proposal: Proposal, standard: Standard, snapshots: dict[str, Snapshot], refs: dict[str, str],
    confirmed_joins: tuple[str, ...] | list[str] = (), *, computed: dict[str, RelationshipResult] | None = None,
    evidence: list[dict] | None = None, strict_relationships: bool = False, legacy_engine: bool = False,
) -> dict:
    links = links_for(proposal)
    computed = dict(computed or {})
    for link in links:
        source, lookup = snapshots.get(link.left.source), snapshots.get(link.right.source)
        key = relationship_id(link)
        if advanced(link) and source is not None and lookup is not None and key not in computed:
            if compatible(source, lookup, link):
                computed[key] = resolve(source, lookup, link, legacy_engine=legacy_engine)
    if evidence is None:
        evidence = join_evidence(snapshots)
    evidence = include_proposed(snapshots, evidence, links, computed)
    issues = plan_issues(proposal, standard, snapshots, evidence, confirmed_joins,
                         include_close=strict_relationships, strict_relationships=strict_relationships)
    if issues:
        raise PlanError("；".join(issues))
    left = snapshots[links[0].left.source]
    relationship_keys = [relationship_id(link) for link in links]
    resolutions = [computed.get(key) for key in relationship_keys]
    matches = [result.targets if result is not None else join_rows(
        snapshots[link.left.source], snapshots[link.right.source], link)
        for link, result in zip(links, resolutions)]
    primary = proposal.mappings[standard.primary_key]
    primary_source = left.fields[primary.field]

    seen = set()
    duplicates = set()
    business_keys = Counter()
    for index, record in enumerate(left.records):
        signature = canonical(record["data"])
        if signature in seen:
            duplicates.add(index)
            continue
        seen.add(signature)
        key = record_value(record, primary_source)
        if typed(key, primary_source.type):
            business_keys[key] += 1

    rows, lineage, exceptions = [], [], []
    filtered = 0
    for index, record in enumerate(left.records):
        ref = record["ref"]
        if index in duplicates:
            exceptions.append({"ref": ref, "disposition": "duplicate_removed", "reasons": ["exact_duplicate"]})
            continue
        key = record_value(record, primary_source)
        if typed(key, primary_source.type) and business_keys[key] > 1:
            exceptions.append({"ref": ref, "disposition": "quarantined", "reasons": ["conflicting_primary_key"]})
            continue
        indices = {left.source: index}
        scores = []
        for link, lookup, result, relation in zip(links, matches, resolutions, relationship_keys, strict=True):
            source_index = indices[link.left.source]
            right_index = lookup[source_index]
            if right_index is None:
                reason = result.exceptions.get(source_index, "unmatched_relationship") if result else "unmatched_relationship"
                exception = {"ref": ref, "disposition": "quarantined", "reasons": [reason]}
                if result is not None:
                    exception["relationship"] = relation
                exceptions.append(exception)
                break
            indices[link.right.source] = right_index
            if result is not None and source_index in result.scores:
                scores.append({"id": relation, **result.scores[source_index]})
        if len(indices) != len(snapshots):
            continue
        records = {source: snapshots[source].records[position] for source, position in indices.items()}

        row, reasons = {}, []
        for target in standard.fields:
            mapping = proposal.mappings[target.id]
            try:
                row[target.id] = convert(records[mapping.source], mapping, snapshots[mapping.source], target)
            except InvalidValue as error:
                reasons.append(f"{target.id}:{error}")
        if reasons:
            exceptions.append({"ref": ref, "disposition": "quarantined", "reasons": reasons})
            continue
        if any(row[condition.field] != condition.equals for condition in proposal.filters):
            filtered += 1
            continue

        rows.append(row)
        lineage.append({
            "output_key": row[standard.primary_key],
            "inputs": [
                {"source": source, "snapshot": refs[source], "record": item["ref"]}
                for source, item in records.items()
            ],
        })
        if scores:
            lineage[-1]["relationship_scores"] = scores

    columns = []
    for target in standard.fields:
        mapping = proposal.mappings[target.id]
        source = snapshots[mapping.source]
        columns.append({"target": target.id, "source": mapping.source, "field": mapping.field,
                        "path": list(source.fields[mapping.field].path), "operator": mapping.operator})
    quarantined = sum(item["disposition"] == "quarantined" for item in exceptions)
    balanced = len(left.records) == len(rows) + quarantined + len(duplicates) + filtered
    distinct_output_keys = len({row[standard.primary_key] for row in rows})
    recheck = {
        "row_accounting": balanced,
        "primary_key_unique": distinct_output_keys == len(rows),
        "source_lineage_complete": len(lineage) == len(rows),
        "has_rows": bool(rows),
    }
    executor = DISCOVERY_EXECUTOR if len(snapshots) > 2 or any(
        field.semantic is None for snapshot in snapshots.values() for field in snapshot.fields.values()
    ) else EXECUTOR_VERSION
    relationships = [
        {"id": key, "label": item["label"], "definition": item["definition"], **result.summary()}
        for key, result in zip(relationship_keys, resolutions) if result is not None
        for item in evidence if item["id"] == key
    ]
    if relationships:
        executor = RELATIONSHIP_EXECUTOR
    if any(link.supplement for link in links) or any(
        field.nullable or field.maximum is not None or type(field.minimum) is float
        or any(not isinstance(value, str) for value in field.values) for field in standard.fields
    ):
        executor = EVIDENCE_EXECUTOR
    return {
        "data": rows,
        "dictionary": {"standard_ref": standard.ref, "row_grain": standard.row_grain,
                       "primary_key": standard.primary_key,
                       "fields": [item.model_dump(mode="json") for item in standard.fields]},
        "quality": {
            "standard_ref": standard.ref, "source_records": len(left.records),
            "lookup_records": sum(len(snapshots[link.right.source].records) for link in links),
            "accepted": len(rows), "filtered": filtered,
            "quarantined": quarantined, "duplicates_removed": len(duplicates),
            "exceptions": exceptions, "recheck": recheck, "passed": all(recheck.values()),
            **({"relationships": relationships} if relationships else {}),
        },
        "lineage": {"executor": executor, "columns": columns, "rows": lineage},
    }
