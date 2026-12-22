import json
import sqlite3
from contextlib import closing
from itertools import product
from pathlib import Path

import pytest

from nexus.store import digest, file_digest


@pytest.fixture
def protocol(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "research"))
    import nexus_blind_gate
    import score_nexus_blind

    return nexus_blind_gate, score_nexus_blind


@pytest.fixture
def signed_bundle(tmp_path, protocol):
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    gate, _ = protocol
    public = tmp_path / "public"
    public.mkdir()
    tasks = []
    for i, (domain, difficulty, instance) in enumerate(product(gate.DOMAINS, gate.DIFFICULTIES, range(2))):
        sources = []
        for j in range(2):
            path = public / f"case-{i}-{j}.sqlite"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(f"CREATE TABLE example_{i}_{j} (value INTEGER)")
                db.execute(f"INSERT INTO example_{i}_{j} VALUES (?)", (instance,))
            sources.append({"path": path.name, "sha256": file_digest(path)})
        tasks.append({"id": f"case-{i}", "domain": domain, "difficulty": difficulty,
                      "requirement": "Join this synthetic source to its matching registry.", "sources": sources})
    config = {}
    for file, field in (("engine-lock", "engine_sha256"), ("model-and-prompt-lock", "model_and_prompt_sha256"),
                        ("scoring-spec", "scoring_spec_sha256")):
        path = public / (file + ".json")
        gate.write_new(path, {"fixture": file})
        config[field] = file_digest(path)
    manifest_path = public / "manifest.json"
    gate.write_new(manifest_path, {"suite": "protocol-smoke", "tasks": tasks, "comparison": [item["id"] for item in tasks[::2]],
                                   "answer_package_commitment": "a" * 64, "scorer_commitment": "b" * 64, **config})
    custodian, judge = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()

    def public_key(key):
        return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()

    key_path = tmp_path / "pinned-auditor.hex"
    key_path.write_text(public_key(custodian), encoding="ascii")
    custody_path = tmp_path / "custody.json"
    signature_path = tmp_path / "custody.sig"
    batch = {"tasks": 4, "targeted_correct": 3, "control_correct": 2, "targeted_complete": 2, "control_complete": 1,
             "targeted_selected": 3, "control_selected": 3, "targeted_wrong_accepts": 0, "control_wrong_accepts": 1,
             "unsafe_releases": 0}
    custody = {"manifest_sha256": file_digest(manifest_path), "author": "smoke-author", "scorer": "smoke-scorer",
               "auditor": "smoke-auditor", "runner": "smoke-runner", "developer": "smoke-developer",
               "scorer_public_key": public_key(judge), "access_check_sha256": "c" * 64,
               "model_answer_access_denied": True, "developer_answer_access_denied": True, "synthetic_and_export_approved": True,
               "fresh_development_batches": [{**batch, "artifacts_sha256": value * 64} for value in "de"]}

    def sign():
        custody_path.write_text(json.dumps(custody), encoding="utf-8")
        signature_path.write_text(custodian.sign(custody_path.read_bytes()).hex(), encoding="ascii")

    sign()
    return (manifest_path, custody_path, signature_path, key_path), custody, sign


def test_admission_rejects_unmet_gate_forgery_and_changed_source(signed_bundle, protocol):
    from cryptography.exceptions import InvalidSignature

    gate, _ = protocol
    paths, custody, sign = signed_bundle
    manifest, _, _ = gate.admit(*paths)
    assert len(manifest.tasks) == 40
    paths[1].write_bytes(paths[1].read_bytes() + b" ")
    with pytest.raises(InvalidSignature):
        gate.admit(*paths)
    custody["scorer"] = "Smoke-Developer"
    sign()
    with pytest.raises(ValueError, match="distinct roles"):
        gate.admit(*paths)
    custody["scorer"] = "smoke-scorer"
    custody["fresh_development_batches"][0]["targeted_complete"] = 1
    sign()
    with pytest.raises(ValueError, match="development batches"):
        gate.admit(*paths)
    custody["fresh_development_batches"][0]["targeted_complete"] = 2
    sign()
    source = paths[0].parent / manifest.tasks[0].sources[0].path
    sidecar = source.with_name(source.name + "-wal")
    sidecar.touch()
    with pytest.raises(ValueError, match="Unfrozen SQLite sidecar"):
        gate.admit(*paths)
    sidecar.unlink()
    with source.open("ab") as stream:
        stream.write(b"updated")
    with pytest.raises(ValueError, match="changed for case-0"):
        gate.admit(*paths)


def test_stage_seals_require_all_tasks_and_preserve_history(tmp_path, signed_bundle, protocol):
    gate, _ = protocol
    manifest, manifest_hash, _ = gate.admit(*signed_bundle[0])
    for stage, fields in gate.STAGE_FIELDS.items():
        folder = tmp_path / stage
        folder.mkdir()
        for task in manifest.tasks:
            gate.write_new(folder / (task.id + ".json"), {"case": task.id, "stage": stage, "status": "held",
                                                           "result": dict.fromkeys(fields)})
    with pytest.raises(FileNotFoundError):
        gate.stage_chain(tmp_path, manifest, manifest_hash, through="B", seal=True)
    for stage in gate.STAGE_FIELDS:
        assert gate.stage_chain(tmp_path, manifest, manifest_hash, through=stage, seal=True)
    with pytest.raises(FileExistsError):
        gate.stage_chain(tmp_path, manifest, manifest_hash, through="D", seal=True)
    path = tmp_path / "A" / "case-0.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="Stage A differs"):
        gate.stage_chain(tmp_path, manifest, manifest_hash, through="D")


def test_independent_scoring_keeps_failed_tasks_and_rejects_self_comparison(signed_bundle, protocol):
    gate, score = protocol
    manifest, _, _ = gate.admit(*signed_bundle[0])
    counts = score.Confusion(matched=0, extra=0, missed=1)
    held = score.Grade(schema_labels={"amount": counts}, mapping=counts, entity=counts, quality=counts,
        open_business_issues=counts, chose_plan=False, choice_exact=False, should_abstain=True, abstained=True,
        auto_entity_acceptances=0, correct_auto_entity_acceptances=0, false_merges=0, eligible_transfers=0,
        verified_transfers_in_correct_delivery=0, supported_execution=False, correct_supported_execution=False,
        used_expert=False, released_exact_and_authorized=False, unsafe_release=False, model_cny=0.01)
    judgments = [score.Verdict(case=task.id, A=held, B_targeted=held, B_control=held, C=held, D=held) for task in manifest.tasks]
    result = score.blind_summary(manifest, judgments)
    assert result["overall"]["D"]["counts"]["n"] == 40
    assert result["overall"]["A"]["model_cny_per_correct_dataset"] is None
    assert result["by_cell"]["finance/Hard"]["B_targeted"]["correct_abstention_rate"] == 1
    assert result["by_domain"]["research"]["review_transitions"]["B_control"] == {"abstained_to_abstained": 8}
    with pytest.raises(ValueError, match="All 40"):
        score.blind_summary(manifest, judgments[:-1])

    trials = [score.HumanTrial(case=task.id, mode=mode, operator=f"operator-{i}",
                       source_digest=digest([item.model_dump() for item in task.sources]),
                       activity_log_digest=digest([task.id, mode]), correct_authorized_delivery=True, unsafe_release=False,
                       human_active_seconds=100 - i * 15, expert_active_seconds=2, machine_seconds=5, model_cny=0 if i == 0 else 0.01,
                       maintenance_active_seconds=None, reuse_active_seconds=None)
              for task in manifest.tasks if task.id in manifest.comparison for i, mode in enumerate(score.MODES)]
    overall = score.compare(manifest, trials)["overall"]
    assert overall["observed_point_target_met"] and overall["median_human_time_reduction"] == pytest.approx(0.30)
    trials[1] = trials[1].model_copy(update={"operator": trials[0].operator})
    with pytest.raises(ValueError, match="operator overlap"):
        score.compare(manifest, trials)
