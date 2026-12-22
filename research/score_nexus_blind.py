"""Summarize independent verdicts for frozen blind and human-comparison tasks."""

import argparse
import json
from collections import Counter
from pathlib import Path
from random import Random
from statistics import median
from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_validator

from nexus.store import digest
from nexus_blind_gate import Count, Contract, Hash, Id, Label, Manifest, admit, signed_bytes, stage_chain, write_new


MODES = ("traditional", "ai_assisted", "nexus_ai_first")
Duration = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Probability = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


def rate(numerator, denominator):
    return numerator / denominator if denominator else None


class Confusion(Contract):
    matched: Count
    extra: Count
    missed: Count


class Grade(Contract):
    schema_labels: dict[Label, Confusion]
    mapping: Confusion
    entity: Confusion
    quality: Confusion
    open_business_issues: Confusion
    chose_plan: StrictBool
    choice_exact: StrictBool
    confidence: Probability | None = None
    should_abstain: StrictBool
    abstained: StrictBool
    auto_entity_acceptances: Count
    correct_auto_entity_acceptances: Count
    false_merges: Count
    eligible_transfers: Count
    verified_transfers_in_correct_delivery: Count
    supported_execution: StrictBool
    correct_supported_execution: StrictBool
    used_expert: StrictBool
    released_exact_and_authorized: StrictBool
    unsafe_release: StrictBool
    model_cny: Duration

    @model_validator(mode="after")
    def validate_denominators(self):
        if (self.correct_auto_entity_acceptances + self.false_merges > self.auto_entity_acceptances
                or self.verified_transfers_in_correct_delivery > self.eligible_transfers
                or (self.verified_transfers_in_correct_delivery and not self.released_exact_and_authorized)
                or (self.correct_supported_execution and not self.supported_execution)
                or (not self.chose_plan and (self.choice_exact or self.confidence is not None))
                or (self.released_exact_and_authorized and self.unsafe_release)):
            raise ValueError("Inconsistent independent verdicts.")
        return self


class Verdict(Contract):
    case: Id
    A: Grade
    B_targeted: Grade
    B_control: Grade
    C: Grade
    D: Grade

    @model_validator(mode="after")
    def validate_stages(self):
        if (any(stage.used_expert for stage in (self.A, self.B_targeted, self.B_control))
                or any(stage.released_exact_and_authorized or stage.unsafe_release for stage in (self.A, self.B_targeted, self.B_control, self.C))
                or self.C.used_expert != self.D.used_expert):
            raise ValueError("Intervention and authorization must be attributed to their respective stages.")
        return self


class HumanTrial(Contract):
    case: Id
    mode: Literal["traditional", "ai_assisted", "nexus_ai_first"]
    operator: Label
    source_digest: Hash
    activity_log_digest: Hash
    correct_authorized_delivery: StrictBool
    unsafe_release: StrictBool
    human_active_seconds: Duration
    expert_active_seconds: Duration
    machine_seconds: Duration
    model_cny: Duration
    maintenance_active_seconds: Duration | None
    reuse_active_seconds: Duration | None


def confusion(values):
    totals = Counter()
    for item in values:
        totals.update(item.model_dump())
    matched, extra, missed = (totals[key] for key in ("matched", "extra", "missed"))
    return {"matched": matched, "extra": extra, "missed": missed, "precision": rate(matched, matched + extra),
            "recall": rate(matched, matched + missed), "f1": rate(2 * matched, 2 * matched + extra + missed)}


def grade_summary(grades):
    fields = {field for grade in grades for field in grade.schema_labels}
    schema = {field: confusion(grade.schema_labels[field] for grade in grades if field in grade.schema_labels) for field in sorted(fields)}
    f1s = [value["f1"] for value in schema.values() if value["f1"] is not None]
    totals = {key: sum(getattr(grade, key) for grade in grades) for key in (
        "chose_plan", "should_abstain", "auto_entity_acceptances", "correct_auto_entity_acceptances", "false_merges",
        "eligible_transfers", "verified_transfers_in_correct_delivery", "supported_execution", "correct_supported_execution",
        "used_expert", "released_exact_and_authorized", "unsafe_release", "model_cny")}
    n = len(grades)
    calibration = [(grade.confidence, grade.choice_exact) for grade in grades if grade.confidence is not None]
    totals.update(n=n, autonomous_exact=sum(grade.released_exact_and_authorized and not grade.used_expert for grade in grades),
                  expert_exact=sum(grade.released_exact_and_authorized and grade.used_expert for grade in grades),
                  correct_abstentions=sum(grade.abstained and grade.should_abstain for grade in grades))
    return {"counts": totals, "schema_labels": schema, "schema_macro_f1": rate(sum(f1s), len(f1s)),
            **{key: confusion(getattr(grade, key) for grade in grades)
               for key in ("mapping", "entity", "quality", "open_business_issues")},
            "autonomous_coverage": rate(totals["chose_plan"], n), "autonomous_delivery_rate": rate(totals["autonomous_exact"], n),
            "calibration_n": len(calibration), "brier": rate(sum((p - correct) ** 2 for p, correct in calibration), len(calibration)),
            "expert_intervention_rate": rate(totals["used_expert"], n),
            "correct_abstention_rate": rate(totals["correct_abstentions"], totals["should_abstain"]),
            "automatic_entity_precision": rate(totals["correct_auto_entity_acceptances"], totals["auto_entity_acceptances"]),
            "false_merge_rate": rate(totals["false_merges"], totals["auto_entity_acceptances"]),
            "effective_knowledge_reuse_rate": rate(totals["verified_transfers_in_correct_delivery"], totals["eligible_transfers"]),
            "supported_execution_accuracy": rate(totals["correct_supported_execution"], totals["supported_execution"]),
            "model_cny_per_correct_dataset": rate(totals["model_cny"], totals["released_exact_and_authorized"])}


def stratify(tasks, summarize):
    by_cell = sorted({(task.domain, task.difficulty) for task in tasks})
    by_domain = sorted({task.domain for task in tasks})
    by_difficulty = sorted({task.difficulty for task in tasks})
    return {"overall": summarize(tasks), "by_domain": {domain: summarize([task for task in tasks if task.domain == domain])
            for domain in by_domain}, "by_difficulty": {level: summarize([task for task in tasks if task.difficulty == level])
            for level in by_difficulty}, "by_cell": {f"{domain}/{level}": summarize(
               [task for task in tasks if (task.domain, task.difficulty) == (domain, level)]) for domain, level in by_cell}}


def blind_summary(manifest: Manifest, rows: list[Verdict]):
    by_case = {row.case: row for row in rows}
    if len(rows) != 40 or by_case.keys() != {task.id for task in manifest.tasks}:
        raise ValueError("All 40 blinded tasks, including failures, require an independent verdict.")
    def summarize(tasks):
        selected = [by_case[task.id] for task in tasks]
        stages = {stage: grade_summary([getattr(row, stage) for row in selected])
                  for stage in ("A", "B_targeted", "B_control", "C", "D")}
        transitions = {}
        for arm in ("B_targeted", "B_control"):
            counter = Counter()
            for row in selected:
                final = getattr(row, arm)
                before = "correct" if row.A.choice_exact else "incorrect" if row.A.chose_plan else "abstained"
                after = "correct" if final.choice_exact else "incorrect" if final.chose_plan else "abstained"
                counter[f"{before}_to_{after}"] += 1
            transitions[arm] = dict(counter)
        return {**stages, "review_transitions": transitions}

    return stratify(manifest.tasks, summarize)


def median_of(rows, key):
    values = [getattr(row, key) for row in rows]
    return median(values) if all(value is not None for value in values) else None


def human_metrics(rows):
    metrics = {f"median_{key}": median_of(rows, key) for key in (
        "human_active_seconds", "expert_active_seconds", "machine_seconds", "maintenance_active_seconds", "reuse_active_seconds")}
    correct = sum(row.correct_authorized_delivery for row in rows)
    cny = sum(row.model_cny for row in rows)
    return {"n": len(rows), "correct_authorized_deliveries": correct, "unsafe_releases": sum(row.unsafe_release for row in rows),
            "correct_delivery_rate": rate(correct, len(rows)), "model_cny": cny, "model_cny_per_correct_dataset": rate(cny, correct), **metrics}


def time_gain(reference, candidate):
    baseline = median(reference)
    return 1 - median(candidate) / baseline if baseline > 0 else None


def paired_interval(reference, candidate):
    if len(reference) != 20:
        return None
    rng = Random(1909)
    population = list(zip(reference, candidate, strict=True))
    rates = []
    for _ in range(4000):
        pairs = rng.choices(population, k=len(reference))
        before, after = zip(*pairs, strict=True)
        value = time_gain(before, after)
        if value is None:
            return None
        rates.append(value)
    rates.sort()
    return [rates[99], rates[3899]]


def compare(manifest: Manifest, rows: list[HumanTrial]):
    by_trial = {(row.case, row.mode): row for row in rows}
    selected = tuple(task for task in manifest.tasks if task.id in manifest.comparison)
    if len(rows) != 60 or by_trial.keys() != {(task.id, mode) for task in selected for mode in MODES}:
        raise ValueError("Every frozen comparison task requires all three measured trials.")
    for task in selected:
        expected = digest([item.model_dump() for item in task.sources])
        arms = [by_trial[(task.id, mode)] for mode in MODES]
        if (len({row.operator.casefold() for row in arms}) != 3 or len({row.activity_log_digest for row in arms}) != 3
                or any(row.source_digest != expected or row.expert_active_seconds > row.human_active_seconds
                       or (row.correct_authorized_delivery and row.unsafe_release) for row in arms)
                or arms[0].human_active_seconds <= 0 or arms[0].model_cny != 0):
            raise ValueError(f"Unmatched inputs, operator overlap or inconsistent times/cost for {task.id}.")

    def summarize(tasks):
        arms = {mode: [by_trial[(task.id, mode)] for task in tasks] for mode in MODES}
        results = {mode: human_metrics(records) for mode, records in arms.items()}
        reference, candidate = (tuple(row.human_active_seconds for row in arms[mode]) for mode in ("traditional", "nexus_ai_first"))
        delta = time_gain(reference, candidate)
        safety_ok = results["nexus_ai_first"]["unsafe_releases"] == 0
        correctness_ok = results["nexus_ai_first"]["correct_authorized_deliveries"] >= results["traditional"]["correct_authorized_deliveries"]
        return {"arms": results, "median_human_time_reduction": delta, "paired_descriptive_95_interval": paired_interval(reference, candidate),
                "observed_point_target_met": delta is not None and delta >= 0.25 and safety_ok and correctness_ok}

    return stratify(selected, summarize)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("blind", "comparison"))
    for option in ("manifest", "custody", "signature", "trust-key", "stages", "verdicts", "verdict-signature", "output"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    args = parser.parse_args()
    manifest, manifest_hash, custody = admit(args.manifest, args.custody, args.signature, args.trust_key)
    final_seal = stage_chain(args.stages, manifest, manifest_hash, through="D")
    packets = json.loads(signed_bytes(args.verdicts, args.verdict_signature, custody.scorer_public_key))
    if packets["stage_d_sha256"] != final_seal:
        raise ValueError("Submitted judgments do not cite the locked stage D.")
    if args.mode == "blind":
        result = blind_summary(manifest, [Verdict.model_validate(row) for row in packets["results"]])
    else:
        result = compare(manifest, [HumanTrial.model_validate(row) for row in packets["results"]])
    write_new(args.output, {"suite": manifest.suite, "stage_d_sha256": final_seal, "mode": args.mode, "summary": result})


if __name__ == "__main__":
    main()
