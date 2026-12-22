from types import SimpleNamespace

import pytest

from nexus.autonomy_contracts import Association, AutonomyPlan, AutonomyRequest
from nexus.autonomy_planning import UnderstandingSession
from nexus.autonomy_relationship import DISCOVERY_FIELDS, relation_key
from nexus.business_planning import same_stated_identifier
from test_autonomy09_execution import ref, table


@pytest.mark.parametrize("padding, limited", [(None, False), ("", True), ("populated", True)])
def test_wide_discovery_only_skips_columns_with_no_values(padding, limited):
    noise = {f"a_padding_{index:03}": padding for index in range(DISCOVERY_FIELDS + 3)}
    events = table("events", [{**noise, "z_event": f"E{index}", "z_ticket": f"T{index}",
                               "z_previous": f"T{(index + 1) % 8}"} for index in range(8)])
    registry = table("registry", [{**noise, "z_key": f"T{index}", "z_result": f"Zone {index}"}
                                  for index in range(8)])
    plan = AutonomyPlan(associations=(Association.model_validate(
        {"left": ref("events", "z_ticket"), "right": ref("registry", "z_key")}),))
    request = AutonomyRequest(requirement="Review this frozen relationship.", dataset="wide_review")
    session = UnderstandingSession({"events": events, "registry": registry}, {}, request, {})
    assert len(session.context()["source_profiles"][0]["fields"]) == len(events.fields)
    assert (session.relationships.limited == {"events", "registry"}) is limited
    link, = plan.associations
    result = session.relationships.verify(plan.associations, [link.execution_link()], set())[relation_key(link)]
    assert result["matches"] == 8
    assert result["comparison_limited"] is limited
    if not limited:
        assert result["alternatives"]
        assert any(item["definition"]["left"]["field"] == "z_previous" for item in session.relationships.suggestions())


@pytest.mark.parametrize("task_scope, other_statement, authority, proves", [
    ("本次", "voucher 是每次核验时签发的核验凭证号。", "steward", True),
    ("历史", "voucher 是每次核验时签发的核验凭证号。", "steward", False),
    ("本次", "voucher 是每次核验时签发的财务凭证号。", "steward", False),
    ("本次", "voucher 是每次核验时签发的核验凭证号。", "contributor", False),
    ("本次", "voucher 并不是每次核验时签发的核验凭证号。", "steward", False),
])
def test_common_identifier_wording_requires_independent_scope_and_authority(task_scope, other_statement, authority, proves):
    link = Association.model_validate({"left": ref("events", "ticket"), "right": ref("registry", "voucher")})
    witnessed = "ticket 是本次放行使用的核验凭证号。"
    roles = {"events.ticket": {"full_statement": witnessed}, "registry.voucher": {"full_statement": other_statement}}
    proof = {"authority": "steward", "applicability": "this_source", "audience": "fact"}
    attestations = {f"variable:{key}": {"business": {**proof, "statement": value["full_statement"]}}
                    for key, value in roles.items()}
    attestations["variable:registry.voucher"]["business"]["authority"] = authority
    request = SimpleNamespace(requirement=f"输出业务明细，按{task_scope}核验凭证查档。")
    assert same_stated_identifier(link, request, roles, attestations) is proves
