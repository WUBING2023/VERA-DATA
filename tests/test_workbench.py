from fastapi.testclient import TestClient

from nexus.contracts import Proposal
from nexus.governance import joins_needing_review
from nexus.model import ModelResult
from nexus.workbench_demo import EXAMPLES, DemoPlanner, setup_demo


def test_high_coverage_candidate_still_requires_expert_if_a_close_alternative_exists():
    proposal = DemoPlanner().propose({"purpose_ref": "hospital-analysis"}).proposal
    link = proposal.join
    left = link.left.model_dump()
    right = link.right.model_dump()
    evidence = [
        {
            "id": f"{left['source']}.{left['field']}->{right['source']}.{key}",
            "left": left,
            "right": {**right, "field": key},
            "namespace_matches": None,
            "right_duplicate_keys": 0,
            "types_match": True,
            "matches": matches,
            "left_records": 168,
        }
        for key, matches in ((right["field"], 168), ("unit_current", 160))
    ]
    assert not joins_needing_review(proposal, evidence)
    review = joins_needing_review(proposal, evidence, include_close=True)
    assert review[0]["id"] == evidence[0]["id"] and review[0]["alternatives"] == [evidence[1]["id"]]


def test_expert_reply_is_role_bound_revision_bound_and_cannot_authorize_release(tmp_path, monkeypatch):
    propose = DemoPlanner.propose

    def decorated_grain(planner, context):
        outcome = propose(planner, context)
        wording = outcome.proposal.row_grain + "（已核对主键）"
        return ModelResult(outcome.proposal.model_copy(update={"row_grain": wording}), outcome.receipt)

    monkeypatch.setattr(DemoPlanner, "propose", decorated_grain)
    app, tokens = setup_demo(tmp_path)
    demo = next(item for item in EXAMPLES if item.id == "hospital")
    roles = {role: {"Authorization": f"Bearer {token}"} for role, token in tokens.items()}
    with TestClient(app) as api:
        assert api.get("/workspace").is_success
        assert api.get("/workspace/assets/explorer.js").is_success
        created = api.post("/v1/runs", headers=roles["requester"], json={
            "requirement": demo.requirement, "source_refs": demo.sources, "purpose_ref": demo.purpose,
        }).raise_for_status().json()
        assert created["model_proposal"]["row_grain"] == demo.standard().row_grain
        assert created["raw_model_proposal"]["row_grain"].endswith("（已核对主键）")
        path = "/v1/runs/" + created["id"]
        question = created["questions"][0]
        expected = next(item for item in question["options"] if item["right"]["field"] == demo.lookup_key)
        assert created["ai_reviews"]
        unconfirmed = {"kind": "mapping", "decision": "approve", "plan_digest": created["plan_digest"],
                       "note": "请复核数据。"}
        assert api.post(path + "/decisions", headers=roles["reviewer"], json=unconfirmed).status_code == 422
        reply = {"question_id": question["id"], "answer": "主数据目录已确认这是当前的科室键。", "candidate": expected["id"]}
        body = {"plan_digest": created["plan_digest"], "revision": created["revision"], "answers": [reply]}
        assert api.post(path + "/clarifications", headers=roles["requester"], json=body).status_code == 403
        invalid = {**body, "answers": [{**reply, "candidate": "unregistered-key"}]}
        assert api.post(path + "/clarifications", headers=roles["reviewer"], json=invalid).status_code == 422
        revised = api.post(path + "/clarifications", headers=roles["reviewer"], json=body).raise_for_status().json()
        plan = Proposal.model_validate(revised["model_proposal"])
        assert plan.join.right.field == demo.lookup_key and not revised["questions"]
        assert revised["inputs"] == created["inputs"] and revised["plan_digest"] != created["plan_digest"]
        assert revised["clarifications"][0]["answers"][0]["candidate"]["id"] == expected["id"]
        assert api.post(path + "/clarifications", headers=roles["reviewer"], json=body).status_code == 409

        approved = {"kind": "mapping", "decision": "approve", "plan_digest": revised["plan_digest"], "note": "业务复核"}
        confirmed = api.post(path + "/decisions", headers=roles["reviewer"], json=approved).raise_for_status().json()
        assert confirmed["review"]["confirmed_joins"] == [expected["id"]]
        assert confirmed["state"] == "awaiting_release"
        version = confirmed["version"]
        url = f"/v1/datasets/{demo.id}/versions/{version['id']}/artifacts/data"
        mining = url.removesuffix("/artifacts/data") + "/analysis"
        analysis = {"method": "concentration", "purpose_ref": demo.purpose, "group_field": "group_name", "value_field": "quantity"}
        assert api.get(url, headers=roles["requester"], params={"purpose_ref": demo.purpose}).status_code == 403
        assert api.post(mining, headers=roles["requester"], json=analysis).status_code == 403
        release = {"kind": "release", "decision": "approve", "version": version["id"],
                   "content_digest": version["content_digest"], "purpose_ref": demo.purpose, "note": "批准交付"}
        assert api.post(path + "/decisions", headers=roles["reviewer"], json=release).status_code == 403
        assert api.post(path + "/decisions", headers=roles["approver"], json=release).raise_for_status().json()["state"] == "released"
        assert len(api.get(url, headers=roles["requester"], params={"purpose_ref": demo.purpose}).raise_for_status().json()) == 90
        assert api.post(mining, headers=roles["reviewer"], json=analysis).status_code == 403
        assert api.post(mining, headers=roles["requester"], json={**analysis, "purpose_ref": "transit-analysis"}).status_code == 403
        assert api.post(mining, headers=roles["requester"], json={**analysis, "value_field": "group_name"}).status_code == 422
        first = api.post(mining, headers=roles["requester"], json=analysis).raise_for_status()
        assert first.headers["cache-control"] == "private, no-store"
        assert first.json()["source"]["content_digest"] == version["content_digest"]
        assert first.json()["result"]["input_rows"] == 90
        again = api.post(mining, headers=roles["requester"], json=analysis).raise_for_status().json()
        assert again == first.json()
        audits = api.get(path + "/audit", headers=roles["approver"]).raise_for_status().json()
        assert any(item["action"] == "analysis_read" and item.get("analysis_digest") == again["analysis_digest"] for item in audits)
        assert api.get(url, headers=roles["requester"], params={"purpose_ref": "transit-analysis"}).status_code == 403
