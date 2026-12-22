import json

import polars as pl
import pytest
from fastapi.testclient import TestClient

from nexus.api import Actor, Settings, confirmed_relationships, create_app
from nexus.clarifications import questions_for
from nexus.contracts import AIReviewProposal, Link, Proposal, Source, Standard
from nexus.model import AIReviewResult, ModelResult
from nexus.relationships import relationship_id
from nexus.store import digest


def exact(left, key, right, other):
    return Link.model_validate({"left": {"source": left, "field": key}, "right": {"source": right, "field": other},
                                "cardinality": "many_to_one", "reason": "Fixture relationship"})


@pytest.mark.parametrize("columnar", [False, True])
def test_downstream_candidates_are_measured_on_rows_reached_by_the_plan(tmp_path, columnar):
    events = [{"event_id": n + 1, "contract_ref": f"ORDER-{n:03d}"} for n in range(12)]
    contracts = [{"contract_key": f"ORDER-{n:03d}", "payment_ref": f"CUSTOMER-{n:03d}" if n < 12 else None,
                  "carrier_ref": f"PARTNER-{(n + 1) % 100:03d}"} for n in range(100)]
    parties = [{"customer_key": f"CUSTOMER-{n:03d}", "alternate_key": f"PARTNER-{n:03d}",
                "label": f"Customer {n}"} for n in range(100)]

    def source(name, values):
        if columnar:
            path = tmp_path / f"{name}.parquet"
            pl.DataFrame(values).write_parquet(path)
            return Source(id=name, connector="parquet", location=str(path), columnar={})
        path = tmp_path / f"{name}.ndjson"
        path.write_text("".join(json.dumps(row) + "\n" for row in values), encoding="utf-8")
        return Source(id=name, connector="ndjson", location=str(path))

    standard = Standard.model_validate({
        "ref": "payees@1", "dataset": "payees", "title": "Payment parties", "description": "Payment party for the order",
        "row_grain": "event", "primary_key": "event_id", "fields": [
            {"id": "event_id", "type": "integer", "semantic": "event-id", "description": "Event identifier"},
            {"id": "label", "type": "text", "semantic": "payee-name", "description": "Name of the payment party"},
        ],
    })
    incoming = exact("events", "contract_ref", "contracts", "contract_key")
    wrong = exact("contracts", "carrier_ref", "parties", "alternate_key")
    correct = exact("contracts", "payment_ref", "parties", "customer_key")
    plan = Proposal.model_validate({"standard_ref": standard.ref, "standard_reason": "Payment parties", "objective": "Find payees",
                                    "row_grain": standard.row_grain, "filters": [], "join": incoming, "extra_joins": [wrong],
                                    "questions": [], "mappings": {
                                        "event_id": {"source": "events", "field": "event_id", "operator": "copy", "reason": "Copy"},
                                        "label": {"source": "parties", "field": "label", "operator": "copy", "reason": "Copy"},
                                    }})

    class Planner:
        def propose(self, context):
            if context.get("expert_clarifications"):
                assert context["expert_clarifications"][0]["selected_candidate"] == relationship_id(correct)
                return ModelResult(plan.model_copy(update={"extra_joins": [correct]}), {"mode": "fixture"})
            return ModelResult(plan, {"mode": "fixture"})

        def review(self, context):
            assert not context.get("expert_clarifications")
            return AIReviewResult(AIReviewProposal(answers=[]), {"mode": "fixture"})

    sources = tuple(source(name, rows) for name, rows in (("events", events), ("contracts", contracts), ("parties", parties)))
    actors = {token: Actor(token, role, ("test",)) for token, role in
              (("owner", "requester"), ("expert", "reviewer"), ("approver", "approver"))}
    auth = {token: {"Authorization": f"Bearer {token}"} for token in actors}
    app = create_app(Settings(tmp_path / "nexus.sqlite", sources, (standard,), actors, tuple(item.id for item in sources),
                              "test", Planner()))
    with TestClient(app) as client:
        run = client.post("/v1/runs", headers=auth["owner"], json={"requirement": "Find payment parties"}).raise_for_status().json()
        route = f"/v1/runs/{run['id']}"
        body = {"kind": "mapping", "decision": "approve", "note": "Test approval", "plan_digest": run["plan_digest"]}
        mapping = client.post(route + "/decisions", headers=auth["expert"], json=body)
        assert mapping.status_code == 422, f"Global overlap discarded the only candidate covering the reachable payees: {mapping.status_code}"
        assert run["ai_reviews"][0]["status"] == "questions_remain"
        question = next(item for item in run["questions"] if item["kind"] == "association")
        options = {option["id"]: option for option in question["options"]}
        assert set(options) == {relationship_id(wrong), relationship_id(correct)}
        option = options[relationship_id(correct)]
        assert (option["matches"], option["left_records"], option["reachable_matches"], option["reachable_records"]) == (12, 100, 12, 12)
        revised = client.post(route + "/clarifications", headers=auth["expert"], json={
            "plan_digest": run["plan_digest"], "revision": run["revision"], "answers": [{
                "question_id": question["id"], "candidate": relationship_id(correct),
                "answer": "Payment references identify customers. Carrier references identify a different party.",
            }],
        }).raise_for_status().json()
        assert not revised["issues"] and not revised["questions"]
        confirmed = relationship_id(correct)
        assert confirmed_relationships(revised) == {confirmed}
        changed_scope = digest(["events.contract_ref->contracts.alternate_contract_key"])
        changed = {**revised, "join_evidence": [{**item, "reachable_scope": changed_scope} if item["id"] == confirmed
                                               else item for item in revised["join_evidence"]]}
        assert not confirmed_relationships(changed)
        assert any(item["kind"] == "association" for item in questions_for(changed))
        body["plan_digest"] = revised["plan_digest"]
        version = client.post(route + "/decisions", headers=auth["expert"], json=body).raise_for_status().json()["version"]
        client.post(route + "/decisions", headers=auth["approver"], json={"kind": "release", "decision": "approve",
                    "version": version["id"], "content_digest": version["content_digest"], "purpose_ref": "test",
                    "note": "Release checked test data"}).raise_for_status()
        result = client.get(f"/v1/datasets/payees/versions/{version['id']}/artifacts/data", headers=auth["owner"],
                            params={"purpose_ref": "test"}).raise_for_status().json()
        assert result == [{"event_id": n + 1, "label": f"Customer {n}"} for n in range(12)]
        replay = client.post(route + "/replay", headers=auth["owner"]).raise_for_status().json()
        assert replay["matches"] and replay["model_calls"] == 0
