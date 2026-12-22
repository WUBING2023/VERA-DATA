import json

import pytest

from nexus.contracts import Proposal
from nexus.demo import verify
from nexus.fixtures import PAID_STANDARD
from nexus.model import ModelResult
from nexus.store import Conflict, Store


class FixturePlanner:
    def propose(self, context):
        assert len(context["standards"]) == 2
        assert [profile["record_count"] for profile in context["source_profiles"]] == [12, 3]
        assert all("records" not in profile for profile in context["source_profiles"])
        return ModelResult(Proposal.model_validate({
            "standard_ref": PAID_STANDARD,
            "standard_reason": "The request is limited to paid orders.",
            "objective": "Assemble paid orders with customer tiers.",
            "row_grain": "one row per order",
            "filters": [{"field": "payment_status", "equals": "paid"}],
            "mappings": {
                target: {"source": source, "field": field, "operator": op, "reason": reason}
                for target, source, field, op, reason in (
                    ("order_id", "orders", "order_ref", "copy", "Identical order identifier."),
                    ("payment_status", "orders", "pay_flag", "code_map", "Declared source codebook."),
                    ("amount_cny", "orders", "gross_minor", "minor_to_decimal", "Minor units plus currency."),
                    ("customer_tier", "customer_profiles", "tier", "copy", "Membership level."),
                )
            },
            "join": {"left": {"source": "orders", "field": "billed_customer"},
                     "right": {"source": "customer_profiles", "field": "billing_key"},
                     "cardinality": "many_to_one", "reason": "Same current billing namespace."},
            "questions": [],
        }), {"mode": "fixture", "returned_model": "test-fixture"})


def test_api_flow_and_replay(tmp_path):
    output = tmp_path / "proof"
    result = verify(output, FixturePlanner(), mode="fixture")
    assert result["status"] == "passed"
    assert result["model_calls"] == 1 and result["replay"]["matches"]
    assert json.loads((output / "acceptance.json").read_text(encoding="utf-8"))["mode"] == "fixture"
    assert str(Store(output / "nexus.sqlite").get(result["run_id"])["state"]) == "released"


def test_compare_and_swap_keeps_approval_state(tmp_path):
    store = Store(tmp_path / "state.sqlite")
    created, is_new = store.create("requester", "idempotent-1", {"requirement": "paid"})
    assert is_new
    repeated, is_new = store.create("requester", "idempotent-1", {"requirement": "paid"})
    assert not is_new and repeated["id"] == created["id"]
    approved = store.save({**created, "state": "released"})
    with pytest.raises(Conflict):
        store.save({**repeated, "state": "release_rejected"})
    assert store.get(created["id"]) == approved
