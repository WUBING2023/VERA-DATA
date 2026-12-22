"""Check proposed entity relationships on frozen data before accepting matches."""

from collections.abc import Iterable

from .autonomy_contracts import Association, link_from_definition
from .contracts import Link, Snapshot
from .governance import include_exact_proposals, join_evidence, links_needing_review
from .relationship_discovery import scope_variants
from .relationship_reach import measure_chain
from .relationships import advanced, compatible, field_pairs, measure, relationship_id, resolve
from .sources import series_for
from .store import digest


DISCOVERY_FIELDS = 24
SUGGESTION_LIMIT = 60
WITNESS_LIMIT = 6


def relation_key(association: Association) -> str:
    return "association_" + digest([relationship_id(association.execution_link()), association.cardinality,
                                    association.role])[:24]


def from_evidence(item: dict) -> Link:
    return link_from_definition({"left": item["left"], "right": item["right"], "cardinality": "many_to_one",
                                 **item.get("definition", {}), "reason": "由冻结数据上的候选实测得到。"})


def binding(link: Link, schemas: dict, snapshots: dict[str, Snapshot]) -> list[str]:
    if link.method != "exact" or link.supplement or getattr(link, "key_preparation", ()):
        return []
    left, right = link.left.source, link.right.source
    pairs = set(field_pairs(link))
    left_schema = schemas.get(left, {})
    right_schema = schemas.get(right, {})
    declared = []
    for fk in left_schema.get("foreign_keys", ()):
        if fk.get("target_source") == right and set(zip(fk.get("fields", ()), fk.get("target_fields", ()))) == pairs:
            declared.append("declared_foreign_key")

    def namespace(source, schema, field):
        return schema.get("fields", {}).get(field, {}).get("namespace") or snapshots[source].fields[field].namespace

    if all((left_ns := namespace(left, left_schema, a)) and left_ns == namespace(right, right_schema, b)
           for a, b in pairs):
        declared.append("shared_identifier_namespace")
    return declared


def nominal_scope(link: Link, schemas: dict) -> bool:
    fields = schemas.get(link.left.source, {}).get("fields", {})
    right_fields = schemas.get(link.right.source, {}).get("fields", {})
    keys = field_pairs(link) if link.method == "exact" else ((link.left.field, link.right.field), *field_pairs(link))
    return any(fields.get(a, {}).get("namespace") and right_fields.get(b, {}).get("namespace")
               and fields[a]["namespace"] != right_fields[b]["namespace"] for a, b in keys)


def rank(item: dict) -> tuple:
    return (item.get("right_duplicate_keys", 0) != 0, item.get("comparison_limit", False),
            item.get("namespace_matches") is not True, -item["matches"] / max(1, item["left_records"]), item["id"])


class RelationshipVerifier:
    def __init__(self, snapshots: dict[str, Snapshot], schemas: dict, profiles: Iterable[dict] = ()):
        self.snapshots = snapshots
        self.schemas = schemas
        observed = {item["source"]: item["fields"] for item in profiles}
        subsets = {}
        self.limited = set()
        for name, snapshot in snapshots.items():
            schema = schemas.get(name, {})
            primary = set(schema.get("primary_key", ()))
            fields = snapshot.fields
            if len(fields) > DISCOVERY_FIELDS and name in observed:
                # A column that is NULL in every frozen record cannot match a key. Keep every non-NULL
                # column, even one with blank text, and leave the original snapshot available to execution.
                fields = {key: value for key, value in fields.items()
                          if observed[name].get(key, {}).get("null_count") != len(snapshot.records)}
            if len(fields) > DISCOVERY_FIELDS:
                self.limited.add(name)
            ordered = sorted(fields, key=lambda field: (field not in primary, not snapshot.fields[field].namespace,
                             snapshot.fields[field].type not in {"text", "integer"}, field))
            subsets[name] = snapshot.model_copy(update={"fields": {key: fields[key] for key in ordered[:DISCOVERY_FIELDS]}})
        self.base = join_evidence(subsets, discover=True)
        self.cached = {}

    def compatible(self, link: Link) -> bool:
        left, right = self.snapshots.get(link.left.source), self.snapshots.get(link.right.source)
        return bool(left is not None and right is not None and link.left.source != link.right.source
                    and compatible(left, right, link) and not nominal_scope(link, self.schemas))

    def outcome(self, link: Link):
        key = relationship_id(link)
        if key not in self.cached:
            self.cached[key] = resolve(self.snapshots[link.left.source], self.snapshots[link.right.source], link)
        return self.cached[key]

    def suggestions(self) -> list[dict]:
        results = []
        for item in sorted(self.base, key=rank):
            if not item["matches"] or item["right_duplicate_keys"] or item.get("namespace_matches") is False:
                continue
            link = from_evidence(item)
            if not self.compatible(link):
                continue
            results.append({"id": item["id"], "definition": link.model_dump(mode="json", exclude={"reason"}),
                            "matched": item["matches"], "left_records": item["left_records"],
                            "right_unique": not item["right_duplicate_keys"],
                            "declared_support": binding(link, self.schemas, self.snapshots)})
            if len(results) == SUGGESTION_LIMIT:
                break
        return results

    def evidence(self, links: Iterable[Link]) -> list[dict]:
        scope_of = {}
        measured = {}
        for link in links:
            if not self.compatible(link):
                continue
            left, right = self.snapshots[link.left.source], self.snapshots[link.right.source]
            measured[relationship_id(link)] = link
            if getattr(link, "key_preparation", ()):
                continue
            for scoped in scope_variants(link, left, right):
                if self.compatible(scoped):
                    key = relationship_id(scoped)
                    scope_of.setdefault(key, set()).add(relationship_id(link))
                    measured[key] = scoped
        evidence = include_exact_proposals(self.snapshots, self.base, list(measured.values()))
        by_id = {item["id"]: item for item in evidence}
        for key, link in measured.items():
            if advanced(link):
                by_id[key] = measure(self.snapshots[link.left.source], self.snapshots[link.right.source], link, self.outcome(link))
            if key in scope_of:
                by_id[key] = {**by_id[key], "scope_for": sorted(scope_of[key])}
        return list(by_id.values())

    def witness(self, link: Link, outcome, evidence: list[dict]) -> dict | None:
        """A different key must resolve the same row pairs, including in both directions."""
        selected_keys = set(field_pairs(link))
        selected_keys.add((link.left.field, link.right.field))
        lhs, rhs = map(set, zip(*selected_keys))
        selected_count = sum(position is not None for position in outcome.targets)
        left, right = self.snapshots[link.left.source], self.snapshots[link.right.source]
        count = 0
        for item in sorted(evidence, key=rank):
            if item["left"]["source"] != left.source or item["right"]["source"] != right.source:
                continue
            if item["matches"] < max(6, selected_count * 0.5) or item["right_duplicate_keys"]:
                continue
            alternate = from_evidence(item)
            pairs = field_pairs(alternate)
            if (alternate.method != "exact" or alternate.supplement or getattr(alternate, "key_preparation", ())
                    or not pairs or not self.compatible(alternate)):
                continue
            if lhs.intersection(a for a, _ in pairs) or rhs.intersection(b for _, b in pairs):
                continue
            if any(series_for(left, a).equals(series_for(left, old)) for a, _ in pairs for old in lhs):
                continue
            if any(series_for(right, b).equals(series_for(right, old)) for _, b in pairs for old in rhs):
                continue
            count += 1
            other = self.outcome(alternate)
            overlap = 0
            contradicts = False
            for selected, second in zip(outcome.targets, other.targets, strict=True):
                if second is None:
                    continue
                if selected != second:
                    contradicts = True
                    break
                overlap += 1
            if not contradicts and overlap >= max(6, selected_count * 0.8):
                return {"reference": item["id"], "agreed_rows": overlap, "selected_matches": selected_count}
            if count == WITNESS_LIMIT:
                break
        return None

    def verify(self, associations: tuple[Association, ...], delivery: list[Link], reuse: set[str]) -> dict[str, dict]:
        links: dict[str, Link] = {}
        results = {}
        for association in associations:
            try:
                link = association.execution_link()
                key = relation_key(association)
            except ValueError as error:
                key = "association_" + digest(association.model_dump(mode="json"))[:24]
                results[key] = {"valid": False, "supported": False, "reason": str(error)}
                continue
            links[key] = link
        evidence = measure_chain(delivery, self.snapshots, self.evidence(links.values()))
        by_id = {item["id"]: item for item in evidence}
        planned = [*delivery, *(link for link in links.values() if link not in delivery)]
        review = {item["id"]: item for item in links_needing_review(planned, evidence, include_close=True, strict_relationships=True)}
        for association in associations:
            try:
                key = relation_key(association)
            except ValueError:
                continue
            link = links[key]
            identifier = relationship_id(link)
            if identifier not in by_id or not self.compatible(link):
                results[key] = {"valid": False, "supported": False, "reason": "incompatible_fields_or_namespace"}
                continue
            outcome = self.outcome(link)
            item = by_id[identifier]
            matched = [value for value in outcome.targets if value is not None]
            identity_conflict = association.cardinality == "one_to_one" and len(set(matched)) != len(matched)
            hard = bool(not matched or outcome.right_duplicate_keys or outcome.comparison_limit or outcome.conflicting_groups
                        or outcome.invalid_right_rows or identity_conflict or review.get(identifier, {}).get("reason") == "missing_relationship_constraint")
            proof = binding(link, self.schemas, self.snapshots)
            prepared = outcome.key_preparation is not None
            unsafe_preparation = prepared and any(outcome.key_preparation.values())
            conflicts = []
            check = review.get(identifier)
            if check:
                for alt_id in check["alternatives"][:WITNESS_LIMIT]:
                    alternate = from_evidence(by_id[alt_id])
                    if self.compatible(alternate) and self.outcome(alternate).targets != outcome.targets:
                        conflicts.append(alt_id)
            suspect_meaning = item.get("unverified_identifier_scope") or item.get("conflicting_identifier_meanings")
            witness = None if hard or conflicts or proof or suspect_meaning or prepared else self.witness(link, outcome, evidence)
            limited = link.left.source in self.limited or link.right.source in self.limited
            coverage = len(matched) / max(1, len(outcome.targets))
            reuse_ok = key in reuse and coverage >= 0.8
            ambiguous = "ambiguous_relationship" in outcome.exceptions.values()
            supported = bool(not hard and not conflicts and not ambiguous and (proof or not limited and (witness or reuse_ok)))
            results[key] = {"valid": not hard, "supported": supported, "reason": (
                "verified" if supported else "unsafe_key_preparation" if unsafe_preparation else
                "unresolvable_relationship" if hard else "competing_row_assignments" if conflicts
                else "insufficient_identity_evidence"), "matches": len(matched), "left_records": len(outcome.targets),
                "right_records": len(self.snapshots[link.right.source].records), "coverage": coverage,
                "cardinality": association.cardinality, "admin_evidence": proof, "witness": witness,
                "revalidated_catalog_asset": reuse_ok, "alternatives": conflicts,
                "comparison_limited": limited or outcome.comparison_limit, "exceptions": outcome.summary()["exceptions_by_reason"],
                **({"key_preparation": outcome.key_preparation} if prepared else {}),
                **({"reachable_matches": item["reachable_matches"], "reachable_records": item["reachable_records"]}
                   if "reachable_matches" in item else {})}
        return results

    def record_pairs(self, association: Association) -> list[list[str]]:
        link = association.execution_link()
        if not self.compatible(link):
            return []
        left, right = self.snapshots[link.left.source], self.snapshots[link.right.source]
        pairs = [[left.records[index]["ref"], right.records[target]["ref"]]
                 for index, target in enumerate(self.outcome(link).targets) if target is not None]
        return [[b, a] for a, b in pairs] if association.cardinality == "one_to_many" else pairs
