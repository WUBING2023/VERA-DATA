"""Score the Level 2 acceptance metrics from an independent signed adjudication."""

import argparse
import json
from pathlib import Path
from statistics import median

from pydantic import StrictBool, model_validator

from nexus.store import digest, file_digest
from nexus_blind_gate import Count, admit, signed_bytes, stage_chain, write_new
from score_nexus_blind import (MODES, Confusion, Duration, Grade, HumanTrial, Verdict, blind_summary, compare, confusion,
                               grade_summary, rate, stratify)


LIMITS = {
    "schema_macro_f1": 0.90, "mapping_f1": 0.90, "required_fields_recall": 0.95, "definition_completeness": 0.90,
    "automatic_entity_precision": 0.99, "entity_recall": 0.90, "association_evidence_completeness": 1.0,
    "quality_precision": 0.95, "quality_recall": 0.90, "supported_execution_accuracy": 1.0, "replay_consistency": 1.0,
    "autonomous_delivery_rate": 0.60, "clear_semantic_autonomous_rate": 0.80, "expert_issue_recall": 0.95,
    "expert_corrected_delivery_rate": 0.90, "effective_knowledge_reuse_rate": 0.90, "human_active_time_reduction": 0.25,
}


class Level2Grade(Grade):
    required_fields: Confusion
    variable_and_group_definitions: Confusion
    relationships_requiring_evidence: Count
    relationships_with_complete_evidence: Count
    high_risk_false_merges: Count
    replay_applicable: StrictBool
    replay_exact: StrictBool
    authorization_probes: Count
    permission_bypasses: Count
    incompatible_transfer_opportunities: Count
    incompatible_transfers_blocked: Count

    @model_validator(mode="after")
    def validate_additional_denominators(self):
        if (self.relationships_with_complete_evidence > self.relationships_requiring_evidence
                or self.high_risk_false_merges > self.false_merges
                or (self.replay_exact and not self.replay_applicable)
                or self.permission_bypasses > self.authorization_probes
                or self.incompatible_transfers_blocked > self.incompatible_transfer_opportunities):
            raise ValueError("Inconsistent Level 2 adjudication counts.")
        return self


class Level2Verdict(Verdict):
    A: Level2Grade
    B_targeted: Level2Grade
    B_control: Level2Grade
    C: Level2Grade
    D: Level2Grade
    clear_semantics: StrictBool
    requires_domain_expert: StrictBool

    @model_validator(mode="after")
    def validate_release_tests(self):
        if any(grade.replay_applicable for grade in (self.A, self.B_targeted, self.B_control, self.C)):
            raise ValueError("Replay is measured at deterministic execution stage D.")
        if self.D.released_exact_and_authorized and not self.D.replay_applicable:
            raise ValueError("Every exact authorized delivery needs a replay benchmark outcome.")
        return self


class Level2HumanTrial(HumanTrial):
    first_correct_seconds: Duration | None
    total_wall_seconds: Duration
    accepted_pairs: Count
    wrong_accepted_pairs: Count
    high_risk_false_merges: Count
    checked_output_cells: Count
    correct_output_cells: Count
    rework_count: Count
    engineer_cny_per_hour: Duration | None
    expert_cny_per_hour: Duration | None
    other_execution_cny: Duration | None

    @model_validator(mode="after")
    def validate_times(self):
        if (self.correct_authorized_delivery != (self.first_correct_seconds is not None)
                or (self.first_correct_seconds is not None and self.first_correct_seconds > self.total_wall_seconds)
                or self.high_risk_false_merges > self.wrong_accepted_pairs or self.wrong_accepted_pairs > self.accepted_pairs
                or self.correct_output_cells > self.checked_output_cells
                or (self.correct_authorized_delivery and self.checked_output_cells != self.correct_output_cells)):
            raise ValueError("Inconsistent trial timing or alignment outcomes.")
        return self


def scoring_spec():
    return {"protocol": "nexus-level2", "limits_inclusive": LIMITS,
            "zero_tolerance": ["high_risk_false_merges", "permission_bypasses"],
            "blind_verdict_schema_sha256": digest(Level2Verdict.model_json_schema()),
            "human_trial_schema_sha256": digest(Level2HumanTrial.model_json_schema()),
            "independent_units": {"blind": 40, "paired_comparison": 20},
            "comparative_cost_basis": "Observed direct execution costs per correct dataset.",
            "expectation": "Missing denominators and missing operating costs never satisfy a threshold."}


def details(grades):
    stats = grade_summary(grades)
    keys = ("relationships_requiring_evidence", "relationships_with_complete_evidence", "high_risk_false_merges",
            "replay_applicable", "replay_exact", "authorization_probes", "permission_bypasses",
            "incompatible_transfer_opportunities", "incompatible_transfers_blocked")
    stats["counts"].update({key: sum(getattr(grade, key) for grade in grades) for key in keys})
    totals = stats["counts"]
    definitions = confusion(grade.variable_and_group_definitions for grade in grades)
    return {**stats, "required_fields": confusion(grade.required_fields for grade in grades),
            "variable_and_group_definitions": definitions, "definition_completeness": definitions["recall"],
            "automatic_entity_acceptance_task_coverage": rate(sum(grade.auto_entity_acceptances > 0 for grade in grades), len(grades)),
            "association_evidence_completeness": rate(totals["relationships_with_complete_evidence"], totals["relationships_requiring_evidence"]),
            "replay_consistency": rate(totals["replay_exact"], totals["replay_applicable"]),
            "incompatible_transfer_block_rate": rate(totals["incompatible_transfers_blocked"], totals["incompatible_transfer_opportunities"])}


def blind_metrics(manifest, entries):
    old = blind_summary(manifest, entries)
    by_case = {entry.case: entry for entry in entries}

    def summarize(tasks):
        rows = [by_case[task.id] for task in tasks]
        stages = {stage: details([getattr(row, stage) for row in rows]) for stage in ("A", "B_targeted", "B_control", "C", "D")}
        clear = [row.D for row in rows if row.clear_semantics]
        needs_specialist = [row.D for row in rows if row.requires_domain_expert]
        used_specialist = [row.D for row in rows if row.D.used_expert]
        outcomes = {
            "clear_semantic_trials": len(clear), "requires_expert_trials": len(needs_specialist),
            "clear_semantic_autonomous_rate": rate(sum(grade.released_exact_and_authorized and not grade.used_expert for grade in clear), len(clear)),
            "expert_corrected_delivery_rate": rate(sum(grade.released_exact_and_authorized and grade.used_expert for grade in needs_specialist),
                                                    len(needs_specialist)),
            "correct_delivery_among_actual_expert_trials": rate(sum(grade.released_exact_and_authorized for grade in used_specialist), len(used_specialist)),
            "undelivered_or_inexact": sum(not row.D.released_exact_and_authorized for row in rows),
        }
        return {**stages, "outcomes": outcomes}

    return {"metrics": stratify(manifest.tasks, summarize), "paired_review_transitions": {
        "overall": old["overall"]["review_transitions"], "by_cell": {
            name: values["review_transitions"] for name, values in old["by_cell"].items()}}}


def direct_cost(trial):
    if None in (trial.engineer_cny_per_hour, trial.expert_cny_per_hour, trial.other_execution_cny):
        return None
    engineer_time = trial.human_active_seconds - trial.expert_active_seconds
    return (trial.model_cny + trial.other_execution_cny
            + (engineer_time * trial.engineer_cny_per_hour + trial.expert_active_seconds * trial.expert_cny_per_hour) / 3600)


def human_comparison(manifest, trials):
    measurements = compare(manifest, trials)
    selected = [task for task in manifest.tasks if task.id in manifest.comparison]
    by_trial = {(trial.case, trial.mode): trial for trial in trials}

    def summarize(tasks):
        stats = {}
        for mode in MODES:
            rows = [by_trial[(task.id, mode)] for task in tasks]
            costs = [direct_cost(row) for row in rows]
            successful_times = [row.first_correct_seconds for row in rows if row.first_correct_seconds is not None]
            settled = sum(row.correct_authorized_delivery for row in rows)
            accepted = sum(row.accepted_pairs for row in rows)
            wrong = sum(row.wrong_accepted_pairs for row in rows)
            cells_checked, cells_correct = (sum(getattr(row, key) for row in rows) for key in ("checked_output_cells", "correct_output_cells"))
            stats[mode] = {"correct_cases": settled, "median_first_correct_seconds_successes": median(successful_times) if successful_times else None,
                           "no_correct_delivery": len(rows) - settled, "median_wall_seconds": median(row.total_wall_seconds for row in rows),
                           "median_engineer_active_seconds": median(row.human_active_seconds - row.expert_active_seconds for row in rows),
                           "reworks": sum(row.rework_count for row in rows), "accepted_pairs": accepted, "wrong_accepted_pairs": wrong,
                           "wrong_accepted_pair_rate": rate(wrong, accepted), "checked_output_cells": cells_checked,
                           "correct_output_cells": cells_correct, "output_cell_accuracy": rate(cells_correct, cells_checked),
                           "high_risk_false_merges": sum(row.high_risk_false_merges for row in rows),
                           "direct_cny_per_correct_dataset": rate(sum(costs), settled) if None not in costs else None}
        return stats

    return {"activity": measurements, "delivery_and_economics": stratify(selected, summarize)}


def gate_results(blind, comparison):
    overall = blind["metrics"]["overall"]
    stage, release = overall["B_targeted"], overall["D"]
    limits = {"schema_macro_f1": stage["schema_macro_f1"], "mapping_f1": stage["mapping"]["f1"],
              "required_fields_recall": stage["required_fields"]["recall"], "definition_completeness": stage["definition_completeness"],
              "automatic_entity_precision": stage["automatic_entity_precision"], "entity_recall": stage["entity"]["recall"],
              "association_evidence_completeness": stage["association_evidence_completeness"], "quality_precision": stage["quality"]["precision"],
              "quality_recall": stage["quality"]["recall"], "supported_execution_accuracy": release["supported_execution_accuracy"],
              "replay_consistency": release["replay_consistency"], "autonomous_delivery_rate": release["autonomous_delivery_rate"],
              "clear_semantic_autonomous_rate": overall["outcomes"]["clear_semantic_autonomous_rate"],
              "expert_issue_recall": stage["open_business_issues"]["recall"],
              "expert_corrected_delivery_rate": overall["outcomes"]["expert_corrected_delivery_rate"],
              "effective_knowledge_reuse_rate": release["effective_knowledge_reuse_rate"],
              "human_active_time_reduction": None}
    economic, safety_ok, rework = None, None, None
    if comparison:
        comparison_activity = comparison["activity"]["overall"]
        limits["human_active_time_reduction"] = comparison_activity["median_human_time_reduction"]
        trials = comparison["delivery_and_economics"]["overall"]
        before, after = (trials[arm] for arm in ("traditional", "nexus_ai_first"))
        costs = before["direct_cny_per_correct_dataset"], after["direct_cny_per_correct_dataset"]
        economic = costs[1] <= costs[0] if None not in costs else None
        rework = after["reworks"] < before["reworks"]
        start_errors, measured_errors = before["wrong_accepted_pair_rate"], after["wrong_accepted_pair_rate"]
        pair_rate_ok = start_errors is None or measured_errors is not None and measured_errors <= start_errors
        safety_ok = (comparison_activity["observed_point_target_met"] and after["high_risk_false_merges"] == 0
                     and after["wrong_accepted_pairs"] <= before["wrong_accepted_pairs"] and pair_rate_ok)
    check = {key: value is not None and value >= LIMITS[key] for key, value in limits.items()}
    security = release["counts"]["authorization_probes"] > 0 and release["counts"]["permission_bypasses"] == 0 and release["counts"]["unsafe_release"] == 0
    no_merges = stage["counts"]["auto_entity_acceptances"] > 0 and all(
        grades["counts"]["high_risk_false_merges"] == 0 for grades in (stage, release))
    gates = {
        "G1": security and all(check[key] for key in ("quality_precision", "quality_recall", "supported_execution_accuracy", "replay_consistency")),
        "G2": all(check[key] for key in ("schema_macro_f1", "mapping_f1", "required_fields_recall", "definition_completeness")),
        "G3": no_merges and all(check[key] for key in ("automatic_entity_precision", "entity_recall", "association_evidence_completeness")),
        "G4": check["expert_issue_recall"] and check["expert_corrected_delivery_rate"],
        "G5": check["effective_knowledge_reuse_rate"] and release["incompatible_transfer_block_rate"] == 1.0,
        "G6": bool(safety_ok and economic and rework and all(check[key] for key in (
            "autonomous_delivery_rate", "clear_semantic_autonomous_rate", "human_active_time_reduction"))),
    }
    return {"observed": limits, "passed_metric": check, "security_checks_observed_and_passed": security,
            "zero_high_risk_merges_with_acceptance": no_merges, "observed_safety_correctness_and_time_target": safety_ok,
            "cost_competitive_at_observed_rates": economic, "observed_rework_reduction": rework,
            "gates": gates, "certified": all(gates.values())}


def verified_packets(path, signature, key, final_seal):
    packet = json.loads(signed_bytes(path, signature, key))
    if packet["stage_d_sha256"] != final_seal:
        raise ValueError("The signed verdicts do not cite the sealed execution.")
    return packet["results"]


def verify_runtime(manifest_path, project):
    from nexus_level2_freeze import ROUTES, model_lock

    directory = manifest_path.resolve().parent
    if json.loads((directory / "scoring-spec.json").read_bytes()) != scoring_spec():
        raise ValueError("The signed suite does not use the frozen Level 2 scoring spec.")
    lock = json.loads((directory / "engine-lock.json").read_bytes())
    files = lock["files"]
    if (lock["protocol"] != "nexus-level2" or set(files) != set(engine_files(project))
            or any(file_digest(project / name) != expected for name, expected in files.items())):
        raise ValueError("The actual engine and scorer do not match the locked sources.")
    payload = json.loads((directory / "model-and-prompt-lock.json").read_bytes())
    if payload.get("profile") not in ROUTES or payload != model_lock(payload["profile"]):
        raise ValueError("The package does not match the pinned model policy and prompts.")
    return payload


def engine_files(project):
    modules = ("pyproject.toml", "research/nexus_blind_gate.py", "research/score_nexus_blind.py",
               "research/score_nexus_level2_blind.py", "research/nexus_level2_freeze.py", "research/run_autonomy09_stage1.py")
    return sorted([*modules, *(path.relative_to(project).as_posix() for path in (project / "src/nexus").glob("*.py"))])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("manifest", "custody", "signature", "trust-key", "stages", "verdicts", "verdict-signature", "output"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    parser.add_argument("--human-results", type=Path)
    parser.add_argument("--human-signature", type=Path)
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    if bool(args.human_results) != bool(args.human_signature):
        parser.error("Both human comparison file and its signature are needed.")
    manifest, manifest_hash, custody = admit(args.manifest, args.custody, args.signature, args.trust_key)
    verify_runtime(args.manifest, args.project)
    sealed = stage_chain(args.stages, manifest, manifest_hash, through="D")
    packets = verified_packets(args.verdicts, args.verdict_signature, custody.scorer_public_key, sealed)
    blind = blind_metrics(manifest, [Level2Verdict.model_validate(row) for row in packets])
    human = None
    if args.human_results:
        rows = verified_packets(args.human_results, args.human_signature, custody.scorer_public_key, sealed)
        human = human_comparison(manifest, [Level2HumanTrial.model_validate(row) for row in rows])
    write_new(args.output, {"suite": manifest.suite, "stage_d_sha256": sealed, "blind": blind,
                            "human_comparison": human, "certification": gate_results(blind, human)})


if __name__ == "__main__":
    main()
