"""Freeze the candidate engine, model policy and Level 2 scoring contract."""

import argparse
import json
from pathlib import Path

from nexus import autonomy_model, governance_dependencies, optimization_model
from nexus.store import digest, file_digest
from nexus_blind_gate import admit, write_new
from score_nexus_level2_blind import engine_files, scoring_spec, verify_runtime


PROJECT = Path(__file__).resolve().parents[1]
ROUTES = {
    "deepseek": {"endpoint": "https://model.example.invalid/v1", "model": "deepseek-flash", "thinking": "disabled", "reasoning_effort": None},
    "glm": {"endpoint": "https://alternate.example.invalid/v1", "model": "glm-5.3-flash", "thinking": "enabled", "reasoning_effort": "low"},
}


def model_lock(profile):
    modules = ((autonomy_model, ("UNDERSTAND", "VERIFY")), (optimization_model,
                ("DEFINE", "REVISE_DEFINITION", "GOVERNANCE", "CONDITIONAL_PLANNING", "CONTINUED_PLANNING", "CONDITIONAL_DEFINITION")),
               (governance_dependencies, ("QUESTION_GUIDANCE", "GROUNDED_DEFINITION_GUIDANCE", "GROUNDED_PLAN_GUIDANCE")))
    return {"protocol": "nexus-level2", "profile": profile, **ROUTES[profile], "response_format": "json_object",
            "input_envelope_bytes": 19_488, "max_output_tokens": 6_000, "temperature": "provider-default",
            "workflow": {"definition_format": "field_map", "conditional_governance": True, "proof_based_autonomy": True,
                         "bind_output_keys": True, "dependency_governance": True, "grounded_planning": True},
            "prompt_digests": {name: digest(getattr(module, name)) for module, names in modules for name in names}}


def freeze(project, destination, registration, profile):
    recorded = json.loads(registration.read_bytes())
    engine = {file: file_digest(project / file) for file in engine_files(project)}
    if {Path(file).name: value for file, value in engine.items() if file.startswith("src/nexus/")} != recorded["engine"]:
        raise ValueError("The current engine differs from the registered online development candidate.")
    destination.mkdir(exist_ok=False)
    write_new(destination / "engine-lock.json", {"protocol": "nexus-level2", "files": engine})
    write_new(destination / "model-and-prompt-lock.json", model_lock(profile))
    write_new(destination / "scoring-spec.json", scoring_spec())
    return {name: file_digest(destination / name) for name in ("engine-lock.json", "model-and-prompt-lock.json", "scoring-spec.json")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    lock = commands.add_parser("freeze")
    lock.add_argument("--destination", type=Path, required=True)
    lock.add_argument("--registration", type=Path, required=True)
    lock.add_argument("--profile", choices=ROUTES, required=True)
    check = commands.add_parser("check")
    for option in ("manifest", "custody", "signature", "trust-key"):
        check.add_argument(f"--{option}", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "freeze":
        result = freeze(PROJECT, args.destination, args.registration, args.profile)
    else:
        manifest, manifest_hash, _ = admit(args.manifest, args.custody, args.signature, args.trust_key)
        payload = verify_runtime(args.manifest, PROJECT)
        result = {"suite": manifest.suite, "tasks": len(manifest.tasks), "manifest_sha256": manifest_hash,
                  "profile": payload["profile"], "start_approved_from_signed_evidence": True}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
