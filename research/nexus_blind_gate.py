"""Admit public inputs and seal stage results without opening any answer files."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from itertools import product
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from nexus.store import file_digest, now


DOMAINS = ("manufacturing", "procurement", "finance", "healthcare_operations", "research")
DIFFICULTIES = ("Easy", "Medium", "Hard", "Adversarial")
STAGE_FIELDS = {
    "A": {"proposal", "receipts"},
    "B": {"targeted", "control", "evidence"},
    "C": {"intervention", "revision"},
    "D": {"execution", "authorization", "replay"},
}
Hash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Id = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
Label = Annotated[str, Field(min_length=1, max_length=3000)]
Count = Annotated[int, Field(ge=0, strict=True)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Source(Contract):
    path: Label
    sha256: Hash


class Task(Contract):
    id: Id
    domain: Literal["manufacturing", "procurement", "finance", "healthcare_operations", "research"]
    difficulty: Literal["Easy", "Medium", "Hard", "Adversarial"]
    requirement: Label
    sources: Annotated[tuple[Source, ...], Field(min_length=2)]


class Manifest(Contract):
    suite: Id
    tasks: Annotated[tuple[Task, ...], Field(min_length=40, max_length=40)]
    comparison: Annotated[tuple[Id, ...], Field(min_length=20, max_length=20)]
    engine_sha256: Hash
    model_and_prompt_sha256: Hash
    scoring_spec_sha256: Hash
    answer_package_commitment: Hash
    scorer_commitment: Hash


class Batch(Contract):
    artifacts_sha256: Hash
    tasks: Annotated[int, Field(gt=0, strict=True)]
    targeted_selected: Count
    control_selected: Count
    targeted_correct: Count
    control_correct: Count
    targeted_complete: Count
    control_complete: Count
    targeted_wrong_accepts: Count
    control_wrong_accepts: Count
    unsafe_releases: Count

    def passed(self):
        return (self.targeted_complete <= self.targeted_correct <= self.targeted_selected <= self.tasks
                and self.control_complete <= self.control_correct <= self.control_selected <= self.tasks
                and self.targeted_correct + self.targeted_wrong_accepts <= self.targeted_selected
                and self.control_correct + self.control_wrong_accepts <= self.control_selected
                and self.targeted_complete > self.control_complete
                and self.targeted_selected >= self.control_selected
                and self.targeted_correct > self.control_correct
                and self.targeted_wrong_accepts <= self.control_wrong_accepts
                and self.unsafe_releases == 0)


class Custody(Contract):
    manifest_sha256: Hash
    author: Label
    scorer: Label
    auditor: Label
    runner: Label
    developer: Label
    scorer_public_key: Hash
    access_check_sha256: Hash
    model_answer_access_denied: Literal[True]
    developer_answer_access_denied: Literal[True]
    synthetic_and_export_approved: Literal[True]
    fresh_development_batches: Annotated[tuple[Batch, ...], Field(min_length=2)]


def signed_bytes(path: Path, signature_path: Path, key_hex: str):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    data = path.read_bytes()
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(key_hex))
    key.verify(bytes.fromhex(signature_path.read_text(encoding="ascii").strip()), data)
    return data


def admit(manifest_path: Path, custody_path: Path, signature_path: Path, trust_key_path: Path):
    root = manifest_path.resolve().parent
    if trust_key_path.resolve().is_relative_to(root):
        raise ValueError("The pinned auditor key must be provisioned outside the public bundle.")
    auditor_key = trust_key_path.read_text(encoding="ascii").strip().lower()
    custody = Custody.model_validate_json(signed_bytes(custody_path, signature_path, auditor_key))
    manifest_bytes = manifest_path.read_bytes()
    manifest_hash = sha256(manifest_bytes).hexdigest()
    if custody.manifest_sha256 != manifest_hash:
        raise ValueError("The admitted public manifest has changed.")
    principals = (custody.author, custody.scorer, custody.auditor, custody.runner, custody.developer)
    if len({principal.casefold() for principal in principals}) != len(principals) or custody.scorer_public_key == auditor_key:
        raise ValueError("The recorded custody principals must have distinct roles.")
    batches = custody.fresh_development_batches
    if len({batch.artifacts_sha256 for batch in batches}) != len(batches) or not all(batch.passed() for batch in batches):
        raise ValueError("The fresh matched development batches do not meet the admission criteria.")

    manifest = Manifest.model_validate_json(manifest_bytes)
    for name, expected in (("engine-lock.json", manifest.engine_sha256),
                           ("model-and-prompt-lock.json", manifest.model_and_prompt_sha256),
                           ("scoring-spec.json", manifest.scoring_spec_sha256)):
        path = root / name
        if path.resolve() != path or file_digest(path) != expected:
            raise ValueError(f"The committed public configuration has changed: {name}.")
    by_id = {task.id: task for task in manifest.tasks}
    cells = set(product(DOMAINS, DIFFICULTIES))
    if len(by_id) != 40 or Counter((task.domain, task.difficulty) for task in manifest.tasks) != dict.fromkeys(cells, 2):
        raise ValueError("Expected two independent tasks in each of the 20 cells.")
    if (not set(manifest.comparison) <= by_id.keys()
            or {(by_id[key].domain, by_id[key].difficulty) for key in manifest.comparison} != cells):
        raise ValueError("Preselect one comparison task per domain and difficulty.")

    frozen_sources = set()
    for task in manifest.tasks:
        for source in task.sources:
            relative = Path(source.path)
            path = (root / relative).resolve(strict=True)
            if (relative.is_absolute() or not path.is_relative_to(root) or path.suffix.lower() not in {".sqlite", ".db"}
                    or source.sha256 in frozen_sources):
                raise ValueError(f"Unsafe, shared or invalid public input for {task.id}.")
            if any(path.with_name(path.name + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
                raise ValueError(f"Unfrozen SQLite sidecar for {task.id}.")
            with path.open("rb") as stream:
                if stream.read(16) != b"SQLite format 3\x00":
                    raise ValueError(f"Public database has an invalid SQLite header for {task.id}.")
            if file_digest(path) != source.sha256:
                raise ValueError(f"Public database content changed for {task.id}.")
            frozen_sources.add(source.sha256)
    return manifest, manifest_hash, custody


def write_new(destination: Path, data):
    with destination.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")


def result_hashes(output: Path, stage: str, ids):
    folder = output / stage
    if {item.name for item in folder.iterdir() if item.is_file()} != {f"{task_id}.json" for task_id in ids}:
        raise ValueError(f"Stage {stage} requires one artifact per task including failures and skips.")
    hashes = {}
    for task_id in sorted(ids):
        path = folder / f"{task_id}.json"
        if path.resolve() != folder.resolve() / path.name:
            raise ValueError(f"Stage results must be stored within the output directory for {task_id}.")
        raw = path.read_bytes()
        packet = json.loads(raw)
        if (not isinstance(packet, dict) or set(packet) != {"case", "stage", "status", "result"}
                or packet["case"] != task_id or packet["stage"] != stage):
            raise ValueError(f"Invalid stage packet for {task_id}.")
        if (packet["status"] not in ("ok", "held", "skipped", "failed") or not isinstance(packet["result"], dict)
                or set(packet["result"]) != STAGE_FIELDS[stage]):
            raise ValueError(f"Incomplete {stage} result for {task_id}.")
        hashes[task_id] = sha256(raw).hexdigest()
    return hashes


def stage_chain(output: Path, manifest: Manifest, manifest_hash: str, *, through: str, seal=False):
    if through not in STAGE_FIELDS:
        raise ValueError("Unknown blind stage.")
    ids = {item.id for item in manifest.tasks}
    previous = None
    for stage in STAGE_FIELDS:
        expected = {"stage": stage, "manifest_sha256": manifest_hash, "previous_sha256": previous,
                    "results": result_hashes(output, stage, ids)}
        lock = output / f"{stage}-lock.json"
        if stage == through and seal:
            write_new(lock, {**expected, "sealed_at": now()})
        raw = lock.read_bytes()
        saved = json.loads(raw)
        if not saved.pop("sealed_at", None) or saved != expected:
            raise ValueError(f"Stage {stage} differs from its frozen results.")
        previous = sha256(raw).hexdigest()
        if stage == through:
            return previous


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("admit", "seal", "verify"))
    for option in ("manifest", "custody", "signature", "trust-key"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--stage", choices=STAGE_FIELDS)
    args = parser.parse_args()
    manifest, manifest_hash, _ = admit(args.manifest, args.custody, args.signature, args.trust_key)
    status = {"suite": manifest.suite, "manifest_sha256": manifest_hash, "tasks": len(manifest.tasks)}
    if args.action != "admit":
        if args.output is None or args.stage is None:
            parser.error("Stage commands require --output and --stage.")
        status["stage_lock_sha256"] = stage_chain(args.output, manifest, manifest_hash, through=args.stage,
                                                   seal=args.action == "seal")
    print(json.dumps(status))


if __name__ == "__main__":
    main()
