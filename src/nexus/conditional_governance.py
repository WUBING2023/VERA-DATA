"""Compare bounded read-only governance candidates on frozen inputs."""

from collections import Counter

from .autonomy_contracts import Association, AutonomyPlan
from .autonomy_delivery import materialize
from .autonomy_planning import declared_targets, document, shareable
from .autonomy_relationship import relation_key
from .optimization_definitions import compile_groups, field_key, group_key, plan_nodes
from .optimization_investigation import association_candidates, compact_context, facts, OPERATION_FACTS, RELATION_FACTS
from .relationships import relationship_id
from .store import canonical, digest


MAX_BRANCHES = 4
MAX_PREVIEW_ROWS = 2_000


def association_refs(association):
    sides = (association.left.source, association.right.source)
    refs = {field_key(association.left), field_key(association.right)}
    refs.update(f"{sides[0]}.{item.left}" for item in (*association.pairs, *association.supplement))
    refs.update(f"{sides[1]}.{item.right}" for item in (*association.pairs, *association.supplement))
    if association.valid_to:
        refs.add(f"{sides[1]}.{association.valid_to}")
    return refs


def dependencies(plan):
    return {f"{source}.{field}" for _, _, _, refs, _ in plan_nodes(plan)
            for source, fields in refs.items() for field in fields}


def group_summary(group):
    return {"id": group.id, "label": group.label, "basis": group.basis, "fields": list(map(document, group.fields)),
            "output": group.output.name, "operation": group.operation, "evidence": list(group.evidence)}


def conditional_context(session, definition, pending, protected):
    context = compact_context(session, definition, pending)
    groups = [group for group in definition.groups if group.output and
              not protected.intersection(field_key(ref) for ref in group.fields)]
    context["governance"].update(conditional_planning=True, group_candidates=[
        {**group_summary(group), "selected": group.selected} for group in groups[:6]])
    context["targets"] = [document(item) for item in session.request.targets]
    if not protected:
        return context
    for profile in context["source_profiles"]:
        profile["fields"] = {key: value for key, value in profile["fields"].items()
                             if f'{profile["source"]}.{key}' not in protected}
    context["governance"]["unverified_variables"] = [
        item for item in context["governance"]["unverified_variables"]
        if f'{item["field"]["source"]}.{item["field"]["field"]}' not in protected]
    context["constraints"] = {source: schema for source, schema in context["constraints"].items()
                              if not any(key.startswith(source + ".") for key in protected)
                              and not any(f'{link.get("target_source")}.{field}' in protected
                                          for link in schema.get("foreign_keys", ()) for field in link["target_fields"])}
    context["candidate_relationships"] = [
        item for item in context["candidate_relationships"]
        if not protected.intersection(association_refs(Association.model_validate(item["definition"])))]
    context["candidate_quality"] = [item for item in context["candidate_quality"]
                                    if not any(key.startswith(str(item.get("source")) + ".") for key in protected)]
    return context


def group_variants(session, definition, proposal):
    targets, *_ = declared_targets(session.request, proposal, session.standards)
    target_names = {item.name for item in targets}
    selected = [group for group in definition.groups if group.selected]
    options = [group for group in definition.groups if not group.selected and group.output]
    if not selected:
        counts = Counter(group.output.name for group in options if group.output.name in target_names)
        selected = [group for group in options if counts[group.output.name] > 1][:1]
    alternatives = []
    for group in options:
        for active in selected:
            if group.id != active.id and group.output.name == active.output.name:
                alternatives.append([group if item.id == active.id else item for item in selected])
    return selected, alternatives[:MAX_BRANCHES - 2]


def replace_relationship(session, proposal, protected):
    verifier = session.relationships
    possible = association_candidates(session, proposal)
    best, rank = None, (0, 0)
    for selected in proposal.associations:
        if not selected.use_for_delivery or protected & association_refs(selected):
            continue
        try:
            baseline = selected.execution_link()
        except ValueError:
            continue
        if not verifier.compatible(baseline):
            continue
        for alternative in possible:
            if protected & association_refs(alternative):
                continue
            try:
                alternate = alternative.execution_link()
            except ValueError:
                continue
            if (alternate.left.source, alternate.right.source) != (baseline.left.source, baseline.right.source):
                continue
            if relationship_id(alternate) == relationship_id(baseline) or not verifier.compatible(alternate):
                continue
            changed = single = 0
            for a, b in zip(verifier.outcome(baseline).targets, verifier.outcome(alternate).targets, strict=True):
                changed += a is not None and b is not None and a != b
                single += (a is None) != (b is None)
            if (changed, single) > rank:
                rank, best = (changed, single), (selected, alternative)
    if best is None:
        return None
    selected, alternate = best
    active = alternate.model_copy(update={"use_for_delivery": True})
    other = tuple(item for item in proposal.associations if item.use_for_delivery and item is not selected)
    return proposal.model_copy(update={"associations": (*other, active)})


def preview(session, plan, assessment, inputs):
    # The production transforms run in memory only. Keep values and row lineage out of the workflow record.
    output = materialize(session, plan, assessment, inputs)
    root = assessment["root"]
    rows = {
        next(item["record"] for item in lineage["inputs"] if item["source"] == root):
        (row, {item["source"]: item["record"] for item in lineage["inputs"] if item["source"] != root})
        for row, lineage in zip(output["data"], output["lineage"]["rows"], strict=True)
    }
    counts = {key: output["quality"][key] for key in ("source_records", "accepted", "filtered", "quarantined")}
    return rows, counts


def difference(before, after):
    if before is None or after is None:
        return None
    common = before.keys() & after.keys()
    by_field = Counter()
    entity_rows, changed_rows = 0, 0
    for ref in common:
        (old, old_links), (new, new_links) = before[ref], after[ref]
        changed = [key for key in old.keys() & new.keys() if canonical(old[key]) != canonical(new[key])]
        by_field.update(changed)
        entity_rows += old_links != new_links
        changed_rows += bool(changed or old_links != new_links or old.keys() != new.keys())
    removed, added = len(before.keys() - after.keys()), len(after.keys() - before.keys())
    return {"rows_in_both": len(common), "only_reference_rows": removed, "only_candidate_rows": added,
            "affected_rows": changed_rows + removed + added, "different_entity_rows": entity_rows,
            "changed_cells_by_target": dict(by_field)}


def safe_probes(session, proposal, protected):
    permitted = []
    for probe in proposal.probes:
        part = AutonomyPlan(mappings=(probe.mapping,) if probe.mapping else (),
                            associations=(probe.association,) if probe.association else (),
                            quality=(probe.quality,) if probe.quality else ())
        if not protected.intersection(dependencies(part)):
            permitted.append(probe)
    return session.probe(proposal.model_copy(update={"probes": tuple(permitted[:4])}))


def compare_candidates(session, definition, proposal, pending, inputs, protected, accepted):
    base_groups, group_alternatives = group_variants(session, definition, proposal)
    working = proposal.model_copy(update={"probes": (), "understanding": (),
                                          "associations": tuple(item for item in proposal.associations if item.use_for_delivery)})
    group_alternatives = [(working, group, "grouping") for group in group_alternatives]
    limited = sum(len(source.records) for source in session.snapshots.values()) > MAX_PREVIEW_ROWS
    alternate = None if limited else replace_relationship(session, proposal, protected)
    variants = [(working, base_groups, "proposed"), *group_alternatives]
    if alternate is not None:
        variants.append((alternate.model_copy(update={"probes": (), "understanding": ()}), base_groups, "relationship"))

    candidates, root_rows, root_name = [], None, None
    for draft, groups, kind in variants:
        chosen = {item.id for item in groups}
        scope = definition.model_copy(update={"groups": tuple(
            item.model_copy(update={"selected": item.id in chosen}) for item in definition.groups)})
        compiled, issues = compile_groups(session, draft, scope)
        used = dependencies(compiled) | {field_key(ref) for group in groups for ref in group.fields}
        required = {"variable:" + ref for ref in used} | {group_key(group) for group in groups}
        waiting = [{"id": key, "reason": "business_certification_required"} for key in sorted(required - accepted.keys())]
        identifier = "conditional_" + digest([inputs, document(draft), sorted(chosen)])[:24]
        item = {"id": identifier, "variant": kind, "business": {"status": "pending", "required": waiting},
                "technical": {"status": "policy_blocked" if protected & used else "row_limit" if limited else "pending"}}
        candidates.append(item)
        if item["technical"]["status"] != "pending":
            continue
        item["groups"] = list(map(group_summary, groups))
        assessed = session.assess(compiled)
        blockers = [*issues, *assessed["blockers"]]
        hard = [entry for entry in blockers if entry["hard"]]
        item["business"]["plan_issues"] = [entry for entry in blockers if not entry["hard"]]
        item["technical"] = {"status": "blocked" if hard else "checked", "blockers": hard,
                             "associations": {key: facts(value, RELATION_FACTS) for key, value in assessed["associations"].items()},
                             "mappings": {key: facts(value, OPERATION_FACTS) for key, value in assessed["mappings"].items()},
                             "quality": shareable(assessed)["quality"]}
        item["plan"] = document(compiled)
        if hard or not assessed["targets"]:
            continue
        rows, counts = preview(session, compiled, assessed, inputs)
        item["preview"] = {**counts, "group_cardinality": {group.output.name: len({canonical(row[group.output.name])
                          for row, _ in rows.values()}) for group in groups}}
        if kind == "proposed":
            root_rows, root_name = rows, assessed["root"]
        elif assessed["root"] == root_name:
            item["difference"] = difference(root_rows, rows)
    questions = []
    for name in sorted({group.output.name for group in base_groups}):
        choices = [item["id"] for item in candidates if item["variant"] in {"proposed", "grouping"}
                   and item["technical"]["status"] == "checked" and any(group["output"] == name for group in item["groups"])]
        if len(choices) > 1:
            questions.append({"output": name, "choices": choices})
    relevant = {issue["id"] for item in candidates for issue in item["business"]["required"]}
    return {"status": "measured", "requires_definition_review": True, "mode": "read_only",
            "input_digest": digest(inputs), "candidates": candidates, "group_questions": questions,
            "probes": [] if limited else safe_probes(session, proposal, protected),
            "expert_issues": [item for item in pending if item["id"] in relevant and not item["hard"]]}


def reference_plan(investigation):
    checked = (item["plan"] for item in (investigation or {}).get("candidates", ())
               if item["variant"] == "proposed" and "plan" in item)
    return next(checked, None)
