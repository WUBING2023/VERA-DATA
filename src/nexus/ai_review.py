from pydantic import ValidationError

from .contracts import AIReviewProposal, Link, Proposal, Snapshot
from .governance import QUALITY_POLICY, adds_relationship_scope, chosen_candidate, joins_needing_review, links_for
from .relationships import compatible, exact_composite, field_pairs, relationship_id, resolve
from .sources import series_for
from .store import digest


def exact_candidate(item: dict) -> Link:
    definition = item.get("definition") or {"left": item["left"], "right": item["right"], "cardinality": "many_to_one"}
    return Link.model_validate({**definition, "reason": "经冻结数据上的精确关联对照核验。"})


def agreement(left_pairs: dict[int, int], right_pairs: dict[int, int]) -> dict:
    both = left_pairs.keys() & right_pairs.keys()
    left_reverse = {right: left for left, right in left_pairs.items()}
    right_reverse = {right: left for left, right in right_pairs.items()}
    return {"common_left_rows": len(both), "same_pairs": sum(left_pairs[key] == right_pairs[key] for key in both),
            "left_conflicts": sum(left_pairs[key] != right_pairs[key] for key in both),
            "right_conflicts": sum(left_reverse[key] != right_reverse[key] for key in left_reverse.keys() & right_reverse)}


def overlap_probes(plan: Proposal, left: Snapshot, right: Snapshot) -> list[dict]:
    left_fields = {item.field for item in plan.mappings.values() if item.source == left.source}
    right_fields = {item.field for item in plan.mappings.values() if item.source == right.source}
    probes = []
    for name in sorted(left_fields & right_fields):
        if name not in left.fields or name not in right.fields or left.fields[name].type != right.fields[name].type:
            continue
        values_l = set(series_for(left, name).drop_nulls())
        values_r = set(series_for(right, name).drop_nulls())
        probes.append({"id": "overlap_" + digest([left.source, right.source, name])[:16], "left_field": name,
                       "right_field": name, "left_distinct": len(values_l), "right_distinct": len(values_r),
                       "common_values": len(values_l & values_r)})
    return probes


def relationship_tests(plan: Proposal, evidence: list[dict], snapshots: dict[str, Snapshot], *, strict_relationships=False):
    current = plan.join
    if current is None or current.method == "effective" or current.supplement:
        return {}, None
    left, right = snapshots.get(current.left.source), snapshots.get(current.right.source)
    if left is None or right is None:
        return {}, None
    current_id = relationship_id(current)
    candidates = [item for item in evidence if item["left"]["source"] == left.source
                  and item["right"]["source"] == right.source and item["types_match"]
                  and item["namespace_matches"] is not False and not item["right_duplicate_keys"] and item["matches"] >= 30
                  and item.get("definition", {}).get("method", "exact") == "exact"
                  and not item.get("definition", {}).get("supplement")]
    ordered = sorted(candidates, key=lambda item: (-item["matches"], item["id"]))[:5]
    tests = {"current": current_id, "overlap_probes": overlap_probes(plan, left, right), "comparisons": []}
    measured = []
    for item in ordered:
        link = exact_candidate(item)
        if not compatible(left, right, link):
            continue
        rows = exact_composite(left, right, link).targets
        pairs = {source: target for source, target in enumerate(rows) if target is not None}
        if len(set(pairs.values())) == len(pairs):
            measured.append((item["id"], link, pairs))
    if len(measured) < 2:
        return tests, None

    best_id, best, best_pairs = measured[0]
    best_l, best_r = (set(names) for names in zip(*field_pairs(best), strict=True))
    witnesses = []
    for candidate_id, other, pairs in measured[1:]:
        other_l, other_r = (set(names) for names in zip(*field_pairs(other), strict=True))
        observed = {"preferred": best_id, "compared": candidate_id, "preferred_matches": len(best_pairs),
                    "compared_matches": len(pairs), **agreement(best_pairs, pairs)}
        tests["comparisons"].append(observed)
        same = observed["same_pairs"]
        if current.method == "fuzzy" or candidate_id == current_id or best_id == current_id:
            if (not (best_l & other_l or best_r & other_r) and same >= max(30, len(pairs) * 0.8)
                    and not (observed["left_conflicts"] or observed["right_conflicts"])
                    and len(best_pairs) - len(pairs) >= max(3, len(left.records) * 0.05)):
                witnesses.append(observed)
    competing = any(item["compared_matches"] >= len(best_pairs) * (0.5 if strict_relationships else 0.9)
                    and (item["left_conflicts"] or item["right_conflicts"]) for item in tests["comparisons"])
    if witnesses and not competing and len(best_pairs) >= len(left.records) * 0.8:
        tests["verified_anchor"] = {"id": best_id, "witness": witnesses[0]}
        return tests, best
    return tests, None


def try_supplement(plan: Proposal, review: AIReviewProposal, snapshots: dict[str, Snapshot], pending: set[str]):
    base = plan.join
    if not review.supplement:
        return base, None, None
    if base is None or base.supplement or base.method != "exact" or relationship_id(base) in pending:
        return base, None, {"state": "exact_anchor_requires_confirmation"}
    try:
        proposed = Link.model_validate({**base.model_dump(mode="json"), "supplement": review.supplement})
    except ValidationError:
        return base, None, {"state": "invalid_comparison_fields"}
    left, right = snapshots.get(base.left.source), snapshots.get(base.right.source)
    if left is None or right is None or not compatible(left, right, proposed):
        return base, None, {"state": "incompatible_comparison_fields"}
    result = resolve(left, right, proposed)
    measured = result.probabilistic
    if not measured or not measured["added_matches"]:
        return base, None, measured
    return proposed, result, measured


def scope_evidence(question, reply):
    if question["kind"] != "association" or not question.get("disallowed_options") or reply is None or reply.basis != "relationship":
        return None
    omitted, *options = question["options"]
    candidate = next((option for option in options if option["id"] == reply.evidence_ref), None)
    if not candidate or not adds_relationship_scope(candidate, omitted):
        return None
    if (not candidate["types_match"] or candidate["namespace_matches"] is False
            or candidate["right_duplicate_keys"] or candidate.get("comparison_limit")
            or candidate.get("conflicting_groups") or candidate.get("invalid_right_rows")
            or candidate.get("exceptions_by_reason", {}).get("ambiguous_relationship")
            or candidate["matches"] < 3 or candidate["matches"] * 2 < omitted["matches"]):
        return None
    # Independent choices of date or grouping stay open. A measured refinement may contain all of them.
    if any(other["id"] != candidate["id"] and not adds_relationship_scope(candidate, other) for other in options):
        return None
    return candidate


def supports_topic(question, basis: str) -> bool:
    text = question["text"].casefold()
    if any(term in text for term in ("currency", "exchange rate", "unit of", "time zone", "timezone", "币种", "货币",
                                     "计价", "单位", "时区", "汇率", "权限", "授权")):
        return False
    if basis == "quality_policy":
        return any(term in text for term in ("处置", "处理", "隔离", "剔除", "过滤", "handle", "quarantine", "disposition"))
    return any(term in text for term in ("关联", "匹配", "覆盖", "命名空间", "唯一", "标识", "重合", "键",
                                         "join", "match", "overlap", "coverage", "identifier", "namespace", "key"))


def assess(plan: Proposal, review: AIReviewProposal, questions: list[dict], evidence: list[dict],
           snapshots: dict[str, Snapshot], tests: dict, verified: Link | None, *,
           include_close: bool, allow_supplement: bool = True, strict_relationships: bool = False):
    by_id = {answer.question_id: answer for answer in review.answers}
    scoped = {}
    if strict_relationships:
        for question in questions:
            selected = scope_evidence(question, by_id.get(question["id"]))
            if selected is not None:
                scoped[question["options"][0]["id"]] = selected
    if scoped:
        links = [exact_candidate(scoped[relationship_id(link)]) if relationship_id(link) in scoped else link
                 for link in links_for(plan)]
        plan = plan.model_copy(update={"join": links[0], "extra_joins": links[1:]})
    verified_id = tests.get("verified_anchor", {}).get("id")
    changed_anchor = None
    if verified is not None and review.anchor_candidate == verified_id and relationship_id(plan.join) != verified_id:
        plan = plan.model_copy(update={"join": verified})
        changed_anchor = tests["verified_anchor"]
    pending = {item["id"] for item in joins_needing_review(plan, evidence, include_close=include_close,
                                                          strict_relationships=strict_relationships)}
    base = chosen_candidate(plan.join, evidence) if plan.join is not None else None
    revised_link, result, measurement = (try_supplement(plan, review, snapshots, pending)
                                         if allow_supplement else (plan.join, None, None))
    zero_overlap = {item["id"]: item for item in tests.get("overlap_probes", [])
                    if item["common_values"] == 0 and item["left_distinct"] and item["right_distinct"]}
    completed, answers = set(), []
    for question in questions:
        reply = by_id.get(question["id"])
        support = None
        if question["kind"] == "association":
            key = question["options"][0]["id"]
            if key in scoped:
                candidate = scoped[key]
                support = {"relationship": candidate["id"], "matched": candidate["matches"],
                           "source_rows": candidate["left_records"], "definition": candidate["definition"]}
            elif changed_anchor and key == tests["current"]:
                support = changed_anchor
        elif reply is not None and question["kind"] == "model" and (
                not strict_relationships or supports_topic(question, reply.basis)):
            if (reply.basis == "relationship" and base is not None and reply.evidence_ref == base["id"]
                    and base["id"] not in pending and base["types_match"] and base["namespace_matches"] is not False
                    and not base["right_duplicate_keys"] and base["matches"] >= 3):
                support = {"relationship": base["id"], "matched": base["matches"], "source_rows": base["left_records"]}
                if verified_id == base["id"]:
                    support["agreement"] = tests["verified_anchor"]["witness"]
            elif reply.basis == "relationship" and reply.evidence_ref in zero_overlap:
                support = zero_overlap[reply.evidence_ref]
            elif (reply.basis == "relationship" and verified_id == (base or {}).get("id")
                  and verified_id is not None and reply.evidence_ref == tests["verified_anchor"]["witness"]["compared"]):
                support = {"independent_check": tests["verified_anchor"]["witness"]}
            elif reply.basis == "quality_policy" and reply.evidence_ref in QUALITY_POLICY:
                support = {"policy": reply.evidence_ref, "rule": QUALITY_POLICY[reply.evidence_ref]}
            elif reply.basis == "probabilistic" and result is not None:
                support = measurement
        if support is not None:
            completed.add(question["text"])
        answers.append({"question_id": question["id"], "question": question["text"],
                        "answer": reply.answer if reply else None, "basis": reply.basis if reply else "unresolved",
                        "status": "evidence_backed" if support is not None else "open", "evidence": support})

    remaining = [question for question in plan.questions if question not in completed]
    updated = plan.model_copy(update={"join": revised_link, "questions": remaining})
    computed = {relationship_id(revised_link): result} if result is not None else {}
    return updated, answers, measurement, computed, changed_anchor
