"""Build model observations and verify structured hypotheses without trusting model assertions."""

import re
from collections import Counter

from .autonomy_contracts import AutonomyPlan, AutonomyRequest, Target
from .autonomy_measurement import discover_quality, inspect_snapshot, measure_mapping, measure_quality
from .autonomy_relationship import RelationshipVerifier, relation_key
from .sources import record_value
from .store import digest


def document(plan: AutonomyPlan) -> dict:
    return plan.model_dump(mode="json", by_alias=True)


def recognized_kind(kind):
    return {"string": "text", "date": "text", "datetime": "text", "enum": "text"}.get(kind, kind)


def words(text: str) -> set[str]:
    separated = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    return {token for token in re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", separated.lower())
            if token not in {"of", "the", "a", "and", "for", "from", "in", "row", "field", "value", "code", "identifier"}}


def descriptive_support(field: str, shape: dict, target: Target) -> bool:
    wanted = words(target.name) | words(target.semantic or "")
    example = words(target.description)
    description = words(shape.get("description") or shape.get("comment") or "")
    observed = words(field) | description
    if not wanted or not observed:
        return False
    strong_description = len((wanted | example) & description) >= 2 and bool(wanted & description)
    return strong_description or len(wanted) >= 2 and wanted <= observed


def mapping_key(item) -> str:
    return "mapping_" + digest(item.model_dump(mode="json", exclude={"confidence", "evidence"}))[:24]


def quality_key(item) -> str:
    return "quality_" + digest(item.model_dump(mode="json", exclude={"confidence", "evidence"}))[:24]


def schema_key(item) -> str:
    return "schema_" + digest([item.source, item.field, item.semantic])[:24]


def target_from_standard(field) -> Target:
    semantic = field.semantic if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", field.semantic) else field.id
    return Target(name=field.id, kind=field.type, description=field.description[:600] or field.id,
                  semantic=semantic, enum=field.values, nullable=field.nullable, unit=field.currency)


def declared_targets(request: AutonomyRequest, plan: AutonomyPlan, standards: dict) -> tuple:
    if request.targets:
        return request.targets, request.primary_key or request.targets[0].name, None, False
    ref = request.standard_ref or plan.standard_ref
    if ref in standards:
        standard = standards[ref]
        return tuple(map(target_from_standard, standard.fields)), standard.primary_key, standard, False
    return plan.proposed_targets, plan.primary_key, None, bool(plan.proposed_targets)


def issue(items: list[dict], key: str, reason: str, hard: bool = False) -> None:
    detail = {"id": key, "reason": reason, "hard": hard}
    if detail not in items:
        items.append(detail)


def local_stats(profile: dict) -> dict:
    # Metadata can contain raw provider paths, free SQL checks, or source code values. Publish only these facts.
    allow = {"type", "description", "comment", "unit", "declared_type", "nullable", "path", "semantic", "namespace",
             "count", "null_count", "distinct_count", "type_counts", "shapes", "shape_counts", "primary_key",
             "observed_type", "records", "non_null", "valid_count", "code_cardinality", "observed_kind", "declared",
             "blank_count", "typed_records", "text_length_bins", "numeric_signs", "numeric_magnitude_bins"}
    return {"source": profile["source"], "record_count": profile["record_count"],
            "fields": {name: {key: value for key, value in item.items() if key in allow}
                       for name, item in profile["fields"].items()}}


class UnderstandingSession:
    def __init__(self, snapshots, schemas, request: AutonomyRequest, standards: dict, reusable=()):
        self.snapshots = snapshots
        self.schemas = schemas
        self.request = request
        self.standards = standards
        self.profiles = [local_stats(inspect_snapshot(snapshot, schemas.get(source)))
                         for source, snapshot in snapshots.items()]
        self.relationships = RelationshipVerifier(snapshots, schemas, self.profiles)
        self.reusable = set(reusable)

    def context(self) -> dict:
        schemas = {source: {key: schema[key] for key in ("primary_key", "unique_keys", "foreign_keys") if key in schema}
                   for source, schema in self.schemas.items()}
        for schema in schemas.values():
            if "foreign_keys" in schema:
                schema["foreign_keys"] = [
                    {key: value for key, value in item.items() if key in {"fields", "target_fields", "target_source", "target_table"}}
                    for item in schema["foreign_keys"]
                ]
        return {"requirement": self.request.requirement,
                "targets": [target.model_dump(mode="json") for target in self.request.targets],
                "primary_key": self.request.primary_key, "requested_standard": self.request.standard_ref,
                "standards": [entry.model_dump(mode="json") for entry in self.standards.values()],
                "semantic_vocabulary": self.request.semantic_vocabulary, "source_profiles": self.profiles,
                "constraints": schemas, "candidate_relationships": self.relationships.suggestions(),
                "candidate_quality": discover_quality(self.snapshots, self.schemas)}

    def topology(self, plan: AutonomyPlan, root: str | None) -> tuple[list, set[str], list[dict]]:
        if root is None:
            return [], set(), []
        if root not in self.snapshots:
            return [], set(), [{"id": "delivery_root", "reason": "unknown_root", "hard": True}]
        reached = {root}
        selected = []
        blockers = []
        pending = []
        for item in plan.associations:
            if not item.use_for_delivery:
                continue
            try:
                pending.append((relation_key(item), item.execution_link()))
            except ValueError:
                issue(blockers, "delivery_graph", "unsupported_cardinality_or_key", True)
        while pending:
            next_link = next(((key, link) for key, link in pending if link.left.source in reached), None)
            if next_link is None:
                issue(blockers, "delivery_graph", "unreachable_association", True)
                break
            key, link = next_link
            pending.remove(next_link)
            if link.right.source in reached:
                issue(blockers, key, "multiple_paths_to_same_source_or_cycle", True)
                continue
            reached.add(link.right.source)
            selected.append((key, link))
        return selected, reached, blockers

    def align(self, root: str, links: list) -> list[dict[str, int]]:
        if root not in self.snapshots or any(not self.relationships.compatible(link) for _, link in links):
            return []
        results = [(link, self.relationships.outcome(link).targets) for _, link in links]
        rows = []
        for index in range(len(self.snapshots[root].records)):
            positions = {root: index}
            for link, targets in results:
                source = positions.get(link.left.source)
                if source is not None and (target := targets[source]) is not None:
                    positions[link.right.source] = target
            rows.append(positions)
        return rows

    def aligned_values(self, mapping, positions: dict):
        for ref in mapping.inputs:
            snapshot = self.snapshots.get(ref.source)
            row = positions.get(ref.source)
            field = snapshot.fields.get(ref.field) if snapshot is not None else None
            yield record_value(snapshot.records[row], field) if field is not None and row is not None else None

    def assess(self, plan: AutonomyPlan) -> dict:
        targets, primary, standard, inferred_standard = declared_targets(self.request, plan, self.standards)
        target_by_name = {target.name: target for target in targets}
        root = plan.root
        if root is None and primary:
            primary_mapping = next((item for item in plan.mappings if item.target == primary), None)
            if primary_mapping is not None and len({item.source for item in primary_mapping.inputs}) == 1:
                root = primary_mapping.inputs[0].source
        links, reached, blockers = self.topology(plan, root)
        relations = self.relationships.verify(plan.associations, [link for _, link in links], self.reusable)
        relation_ids_used = {key for key, _ in links}
        for key, result in relations.items():
            if key in relation_ids_used and (not result["valid"] or not result["supported"]):
                issue(blockers, key, result["reason"], not result["valid"])
        graph_ready = bool(root and all(relations.get(key, {}).get("valid") for key in relation_ids_used)
                           and not any(item["hard"] for item in blockers))
        positions = self.align(root, links) if graph_ready and root is not None else []

        if self.request.standard_ref and plan.standard_ref != self.request.standard_ref:
            issue(blockers, "standard_selection", "registered_standard_differs", True)
        elif plan.standard_ref and plan.standard_ref not in self.standards:
            issue(blockers, "standard_selection", "unknown_registered_standard", True)
        elif inferred_standard:
            issue(blockers, "standard_selection", "new_standard_requires_business_confirmation")
        if targets and (len(target_by_name) != len(targets) or primary not in target_by_name or not root):
            issue(blockers, "delivery_contract", "missing_valid_primary_key_or_root", True)
        if self.request.dataset and not targets:
            issue(blockers, "delivery_contract", "no_delivery_standard", True)

        mappings = {}
        multiplicity = Counter(item.target for item in plan.mappings)
        for target in targets:
            if multiplicity[target.name] != 1:
                issue(blockers, "target_" + target.name, "target_requires_one_mapping", True)
        for item in plan.mappings:
            key = mapping_key(item)
            target = target_by_name.get(item.target)
            if target is None or any(ref.source not in reached for ref in item.inputs):
                issue(blockers, key, "target_or_mapping_source_unavailable", True)
                mappings[key] = {"valid": False, "supported": False, "reason": "target_or_mapping_source_unavailable"}
                continue
            # Only use the same resolved input row positions when measuring a multi-source expression.
            sample = (list(self.aligned_values(item, row)) for row in positions) if positions else None
            measured = measure_mapping(item.model_dump(mode="json"), target.model_dump(mode="json"),
                                       self.snapshots, self.schemas, rows=sample)
            operation = measured["valid"] and measured.get("converted", 0) > 0
            human_basis = self.mapping_semantics(item, target)
            support = bool(measured["supported"] and (human_basis or key in self.reusable))
            mappings[key] = {**measured, "supported": support, "semantic_basis": human_basis,
                             "revalidated_catalog_asset": bool(key in self.reusable and support)}
            if not operation or not support:
                issue(blockers, key, "invalid_mapping" if not operation else "mapping_semantics_need_confirmation", not operation)

        schema_results = {}
        for item in plan.understanding:
            source = self.snapshots.get(item.source)
            shape = self.schemas.get(item.source, {}).get("fields", {}).get(item.field, {})
            definition = self.request.semantic_vocabulary.get(item.semantic)
            valid = bool(source and item.field in source.fields and (not self.request.semantic_vocabulary or definition))
            physical = valid and (item.kind is None or recognized_kind(item.kind) == source.fields[item.field].type)
            if valid and definition:
                labelled = Target(name=item.semantic, kind=item.kind or source.fields[item.field].type, description=definition)
                described = descriptive_support(item.field, shape, labelled)
            else:
                described = False
            supported = bool(valid and (shape.get("semantic") == item.semantic or described and physical))
            schema_results[schema_key(item)] = {"valid": valid, "supported": supported,
                                                "physical_type_consistent": bool(physical)}

        checks = {}
        for item in plan.quality:
            measured = measure_quality(item.model_dump(mode="json"), self.snapshots, self.schemas)
            key = quality_key(item)
            checks[key] = measured
            if not measured["valid"]:
                issue(blockers, key, "invalid_quality_rule", True)
        for text in plan.uncertainties:
            issue(blockers, "question_" + digest(text)[:24], text)
        return {"root": root, "targets": [target.model_dump(mode="json") for target in targets], "primary_key": primary,
                "standard_ref": standard.ref if standard else None, "schema": schema_results, "mappings": mappings,
                "associations": relations, "quality": checks, "blockers": blockers}

    def mapping_semantics(self, mapping, target: Target) -> str | None:
        if mapping.op in {"scaled_product", "elapsed"}:
            return None
        if any(ref.field not in self.snapshots[ref.source].fields for ref in mapping.inputs):
            return None
        metadata = [self.schemas.get(ref.source, {}).get("fields", {}).get(ref.field, {}) for ref in mapping.inputs]
        labels = {target.semantic, target.name} - {None}
        if all(shape.get("semantic") in labels for shape in metadata):
            return "declared_semantics"
        if len(metadata) == 1:
            ref = mapping.inputs[0]
            field = self.snapshots[ref.source].fields[ref.field]
            if field.semantic in labels:
                return "declared_semantics"
            shape = metadata[0]
            description = shape.get("description") or shape.get("comment") or field.description or ""
            if description and descriptive_support(ref.field, {**shape, "description": description}, target):
                return "source_description_and_target_definition"
        return None

    def probe(self, plan: AutonomyPlan) -> list[dict]:
        targets, *_ = declared_targets(self.request, plan, self.standards)
        by_name = {target.name: target for target in targets}
        output = []
        for item in plan.probes:
            if item.association is not None:
                evidence = self.relationships.verify((item.association,), [], self.reusable)
                output.append({"type": "association", "hypothesis": item.association.model_dump(mode="json"), "result": evidence})
            elif item.mapping is not None:
                target = by_name.get(item.mapping.target)
                if target is None:
                    output.append({"type": "mapping", "result": {"valid": False, "reason": "unknown_target"}})
                    continue
                result = measure_mapping(item.mapping.model_dump(mode="json"), target.model_dump(mode="json"),
                                         self.snapshots, self.schemas)
                output.append({"type": "mapping", "hypothesis": item.mapping.model_dump(mode="json"), "result": result})
            else:
                result = measure_quality(item.quality.model_dump(mode="json"), self.snapshots, self.schemas)
                output.append({"type": "quality", "hypothesis": item.quality.model_dump(mode="json"),
                               "result": {key: value for key, value in result.items() if key != "violation_refs"}})
        return output


def shareable(assessment: dict) -> dict:
    return {**assessment, "quality": {key: {k: v for k, v in item.items() if k != "violation_refs"}
                                      for key, item in assessment["quality"].items()}}
