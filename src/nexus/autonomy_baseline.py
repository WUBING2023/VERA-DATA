"""Deterministic comparison planners for autonomy experiments and offline diagnostics."""

import re
import time
from collections import defaultdict

from pydantic import ValidationError

from .autonomy_contracts import Association, AutonomyPlan, MappingHypothesis, Probe, QualityHypothesis, Understanding
from .autonomy_planning import mapping_key, recognized_kind, words
from .autonomy_transform import UNITS, unit_id


def normalized(value: str) -> str:
    return re.sub(r"[\W_]+", "", value.casefold())


def physical_kind(column: dict) -> str:
    observed = column.get("type", "text")
    return observed if observed in {"text", "integer", "number", "boolean"} else "text"


def declared_target(context: dict, mode: str) -> tuple[list, str | None, str | None]:
    targets = context.get("targets") or []
    if targets:
        return targets, context.get("primary_key") or targets[0]["name"], None
    standards = context.get("standards") or []
    requested = context.get("requested_standard")
    compatible = [standard for standard in standards if standard["ref"] == requested]
    if not requested and standards:
        requirement = words(context.get("requirement", ""))
        ranked = sorted(
            ((len(requirement & words(item["title"] + " " + item["description"])), item["ref"], item)
             for item in standards),
            key=lambda entry: (-entry[0], entry[1]),
        )
        if len(ranked) == 1 or (mode == "evidence" and ranked[0][0] > ranked[1][0] and ranked[0][0] >= 2):
            compatible = [ranked[0][2]]
    if not compatible:
        return [], None, requested
    standard = compatible[0]
    return [{
        "name": field["id"], "kind": field["type"], "semantic": field["semantic"],
        "description": field["description"], "unit": field.get("currency"), "enum": field.get("values", ()),
    } for field in standard["fields"]], standard["primary_key"], standard["ref"]


def name_score(name: str, target: str) -> int:
    if normalized(name) == normalized(target):
        return 8
    left, right = words(name), words(target)
    overlap = left & right
    if len(overlap) >= 2 and (left <= right or right <= left):
        return 4
    return 0


def semantic_score(name: str, column: dict, target: str, definition: str, mode: str) -> int:
    score = name_score(name, target)
    if mode == "names":
        return score
    label = column.get("semantic")
    if label:
        return 24 if normalized(label) == normalized(target) else 0
    comment = words(column.get("description") or column.get("comment") or "")
    concept = words(target)
    business = words(definition)
    if concept and concept <= comment:
        score += 13
    elif concept & comment and len(business & comment) >= 2:
        score += 9
    if len(business & comment) >= 2:
        score += min(4, len(business & comment))
    return score


def proposed_mapping(source, name, column, output, mode):
    expected = output["kind"]
    source_kind = physical_kind(column)
    params = {}
    operator = "copy"
    if mode == "evidence" and column.get("unit") and output.get("unit"):
        try:
            incoming, outgoing = unit_id(column["unit"]), unit_id(output["unit"])
        except ValueError:
            return None
        if UNITS[incoming].dimension != UNITS[outgoing].dimension:
            return None
        if incoming != outgoing:
            if expected not in {"number", "decimal", "integer"}:
                return None
            params = {"from_unit": incoming, "to_unit": outgoing}
            operator = "unit"
    if operator == "copy" and mode == "evidence" and isinstance(column.get("codes"), dict) and output.get("enum"):
        codes = column["codes"]
        if codes and set(codes.values()) <= set(output["enum"]):
            params = {"codes": codes}
            operator = "enum"
    if operator == "copy":
        compatible = recognized_kind(expected) == source_kind or (
            expected in {"number", "decimal"} and source_kind in {"integer", "number"})
        if not compatible:
            shapes = column.get("shapes", {})
            numeric_text = shapes.get("integer_text", 0) + shapes.get("decimal_text", 0) > 0
            if (mode == "evidence" and ((expected in {"number", "integer", "decimal"} and numeric_text)
                                        or expected == "boolean" and shapes.get("boolean_text", 0))):
                operator = "cast"
            else:
                return None
    return {"target": output["name"], "op": operator, "inputs": [{"source": source, "field": name}],
            "params": params}


def association_candidates(context: dict, profiles: dict, mode: str):
    candidates = []
    if mode == "evidence":
        for entry in context.get("candidate_relationships", ()):
            definition = entry.get("definition") or {}
            matched, rows = entry.get("matched", 0), entry.get("left_records", 0)
            if not entry.get("right_unique") or not matched or not rows:
                continue
            try:
                association = Association.model_validate(definition)
            except ValidationError:
                continue
            metric = (bool(entry.get("declared_support")), matched / rows, matched)
            if metric[0] or matched >= max(3, 0.6 * rows):
                candidates.append((metric, association))
        return candidates
    constraints = context.get("constraints") or {}
    for source, fields in profiles.items():
        for lookup, lookup_fields in profiles.items():
            if source == lookup:
                continue
            schema = constraints.get(lookup, {})
            right_keys = {fields[0] for fields in [schema.get("primary_key") or [], *(schema.get("unique_keys") or [])]
                          if len(fields) == 1}
            for left, column in fields.items():
                for right in right_keys:
                    if right not in lookup_fields or physical_kind(column) != physical_kind(lookup_fields[right]):
                        continue
                    score = name_score(left, right)
                    if normalized(left) == normalized(lookup + "_" + right):
                        score += 8
                    if score:
                        candidates.append(((True, float(score), 0), Association(
                            left={"source": source, "field": left}, right={"source": lookup, "field": right})))
    return candidates


def reachable_graph(root: str | None, candidates) -> dict:
    reached = {root: None} if root else {}
    ordered = sorted(candidates, key=lambda item: (
        not item[0][0], -item[0][1], -item[0][2], item[1].left.field, item[1].right.field))
    frontier = [root] if root else []
    index = defaultdict(list)
    for _, association in ordered:
        index[association.left.source].append(association)
    while frontier:
        source = frontier.pop(0)
        for association in index[source]:
            destination = association.right.source
            if destination not in reached:
                reached[destination] = association
                frontier.append(destination)
    return reached


def used_associations(mappings, reached) -> list[Association]:
    selected = {}
    for hypothesis in mappings:
        current = hypothesis["inputs"][0]["source"]
        while association := reached.get(current):
            selected[current] = association
            current = association.left.source
    return [reached[source] for source in reached if source in selected]


def schema_hypotheses(context, profiles, targets, mode):
    vocabulary = context.get("semantic_vocabulary") or {item["name"]: item["description"] for item in targets}
    for source, fields in profiles.items():
        for name, column in fields.items():
            scores = sorted(((semantic_score(name, column, label, description, mode), label)
                             for label, description in vocabulary.items()), reverse=True)
            if not scores or scores[0][0] < 4 or (len(scores) > 1 and scores[0][0] == scores[1][0]):
                continue
            score, label = scores[0]
            kind = physical_kind(column)
            shapes = column.get("shapes", {})
            count = column.get("count", 0)
            if mode == "evidence" and count:
                if shapes.get("iso_date") == count:
                    kind = "date"
                elif shapes.get("iso_datetime") == count:
                    kind = "datetime"
            yield Understanding(source=source, field=name, kind=kind, semantic=label, confidence=min(0.96, score / 24))


def static_plan(context: dict, mode: str) -> AutonomyPlan:
    profiles = {item["source"]: item["fields"] for item in context.get("source_profiles", ())}
    targets, primary, standard = declared_target(context, mode)
    options = {}
    for output in targets:
        candidates = []
        for source, fields in profiles.items():
            for name, column in fields.items():
                label = output.get("semantic") or output["name"]
                score = semantic_score(name, column, label, output.get("description", ""), mode)
                if label != output["name"]:
                    score = max(score, semantic_score(name, column, output["name"], output.get("description", ""), mode))
                if score >= 4:
                    candidate = proposed_mapping(source, name, column, output, mode)
                    if candidate:
                        candidates.append((score, source, name, candidate))
        options[output["name"]] = sorted(candidates, key=lambda item: (-item[0], item[1], item[2]))
    associations = association_candidates(context, profiles, mode)
    roots = [source for _, source, _, _ in options.get(primary, ())]
    root = next(iter(roots), next(iter(profiles), None))
    reached = reachable_graph(root, associations)
    selected = []
    alternatives = []
    uncertainties = []
    for output in targets:
        name = output["name"]
        suitable = [item for item in options[name] if item[1] in reached and (name != primary or item[1] == root)]
        if not suitable or len(suitable) > 1 and suitable[0][0] == suitable[1][0] and mode == "evidence":
            uncertainties.append(f"请核实目标字段 {name} 的来源和含义。")
            continue
        score, _, _, proposal = suitable[0]
        selected.append({**proposal, "confidence": min(0.96, score / 24)})
        if len(suitable) > 1:
            alternatives.append(suitable[1][3])
    relations = used_associations(selected, reached)
    if not targets and associations:
        relations = [association.model_copy(update={"use_for_delivery": False})
                     for _, association in associations[:6]]
    quality = []
    for candidate in context.get("candidate_quality", ()):
        if mode == "names" and (candidate.get("review_only") or candidate.get("kind") == "outlier"):
            continue
        shape = {key: candidate[key] for key in ("kind", "source", "fields", "params") if key in candidate}
        try:
            quality.append(QualityHypothesis.model_validate(shape))
        except ValidationError:
            continue
    probes = (
        [Probe(mapping=MappingHypothesis.model_validate(item)) for item in alternatives[:6]]
        if mode == "evidence" else []
    )
    return AutonomyPlan(standard_ref=standard, root=root, primary_key=primary, mappings=selected,
                        associations=relations[:24], schema=list(schema_hypotheses(context, profiles, targets, mode))[:512],
                        quality=quality[:96], uncertainties=uncertainties[:24], probes=probes)


def review_plan(context: dict, mode: str) -> AutonomyPlan:
    previous = AutonomyPlan.model_validate(context["previous_plan"])
    if mode == "names":
        return previous
    measured_mappings = context.get("assessment", {}).get("mappings", {})
    possible = defaultdict(list)
    for observation in context.get("probe_results", ()):
        result = observation.get("result", {})
        if (observation.get("type") == "mapping" and result.get("supported")
                and result.get("evidence", {}).get("semantic_declared")):
            item = MappingHypothesis.model_validate(observation["hypothesis"])
            possible[item.target].append(item)
    replacements = []
    for item in previous.mappings:
        evidence = measured_mappings.get(mapping_key(item), {})
        options = [candidate for candidate in possible[item.target]
                   if {ref.source for ref in candidate.inputs} == {ref.source for ref in item.inputs}]
        if not evidence.get("supported") and len(options) == 1:
            item = options[0]
        replacements.append(item)
    return previous.model_copy(update={"mappings": replacements, "probes": ()})


class BaselinePlanner:
    """A local rule comparison; replies are never reported as LLM calls."""

    def __init__(self, mode: str = "evidence"):
        if mode not in {"evidence", "names"}:
            raise ValueError("Unknown autonomy baseline.")
        self.mode = mode

    def autonomy(self, context: dict, phase: str):
        started = time.perf_counter()
        plan = (review_plan(context, self.mode) if phase == "review" and context.get("previous_plan") else
                static_plan(context, self.mode))
        return plan, {"mode": "local_rule_baseline", "baseline": self.mode, "phase": phase,
                      "elapsed_ms": round((time.perf_counter() - started) * 1000), "usage": {}}
