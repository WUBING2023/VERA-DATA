import json

import polars as pl
import pytest
from fastapi.testclient import TestClient

from nexus.ai_review import assess
from nexus.api import Actor, Settings, create_app
from nexus.contracts import AIReviewProposal, Link, Proposal, Source, Standard
from nexus.model import AIReviewResult, ModelResult
from nexus.workbench_demo import EXAMPLES, DemoPlanner, setup_demo


def policy_reviewer(self, context):
    advice = AIReviewProposal(answers=[{"question_id": item["id"], "basis": "quality_policy",
                                        "evidence_ref": "unmatched_relationship", "answer": "未匹配行进入隔离。"}
                                       for item in context["questions"]])
    return AIReviewResult(advice, {"mode": "fixture"})


def start(client, token, example, **options):
    return client.post("/v1/runs", headers={"Authorization": f"Bearer {token}"}, json={
        "requirement": example.requirement, "source_refs": example.sources, "purpose_ref": example.purpose, **options,
    }).raise_for_status().json()


def test_ai_policy_answer_can_prepare_draft_without_expert_or_release(tmp_path, monkeypatch):
    original = DemoPlanner.propose

    def planner(self, context):
        result = original(self, context)
        return ModelResult(result.proposal.model_copy(update={"questions": ["未匹配行如何处置？"]}), result.receipt)

    monkeypatch.setattr(DemoPlanner, "propose", planner)
    monkeypatch.setattr(DemoPlanner, "review", policy_reviewer, raising=False)
    app, tokens = setup_demo(tmp_path)
    with TestClient(app) as client:
        run = start(client, tokens["requester"], EXAMPLES[0], ai_review=True)
        assert run["state"] == "awaiting_release" and "clarifications" not in run
        assert run["ai_reviews"][0]["answers"][0]["status"] == "evidence_backed"
        assert run["review"]["action"] == "ai_evidence_review"
        version = run["version"]
        path = f"/v1/datasets/{version['dataset']}/versions/{version['id']}/artifacts/data"
        assert client.get(path, params={"purpose_ref": run["request"]["purpose_ref"]},
                          headers={"Authorization": f"Bearer {tokens['requester']}"}).status_code == 403


def test_ai_policy_answer_does_not_override_competing_business_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(DemoPlanner, "review", policy_reviewer, raising=False)
    app, tokens = setup_demo(tmp_path)
    with TestClient(app) as client:
        first = start(client, tokens["requester"], EXAMPLES[2])
        assert any(item["kind"] == "association" for item in first["questions"])
        headers = {"Authorization": f"Bearer {tokens['requester']}"}
        path = f"/v1/runs/{first['id']}/ai-review"
        request = {"plan_digest": first["plan_digest"], "revision": first["revision"]}
        reviewed = client.post(path, headers=headers, json=request).raise_for_status().json()
        assert reviewed["state"] == "needs_mapping_review" and "version" not in reviewed
        assert reviewed["ai_reviews"][0]["answers"][0]["status"] == "open"
        assert client.post(path, headers=headers, json=request).status_code == 409


def test_row_coverage_does_not_answer_a_currency_question():
    plan = DemoPlanner().propose({"purpose_ref": EXAMPLES[0].purpose}).proposal
    text = "这些付款的币种和最小单位是什么？"
    plan = plan.model_copy(update={"questions": [text]})
    questions = [{"id": "q-currency", "kind": "model", "text": text}]
    review = AIReviewProposal(answers=[{"question_id": "q-currency", "basis": "quality_policy",
                                       "evidence_ref": "unmatched_relationship", "answer": "默认按本币。"}])
    revised, answers, *_ = assess(plan, review, questions, [], {}, {}, None,
                                  include_close=True, strict_relationships=True)
    assert revised.questions == [text] and answers[0]["status"] == "open"


@pytest.mark.parametrize("columnar", [False, True])
@pytest.mark.parametrize("choose_scoped_candidate", [False, True])
def test_automatic_ai_review_restores_observable_validity_boundary(tmp_path, columnar, choose_scoped_candidate):
    events = [{"event_id": index, "day": "2024-01-02" if index < 19 else "2024-01-10"} for index in range(20)]
    rates = [{"start": "2024-01-01", "end": "2024-01-10", "band": "old"}]

    def source(name, values):
        if columnar:
            path = tmp_path / f"{name}.parquet"
            pl.DataFrame(values).write_parquet(path)
            return Source(id=name, connector="parquet", location=str(path), columnar={})
        path = tmp_path / f"{name}.ndjson"
        path.write_text("".join(json.dumps(row) + "\n" for row in values), encoding="utf-8")
        return Source(id=name, connector="ndjson", location=str(path))

    standard = Standard.model_validate({
        "ref": "tariff@1", "dataset": "tariff", "title": "Tariff", "description": "Rate valid on event day",
        "row_grain": "event", "primary_key": "event_id", "fields": [
            {"id": "event_id", "type": "integer", "semantic": "event-id", "description": "Event identifier"},
            {"id": "band", "type": "text", "semantic": "tariff-band", "description": "Band valid on day"},
        ],
    })
    link = Link.model_validate({"left": {"source": "events", "field": "day"}, "right": {"source": "rates", "field": "start"},
                                "method": "effective", "cardinality": "many_to_one", "reason": "Apply tariff by event date."})
    plan = Proposal.model_validate({"standard_ref": standard.ref, "standard_reason": "Rate per event", "objective": "Apply tariff",
                                    "row_grain": standard.row_grain, "filters": [], "join": link, "questions": [],
                                    "mappings": {target: {"source": table, "field": target, "operator": "copy", "reason": "Copy."}
                                                 for table, target in (("events", "event_id"), ("rates", "band"))}})

    class Planner:
        def propose(self, _context):
            return ModelResult(plan, {"mode": "fixture"})

        def review(self, context):
            assert "expert_clarifications" not in context
            question = next(item for item in context["questions"] if item.get("disallowed_options"))
            option = next(item for item in question["options"] if bool(item["definition"].get("valid_to")) == choose_scoped_candidate)
            reply = AIReviewProposal(answers=[{"question_id": question["id"], "basis": "relationship", "evidence_ref": option["id"],
                                               "answer": "Use the applicable tariff validity period."}])
            return AIReviewResult(reply, {"mode": "fixture"})

    app = create_app(Settings(
        state=tmp_path / "nexus.sqlite", sources=(source("events", events), source("rates", rates)), standards=(standard,),
        actors={"request": Actor("requester", "requester", ("tariff",)), "review": Actor("expert", "reviewer", ("tariff",))},
        default_sources=("events", "rates"), default_purpose="tariff", model=Planner(),
    ))
    with TestClient(app) as client:
        run = client.post("/v1/runs", headers={"Authorization": "Bearer request"},
                          json={"requirement": "Apply tariffs to events"}).raise_for_status().json()
        assert run["ai_reviews"] and not run.get("clarifications")
        if choose_scoped_candidate:
            assert run["state"] == "awaiting_release"
            assert run["approved_plan"]["join"]["valid_to"] == "end"
            assert run["quality"]["accepted"] == 19 and run["quality"]["quarantined"] == 1
            assert run["ai_reviews"][0]["status"] == "draft_prepared"
        else:
            assert run["state"] == "needs_mapping_review" and run["ai_reviews"][0]["status"] == "questions_remain"
            pending = run["join_review"][0]
            reply = client.post(f"/v1/runs/{run['id']}/decisions", headers={"Authorization": "Bearer review"},
                                json={"kind": "mapping", "decision": "approve", "note": "Attempt forced approval.",
                                      "plan_digest": run["plan_digest"], "confirmed_joins": [pending["id"]]})
            assert reply.status_code == 422
