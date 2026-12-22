import pytest
from fastapi.testclient import TestClient

from nexus.api import create_app
from nexus.store import Store
from test_business_projection_repair import answer_cards
from test_business_review import CandidateFixture, deployment, start


class DuplicateInterpretationFixture(CandidateFixture):
    def __init__(self, dispute_after_reply):
        super().__init__()
        self.dispute_after_reply = dispute_after_reply

    def complete(self, context, prompt, schema_key, contract, *, max_tokens):
        draft, receipt = super().complete(context, prompt, schema_key, contract, max_tokens=max_tokens)
        if self.dispute_after_reply or not context.get("source_replies"):
            conflicting = draft.fields[1].model_copy(update={"semantic": "different_identifier"})
            draft = draft.model_copy(update={"fields": (*draft.fields, conflicting)})
        return draft, receipt


@pytest.mark.parametrize("dispute_after_reply", [False, True])
def test_initial_field_conflicts_preserve_a_valid_plan_but_do_not_count_as_facts(tmp_path, dispute_after_reply):
    settings = deployment(tmp_path, DuplicateInterpretationFixture(dispute_after_reply), csv=False)
    with TestClient(create_app(settings)) as client:
        first = start(client)
        before = Store(settings.state).get(first["id"])
        assert first["state"] == "needs_definition_review" and "version" not in first
        assert "variable:receipts.scan_ticket" not in before["optimization"]["accepted"]
        assert before["active_plan"]["associations"]
        assert before["optimization"]["business_review"]["rounds"][0]["discarded_field_interpretations"] == [
            {"code": "conflicting_model_interpretations", "field": "receipts.scan_ticket"}]
        assert "bundle" not in before
        outcome = answer_cards(client, first)
        if dispute_after_reply:
            assert outcome["state"] == "needs_mapping_review" and "version" not in outcome
            held = Store(settings.state).get(first["id"])
            assert any(item["reason"] == "conflicting_model_interpretations" for item in held["pending"])
        else:
            assert outcome["state"] == "awaiting_release"
