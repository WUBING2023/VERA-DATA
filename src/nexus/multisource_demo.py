"""Verify Nexus 0.2 with PostgreSQL, CSV, HTTP/JSON, Parquet and WhiteRabbit."""

import argparse
import csv
import json
import secrets
import tempfile
from pathlib import Path

import httpx

from .api import Actor, Settings, create_app
from .contracts import Proposal
from .demo import CountedPlanner, http_service, verified_response
from .fixtures import serve_json
from .governance import joins_needing_review
from .model import ChatModel
from .profiling import WhiteRabbitProfiler
from .source_demo import (
    DATASET, PURPOSE, REQUIREMENT, STANDARD, TRACKING, postgres_fixture, raw_sources, target_standards,
)
from .store import digest


def reference_plan() -> Proposal:
    """Evaluation reference. It is written separately and never given to the planner."""
    fields = {
        "ticket_id": ("shipments", "ticket", "copy", None),
        "dispatch_state": ("shipments", "dispatch_status", "copy", None),
        "freight_cny": ("shipments", "fee_fen", "minor_to_decimal", "iso"),
        "hub_region": ("hubs", "zone", "copy", None),
        "carrier": ("carriers", "carrier_name", "copy", None),
        "delivery_state": ("tracking", "delivery__state", "copy", None),
    }
    links = [
        ("shipments", "hub_ref", "hubs", "tag_a", "合成验收预存的当前站点键。"),
        ("shipments", "trace", "tracking", "packet__trace", "包裹追踪标识一一对应。"),
        ("tracking", "carrier__code", "carriers", "carrier_id", "承运商标识连接名称目录。"),
    ]

    def ref(part):
        left, key, right, target, reason = part
        return {"left": {"source": left, "field": key}, "right": {"source": right, "field": target},
                "cardinality": "many_to_one", "reason": reason}

    return Proposal.model_validate({
        "standard_ref": STANDARD, "standard_reason": "需求限定已发运且按票对账。",
        "objective": "仅已发运维修件的单票运费与追踪信息。",
        "row_grain": "one row per shipment ticket",
        "filters": [{"field": "dispatch_state", "equals": "dispatched"}],
        "mappings": {key: {"source": source, "field": field, "operator": op, "currency_field": currency,
                            "reason": "合成样例验收参考映射。"}
                     for key, (source, field, op, currency) in fields.items()},
        "join": ref(links[0]), "extra_joins": [ref(part) for part in links[1:]], "questions": [],
    })


def expected_rows() -> list[dict]:
    return [
        dict(ticket_id=ticket, dispatch_state="dispatched", freight_cny=fee, hub_region=region,
             carrier=carrier, delivery_state=delivery)
        for ticket, fee, region, carrier, delivery in (
            ("D201", "9.90", "北区", "青岚快运", "delivered"),
            ("D202", "22.41", "南区", "松桥物流", "in_transit"),
            ("D203", "5.00", "东区", "新港货运", "delivered"),
            ("D204", "2.20", "北区", "青岚快运", "returned"),
        )
    ]


def write_json(path: Path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def edge_id(link: dict) -> str:
    left, right = link["left"], link["right"]
    return f"{left['source']}.{left['field']}->{right['source']}.{right['field']}"


def edge_set(proposal: dict) -> set[str]:
    return {edge_id(link) for link in [proposal["join"], *proposal.get("extra_joins", [])] if link}


def reviewed_proposal(original: dict, reference: dict) -> tuple[dict, dict]:
    keys = ("source", "field", "operator", "currency_field")
    matched, corrected = [], []
    mappings = {}
    for target, expected in reference["mappings"].items():
        actual = original["mappings"].get(target) or {}
        if all(actual.get(key) == expected.get(key) for key in keys):
            matched.append(target)
            mappings[target] = actual
        else:
            corrected.append(target)
            mappings[target] = expected
    proposed, expected = edge_set(original), edge_set(reference)
    same_links = proposed == expected
    # Preserve the rationale on every matching candidate.
    if same_links:
        joins = [original["join"], *original["extra_joins"]]
    else:
        by_id = {edge_id(link): link for link in [original["join"], *original["extra_joins"]] if link}
        joins = [by_id.get(edge_id(link), link) for link in [reference["join"], *reference["extra_joins"]]]
    output = {
        **original, "standard_ref": reference["standard_ref"],
        "row_grain": reference["row_grain"], "filters": reference["filters"], "mappings": mappings,
        "join": joins[0], "extra_joins": joins[1:], "questions": [],
    }
    if original["standard_ref"] != reference["standard_ref"]:
        output["standard_reason"] = reference["standard_reason"]
    changes = {
        "standard_selected_by_model": original["standard_ref"] == reference["standard_ref"],
        "row_grain_selected_by_model": original["row_grain"] == reference["row_grain"],
        "filter_selected_by_model": original["filters"] == reference["filters"],
        "field_mappings_matching_reference": matched, "field_mappings_corrected_in_review": corrected,
        "join_keys_matching_reference": sorted(proposed & expected),
        "proposed_other_join_keys": sorted(proposed - expected), "joins_replaced_in_review": sorted(expected - proposed),
        "model_questions": original["questions"],
    }
    return output, changes


def verify(
    output: Path, pg_bin: Path, white_rabbit: Path, planner, mode: str, *, pg_scratch: Path | None = None,
) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    reference = reference_plan().model_dump(mode="json")
    gold = {"plan": reference, "rows": expected_rows()}
    write_json(output / "evaluation-reference.json", gold)
    planner = CountedPlanner(planner)
    tokens = {role: secrets.token_urlsafe(24) for role in ("requester", "reviewer", "approver", "outsider")}
    requester, reviewer, approver, outsider = ({"Authorization": "Bearer " + value} for value in tokens.values())
    actors = dict(zip(tokens.values(), (
        Actor("freight-analyst", "requester", (PURPOSE, "other-purpose")),
        Actor("mapping-reviewer", "reviewer"), Actor("dataset-approver", "approver"),
        Actor("other-user", "requester", (PURPOSE,)),
    ), strict=True))
    scratch = output / ".scratch"
    pg_workspace = pg_scratch or Path(tempfile.gettempdir()) / "nexus-pg-work"
    with postgres_fixture(pg_bin, pg_workspace) as (dsn, pg_version, stop_pg), serve_json(TRACKING, "/events") as (tracking_url, stop_http):
        sources = raw_sources(output, dsn, tracking_url)
        assert all(not source.fields for source in sources)
        config = Settings(
            state=output / "nexus.sqlite", sources=sources, standards=target_standards(), actors=actors,
            default_sources=tuple(source.id for source in sources), default_purpose=PURPOSE, model=planner,
            profiler=WhiteRabbitProfiler(white_rabbit, scratch), sample_values=True,
        )
        with http_service(create_app(config)) as url, httpx.Client(base_url=url, trust_env=False, timeout=155) as client:
            created = verified_response(client.post("/v1/runs", headers={**requester, "Idempotency-Key": "repair-v02"},
                                                     json={"requirement": REQUIREMENT}), 201)
            if created["state"] == "failed":
                raise RuntimeError(created["error"])
            assert created["state"] == "needs_mapping_review" and created["model"]["mode"] == mode
            assert planner.calls == 1 and created["profiling"]["sources"] == 4
            assert all(field["semantic"] is None and field["namespace"] is None
                       for profile in created["profiles"] for field in profile["fields"].values())
            assert all("whiterabbit" in field for profile in created["profiles"] for field in profile["fields"].values())
            write_json(output / "initial-proposal.json", created)

            proposal, changes = reviewed_proposal(created["model_proposal"], reference)
            needs_review = joins_needing_review(Proposal.model_validate(proposal), created["join_evidence"])
            assert [item["id"] for item in needs_review] == ["shipments.hub_ref->hubs.tag_a"], needs_review
            candidate_keys = [item for item in created["join_evidence"] if item["left"]["source"] == "shipments"
                              and item["right"]["source"] == "hubs" and item["left"]["field"] == "hub_ref"]
            assert {item["matches"] for item in candidate_keys} == {10}
            assert {item["right"]["field"] for item in candidate_keys} == {"tag_a", "tag_b"}
            changes["specifically_requiring_business_confirmation"] = needs_review
            changes["joins_validated_without_separate_key_confirmation"] = sorted(
                set(changes["join_keys_matching_reference"]) - {item["id"] for item in needs_review}
            )

            path = f"/v1/runs/{created['id']}"
            mapping = {
                "kind": "mapping", "decision": "approve", "plan_digest": created["plan_digest"],
                "note": "合成验收依据独立真值模拟业务方确认 tag_a 是当前站点键。"
                        "核对单票粒度、已发运条件、人民币分与元、签收值域和各列来源。"
                        "重复、冲突、缺失关联、负金额与非人民币按预先登记质检规则处置。",
                "replacement": proposal,
            }
            blocked = verified_response(client.post(path + "/decisions", headers=reviewer, json=mapping), 422)
            assert any("competing_key" in problem for problem in blocked["detail"]["issues"])
            mapping["confirmed_joins"] = [item["id"] for item in needs_review]
            processed = verified_response(client.post(path + "/decisions", headers=reviewer, json=mapping))
            assert processed["state"] == "awaiting_release", processed.get("quality")
            check = processed["quality"]
            assert [check[key] for key in ("source_records", "accepted", "filtered", "quarantined",
                                          "duplicates_removed")] == [11, 4, 1, 5, 1]

            prefix = f"/v1/datasets/{DATASET}/versions/{processed['version']['id']}/artifacts/"
            purpose = {"purpose_ref": PURPOSE}
            assert client.get(prefix + "data", headers=requester, params=purpose).status_code == 403
            stop_http()
            stop_pg()
            replay = verified_response(client.post(path + "/replay", headers=requester))
            assert replay["matches"] and replay["model_calls"] == 0 and planner.calls == 1
            release = {"kind": "release", "decision": "approve", "version": processed["version"]["id"],
                       "content_digest": processed["version"]["content_digest"], "purpose_ref": PURPOSE,
                       "note": "批准这个合成数据版本用于维修件运费对账验收。"}
            assert client.post(path + "/decisions", headers=reviewer, json=release).status_code == 403
            released = verified_response(client.post(path + "/decisions", headers=approver, json=release))
            assert released["state"] == "released"
            assert client.get(prefix + "data", headers=outsider, params=purpose).status_code == 403
            assert client.get(prefix + "data", headers=requester,
                              params={"purpose_ref": "other-purpose"}).status_code == 403
            bundle = {kind: verified_response(client.get(prefix + kind, params=purpose, headers=requester))
                      for kind in ("data", "dictionary", "quality", "lineage", "manifest")}
            assert bundle["data"] == gold["rows"], bundle["data"]
            assert all(len(row["inputs"]) == 4 for row in bundle["lineage"]["rows"])
            assert digest({key: value for key, value in bundle.items() if key != "manifest"}) == replay["content_digest"]
            audit = verified_response(client.get(path + "/audit", headers=approver))

    result = {
        "mode": mode, "status": "passed", "run_id": created["id"], "requirement": REQUIREMENT,
        "evaluation_reference_sha256": digest(gold), "source_annotations_provided": False,
        "model": created["model"], "model_calls": planner.calls,
        "postgresql": {"server_version": pg_version, "read_only_connection": True},
        "profiling": created["profiling"], "connectors": [source.connector for source in sources],
        "inputs": created["inputs"], "review_evidence": candidate_keys, "assessment": changes,
        "quality": check, "replay": {**replay, "postgresql_stopped": True, "http_source_stopped": True},
        "release": released["release"], "version": released["version"],
    }
    for key, value in {**bundle, "run": released, "audit": audit, "acceptance": result,
                       "profiles": created["profiles"]}.items():
        write_json(output / f"{key}.json", value)
    with (output / "dataset.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, [item["id"] for item in bundle["dictionary"]["fields"]])
        writer.writeheader()
        writer.writerows(bundle["data"])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--pg-scratch", type=Path)
    parser.add_argument("--whiterabbit-home", type=Path, required=True)
    args = parser.parse_args()
    report = verify(args.output, args.pg_bin, args.whiterabbit_home, ChatModel.from_env(), mode="live",
                    pg_scratch=args.pg_scratch)
    print(json.dumps({key: report[key] for key in ("status", "run_id", "model", "profiling", "assessment", "quality")},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
