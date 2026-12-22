"""Store confirmed semantic assets with field and downstream version dependencies."""

import sqlite3

from .autonomy_planning import document
from .optimization_definitions import compact_refs, definition_value, group_key, plan_nodes, variable_key
from .store import Conflict, digest


def asset_key(run, node):
    purpose = run["request"]["purpose_ref"]
    if node.startswith("variable:"):
        return "variable:" + digest([purpose, node])
    return "group:" + digest([purpose, run["autonomy_scope"], node])


def known_definitions(catalog, run):
    purpose = run["request"]["purpose_ref"]
    sources = set(run["inputs"])
    return {item["payload"]["node"]: item for item in catalog.assets()
            if item["kind"] in {"variable", "group"} and item["payload"]["purpose"] == purpose
            and set(item["dependencies"]).issubset(sources)
            and (item["kind"] == "variable" or item["payload"]["scope"] == run["autonomy_scope"])}


def version_ref(asset):
    return {name: asset[name] for name in ("key", "version", "digest")}


def persist_optimization(catalog, run, definition, plan, known, previous, connection):
    connection.row_factory = sqlite3.Row
    work = run["optimization"]
    purpose, scope = run["request"]["purpose_ref"], run["autonomy_scope"]
    accepted = work["accepted"]
    previous_active = {item["key"]: item for item in catalog.assets(connection=connection)}
    invalidated, datasets = set(), set()
    certified, reused, transferred = {}, [], []

    def impacts(result):
        invalidated.update(result["invalidated_assets"])
        datasets.update(result["impacted_datasets"])

    def definition_proof(node):
        basis = accepted[node]
        attestation = work["attestations"].get(node) if basis == "expert" else None
        reference = version_ref(known[node]) if basis == "catalog" else (
            work["transfer_proofs"][node]["origin"] if basis == "transfer" else None)
        return {"basis": "expert" if attestation else "verifier", "run_id": run["id"],
                "digest": work["definition_digest"], "attestation": attestation,
                "reference": reference}

    def save_definition(node, kind, item, refs, upstream=()):
        key = asset_key(run, node)
        current = previous_active.get(key)
        recorded = known.get(node)
        if (version_ref(current) if current else None) != (version_ref(recorded) if recorded else None):
            raise Conflict("组织中的字段或分组定义已变化，请刷新后重新验证。")
        deps = compact_refs(refs)
        payload = {"purpose": purpose, "scope": scope if kind == "group" else None,
                   "node": node, "definition": definition_value(item)}
        if accepted[node] == "transfer":
            upstream = [work["transfer_proofs"][node]["origin"]]
        elif kind == "variable" and accepted[node] == "catalog":
            upstream = known[node]["upstream"]
        saved = catalog.save_asset(kind, payload, deps, definition_proof(node), key=key,
                                   upstream=upstream, expected=run["observations"], connection=connection)
        impacts(saved)
        certified[node] = version_ref(saved)
        if accepted[node] == "catalog":
            reused.append(certified[node])
        elif accepted[node] == "transfer":
            transferred.append({"node": node, "asset": certified[node], "origin": upstream[0]})

    for item in definition.variables:
        node = variable_key(item.field)
        if node in accepted and node not in work.get("task_business_definitions", ()):
            save_definition(node, "variable", item, (item.field,))
    for item in definition.groups:
        node = group_key(item)
        if node in accepted:
            keys = list(dict.fromkeys(variable_key(ref) for ref in item.fields))
            if all(key in certified for key in keys):
                save_definition(node, "group", item, item.fields, [certified[key] for key in keys])

    if previous is not None and work.get("removed_nodes"):
        references = {**previous["optimization"].get("knowledge", {}), **work.get("removed_refs", {})}
        for node in work["removed_nodes"]:
            old = references.get(node)
            if old and old["key"] in previous_active:
                if old != version_ref(previous_active[old["key"]]):
                    raise Conflict("该定义已被其他任务更新，请先刷新。")
                impacts(catalog.invalidate(old["key"], "semantic_definition_removed",
                                          expected_version=old["version"], connection=connection))

    if work.get("prior_output") and run["state"] == "awaiting_release":
        impacts(catalog.invalidate("plan:workflow:" + work["prior_output"], "workflow_revised", connection=connection))
    work["knowledge"], work["knowledge_reused"] = certified, reused
    if "knowledge_transfer" in work:
        work["knowledge_transferred"] = transferred
    work["catalog_impact"] = {"invalidated_assets": sorted(invalidated), "impacted_datasets": sorted(datasets),
                              "affected_runs": sorted({previous_active[key]["proof"]["run_id"] for key in invalidated
                                                       if key in previous_active and previous_active[key]["proof"].get("run_id")})}
    if run["state"] != "awaiting_release":
        return
    proof = {"basis": "expert" if work.get("change") else "verifier", "digest": run["plan_digest"],
             "run_id": run["id"]}
    group_outputs = {item.output.name: group_key(item) for item in definition.groups if item.selected}
    dependencies = []
    for kind, node_key, item, fields, target in plan_nodes(plan):
        upstream = [asset for node, asset in certified.items() if node.startswith("variable:")
                    and any(node == "variable:" + f"{source}.{column}" for source, columns in fields.items() for column in columns)]
        if kind == "mapping" and group_outputs.get(target) in certified:
            upstream.append(certified[group_outputs[target]])
        payload = {"purpose": purpose, "workflow": work["workflow_id"], "definition": document(item)}
        saved = catalog.save_asset(kind, payload, fields, proof, key=kind + ":workflow:" + digest([run["id"], node_key]),
                                   upstream=upstream, expected=run["observations"], connection=connection)
        dependencies.append(version_ref(saved))
    upstream = list({item["key"]: item for item in [*certified.values(), *dependencies]}.values())
    plan_asset = catalog.save_asset("plan", {"workflow": work["workflow_id"], "scope": scope, "definition": run["approved_plan"],
                                            "semantic_definition_digest": work["definition_digest"]}, {}, proof,
                                    key="plan:workflow:" + run["id"], upstream=upstream, connection=connection)
    dataset = catalog.save_asset("dataset", run["version"], {}, proof, key="dataset:" + run["id"],
                                 upstream=[version_ref(plan_asset)], connection=connection)
    work["release_asset"] = version_ref(dataset)


def active_release_asset(run, connection, *, section="optimization"):
    ref = run[section].get("release_asset")
    if ref is not None:
        row = connection.execute("""
            SELECT fingerprint FROM nexus_catalog_asset
            WHERE organization = ? AND asset_key = ? AND version = ? AND status = 'active'
        """, (run["autonomy_organization"], ref["key"], ref["version"])).fetchone()
        if row and row[0] == ref["digest"]:
            return
    raise Conflict("数据定义或依赖已经变化，须在当前工作流重新验证后审批。")


def uses_restricted_output(run, policy):
    protected = {(item.source, item.field) for item in policy}
    mappings = run.get("approved_plan", {}).get("mappings", ())
    if isinstance(mappings, dict):
        return any((item["source"], field) in protected for item in mappings.values()
                   for field in (item["field"], item.get("currency_field")))
    return any((ref["source"], ref["field"]) in protected for mapping in mappings for ref in mapping["inputs"])
