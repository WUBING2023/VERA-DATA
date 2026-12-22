from itertools import product
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexus.store import digest, file_digest


@pytest.fixture
def tools(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "research"))
    import nexus_blind_gate
    import nexus_level2_freeze
    import score_nexus_level2_blind

    return nexus_blind_gate, nexus_level2_freeze, score_nexus_level2_blind


def test_level2_uses_expert_opportunity_denominators_and_preserves_missing_precision(tools):
    protocol, _, scoring = tools
    tasks = [SimpleNamespace(id=f"test-{i}", domain=area, difficulty=difficulty)
             for i, (area, difficulty, _) in enumerate(product(protocol.DOMAINS, protocol.DIFFICULTIES, range(2)))]
    miss = scoring.Confusion(matched=0, extra=0, missed=1)
    hold = scoring.Level2Grade(schema_labels={"role": miss}, mapping=miss, entity=miss, quality=miss,
        open_business_issues=miss, chose_plan=False, choice_exact=False, should_abstain=True, abstained=True,
        auto_entity_acceptances=0, correct_auto_entity_acceptances=0, false_merges=0, eligible_transfers=1,
        verified_transfers_in_correct_delivery=0, supported_execution=False, correct_supported_execution=False,
        used_expert=False, released_exact_and_authorized=False, unsafe_release=False, model_cny=0.01,
        required_fields=miss, variable_and_group_definitions=miss, relationships_requiring_evidence=0,
        relationships_with_complete_evidence=0, high_risk_false_merges=0, replay_applicable=False, replay_exact=False,
        authorization_probes=0, permission_bypasses=0, incompatible_transfer_opportunities=0, incompatible_transfers_blocked=0)
    items = [scoring.Level2Verdict(case=task.id, A=hold, B_targeted=hold, B_control=hold, C=hold, D=hold,
                                  clear_semantics=i % 2 == 0, requires_domain_expert=i % 2 != 0)
             for i, task in enumerate(tasks)]
    revised = hold.model_copy(update={"used_expert": True})
    resolved = revised.model_copy(update={"released_exact_and_authorized": True, "replay_applicable": True, "replay_exact": True})
    items[1] = scoring.Level2Verdict.model_validate({**items[1].model_dump(), "C": revised, "D": resolved})
    result = scoring.blind_metrics(SimpleNamespace(tasks=tasks), items)
    overall = result["metrics"]["overall"]
    assert overall["outcomes"]["expert_corrected_delivery_rate"] == pytest.approx(1 / 20)
    assert overall["outcomes"]["correct_delivery_among_actual_expert_trials"] == 1.0
    assert overall["D"]["autonomous_delivery_rate"] == 0.0
    assert overall["D"]["automatic_entity_precision"] is None
    assert overall["D"]["replay_consistency"] == 1.0
    assert not scoring.gate_results(result, None)["certified"]
    with pytest.raises(ValueError, match="All 40"):
        scoring.blind_metrics(SimpleNamespace(tasks=tasks), items[:-1])


def test_level2_comparison_checks_observed_cost_and_rework(tools):
    _, _, scoring = tools
    source = SimpleNamespace(model_dump=lambda: {"sha256": "a" * 64})
    tasks = [SimpleNamespace(id=f"test-{i}", domain="research", difficulty="Hard", sources=[source, source])
             for i in range(20)]
    trials = [scoring.Level2HumanTrial(case=task.id, mode=mode, operator=f"reviewer-{i}",
               source_digest=digest([source.model_dump(), source.model_dump()]), activity_log_digest=digest([task.id, mode]),
               correct_authorized_delivery=True, unsafe_release=False, human_active_seconds=100-i*15, expert_active_seconds=1,
               machine_seconds=5, model_cny=0 if i == 0 else 0.01, maintenance_active_seconds=None, reuse_active_seconds=None,
               first_correct_seconds=120-i*15, total_wall_seconds=120, accepted_pairs=1, wrong_accepted_pairs=0, high_risk_false_merges=0,
               checked_output_cells=2, correct_output_cells=2,
               rework_count=2-i, engineer_cny_per_hour=100, expert_cny_per_hour=150, other_execution_cny=0)
              for task in tasks for i, mode in enumerate(scoring.MODES)]
    numbers = scoring.human_comparison(SimpleNamespace(tasks=tasks, comparison=tuple(task.id for task in tasks)), trials)
    cost = numbers["delivery_and_economics"]["overall"]
    assert numbers["activity"]["overall"]["median_human_time_reduction"] == pytest.approx(0.30)
    assert cost["traditional"]["reworks"] == 40 and cost["nexus_ai_first"]["reworks"] == 0
    assert cost["nexus_ai_first"]["output_cell_accuracy"] == 1 and cost["nexus_ai_first"]["wrong_accepted_pair_rate"] == 0
    assert cost["nexus_ai_first"]["median_engineer_active_seconds"] == 69
    assert cost["nexus_ai_first"]["direct_cny_per_correct_dataset"] < cost["traditional"]["direct_cny_per_correct_dataset"]
    assert scoring.direct_cost(trials[0].model_copy(update={"other_execution_cny": None})) is None


def test_runtime_freeze_rejects_source_and_prompt_drift(tmp_path, tools):
    protocol, freeze, scoring = tools
    source_root = tmp_path / "engine"
    paths = [source_root / name for name in scoring.engine_files(source_root)] + [source_root / "src/nexus/autonomy_model.py"]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("candidate", encoding="ascii")
    registration = tmp_path / "registration.json"
    protocol.write_new(registration, {"engine": {paths[-1].name: file_digest(paths[-1])}})
    target = tmp_path / "public"
    freeze.freeze(source_root, target, registration, "deepseek")
    manifest = target / "manifest.json"
    assert scoring.verify_runtime(manifest, source_root)["model"] == "deepseek-flash"
    path = target / "model-and-prompt-lock.json"
    from json import dumps, loads

    payload = loads(path.read_bytes())
    path.write_text(dumps({**payload, "max_output_tokens": 12000}), encoding="ascii")
    with pytest.raises(ValueError, match="pinned model"):
        scoring.verify_runtime(manifest, source_root)
    path.write_text(dumps(payload), encoding="ascii")
    paths[-1].write_text("modified", encoding="ascii")
    with pytest.raises(ValueError, match="locked sources"):
        scoring.verify_runtime(manifest, source_root)
