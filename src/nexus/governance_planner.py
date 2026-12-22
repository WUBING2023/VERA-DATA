"""Compile a model's governance proposal against a trusted, permissioned operator catalog."""

from collections import defaultdict
from dataclasses import dataclass, field, replace
from graphlib import CycleError, TopologicalSorter
import json
from pathlib import Path
from typing import Callable, Literal, Mapping, get_args

from pydantic import Field, JsonValue

from .contracts import Contract, Name
from .governance_dag import DagCheck, DagNode, DagOperation, DagResult, DagScope, _function_stamp, _operation_stamp, run_dag
from .store import canonical, digest


EffectScope = Literal["read_frozen", "transform", "stage_private"]
PRECHECK = Callable[[dict[str, JsonValue], dict[str, JsonValue]], DagCheck]


class GovernanceStep(Contract):
    id: Name
    operator: Name
    preset: Name = "default"
    inputs: dict[Name, Name] = Field(default_factory=dict, max_length=8)


class GovernanceProposal(Contract):
    steps: list[GovernanceStep] = Field(min_length=1, max_length=32)
    output: Name


@dataclass(frozen=True, slots=True)
class AuthorizedInput:
    kind: str
    description: str
    payload: JsonValue


@dataclass(frozen=True, slots=True)
class OperatorPreset:
    description: str
    config: dict[str, JsonValue] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PresetRepair:
    failed_preset: str
    verification_code: str
    replacement_preset: str


@dataclass(frozen=True, slots=True)
class GovernanceOperator:
    """Catalog entries and their versions are owned by the trusted application."""

    description: str
    effect_scope: EffectScope
    input_kinds: Mapping[str, str]
    output_kind: str
    operation: DagOperation
    precheck: PRECHECK
    presets: Mapping[str, OperatorPreset]
    repairs: tuple[PresetRepair, ...] = ()


class GovernancePreconditionFailed(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class GovernanceRun:
    proposal: GovernanceProposal
    first: DagResult
    final_proposal: GovernanceProposal
    final: DagResult
    repair: dict[str, str] | None
    effect_scopes: dict[str, EffectScope]

    def require_output(self) -> JsonValue:
        return self.final.require_output(self.final_proposal.output)

    def trace(self) -> dict:
        return {"proposal": self.proposal.model_dump(mode="json"), "first": self.first.trace(),
                "final_proposal": self.final_proposal.model_dump(mode="json"), "final": self.final.trace(),
                "repair": self.repair, "effect_scopes": self.effect_scopes}


def _checked_operation(operator: GovernanceOperator) -> DagOperation:
    def execute(inputs, config):
        if not operator.precheck(inputs, config).passed:
            raise GovernancePreconditionFailed("The operator's input contract did not pass.")
        return operator.operation.execute(inputs, config)

    def verify(inputs, config, output):
        # Check preconditions again for cached artifacts, including current source fingerprints.
        before = operator.precheck(inputs, config)
        if not before.passed:
            return DagCheck(False, {"preconditions": before.evidence})
        after = operator.operation.verify(inputs, config, output)
        return DagCheck(after.passed, after.evidence | {"preconditions": before.evidence})

    # The wrapper otherwise hides the executor, verifier and precondition code from the DAG cache stamp.
    version = digest(["governance-planner-v1", _operation_stamp(operator.operation), _function_stamp(operator.precheck)])
    return DagOperation(version, execute, verify)


class GovernancePlanner:
    """Accept structured proposals without granting the proposer execution or release authority."""

    def __init__(self, catalog: Mapping[str, GovernanceOperator], inputs: Mapping[str, AuthorizedInput], *,
                 scope: DagScope, allowed_effects: frozenset[EffectScope], output_kind: str,
                 cache_dir: Path):
        effects = frozenset(get_args(EffectScope))
        if not allowed_effects <= effects or any(entry.effect_scope not in effects for entry in catalog.values()):
            raise ValueError("The governance planner only supports frozen reads, transforms and private staging.")
        for name, entry in catalog.items():
            selectors = {(rule.failed_preset, rule.verification_code) for rule in entry.repairs}
            if len(selectors) != len(entry.repairs) or any(
                rule.failed_preset == rule.replacement_preset or
                not {rule.failed_preset, rule.replacement_preset} <= entry.presets.keys()
                for rule in entry.repairs
            ):
                raise ValueError(f"Invalid trusted repair rules for operator {name}.")
        self._catalog = {
            name: replace(entry, input_kinds=dict(entry.input_kinds), presets={
                key: replace(preset, config=json.loads(canonical(preset.config))) for key, preset in entry.presets.items()})
            for name, entry in catalog.items()
        }
        self._inputs = {
            name: replace(asset, payload=json.loads(canonical(asset.payload))) for name, asset in inputs.items()
        }
        self._scope = scope
        self._allowed_effects = frozenset(allowed_effects)
        self._output_kind = output_kind
        self._cache_dir = cache_dir
        self._operations = {name: _checked_operation(entry) for name, entry in self._catalog.items()}

    def request(self, requirement: str) -> dict:
        """Return a provider-neutral prompt payload containing only authorized metadata."""
        requirement = requirement.strip()
        if not requirement or len(requirement) > 4_000:
            raise ValueError("The governance request must contain from one to 4,000 characters.")
        return {
            "requirement": requirement,
            "instruction": "Return one JSON plan using only the listed input IDs, operators and presets. "
                           "Every step must contribute to the requested output kind.",
            "inputs": {name: {"kind": asset.kind, "description": asset.description}
                       for name, asset in self._inputs.items()},
            "operators": {name: {"description": entry.description, "effect_scope": entry.effect_scope,
                                 "inputs": dict(entry.input_kinds), "output_kind": entry.output_kind,
                                 "presets": {key: preset.description for key, preset in entry.presets.items()}}
                          for name, entry in self._catalog.items() if entry.effect_scope in self._allowed_effects},
            "required_output_kind": self._output_kind,
            "response_schema": GovernanceProposal.model_json_schema(),
        }

    def plan_from_output(self, operator: str) -> GovernanceProposal:
        """Resolve a proposed output operator when every dependency has a unique trusted provider."""
        eligible = {name: entry for name, entry in self._catalog.items() if entry.effect_scope in self._allowed_effects}
        if operator not in eligible or eligible[operator].output_kind != self._output_kind:
            raise ValueError(f"Unauthorized terminal operator for the required output: {operator}.")
        producers = defaultdict(list)
        for name, asset in self._inputs.items():
            producers[asset.kind].append((name, True))
        for name, entry in eligible.items():
            producers[entry.output_kind].append((name, False))

        steps, resolved, visiting = [], {}, set()
        used_ids = set(self._inputs)
        next_id = 1

        def add(name: str) -> str:
            nonlocal next_id
            if name in visiting:
                raise ValueError("The terminal operator's dependencies contain a cycle.")
            if name in resolved:
                return resolved[name]
            if len(visiting) >= 32 or len(steps) >= 32:
                raise ValueError("The terminal plan exceeds the governance step limit.")
            entry = eligible[name]
            if len(entry.presets) != 1:
                raise ValueError(f"Operator {name} does not have a unique preset.")
            visiting.add(name)
            inputs = {}
            for alias, kind in sorted(entry.input_kinds.items()):
                matches = producers[kind]
                if len(matches) != 1:
                    raise ValueError(f"No unique authorized producer for {name}.{alias} ({kind}).")
                source, frozen = matches[0]
                inputs[alias] = source if frozen else add(source)
            visiting.remove(name)
            while f"step_{next_id}" in used_ids:
                next_id += 1
            identifier = f"step_{next_id}"
            next_id += 1
            steps.append(GovernanceStep(id=identifier, operator=name, preset=next(iter(entry.presets)), inputs=inputs))
            resolved[name] = identifier
            return identifier

        output = add(operator)
        proposal = GovernanceProposal(steps=steps, output=output)
        self._compile(proposal)
        return proposal

    def _compile(self, proposal: GovernanceProposal) -> list[DagNode]:
        by_id = {step.id: step for step in proposal.steps}
        if len(by_id) != len(proposal.steps) or by_id.keys() & self._inputs.keys():
            raise ValueError("Governance steps and authorized inputs must have distinct IDs.")
        if proposal.output not in by_id:
            raise ValueError("The plan output must name a governance step.")

        kinds = {key: value.kind for key, value in self._inputs.items()}
        for step in proposal.steps:
            entry = self._catalog.get(step.operator)
            if entry is None or entry.effect_scope not in self._allowed_effects:
                raise ValueError(f"Unauthorized governance operator at step {step.id}: {step.operator}.")
            if step.preset not in entry.presets:
                raise ValueError(f"Unknown preset at step {step.id}: {step.preset}.")
            kinds[step.id] = entry.output_kind
        if kinds[proposal.output] != self._output_kind:
            raise ValueError("The plan output does not meet the required output kind.")

        nodes = []
        for step in proposal.steps:
            entry = self._catalog[step.operator]
            if step.inputs.keys() != entry.input_kinds.keys():
                raise ValueError(f"Incorrect input aliases at step {step.id}.")
            for alias, source in step.inputs.items():
                if kinds.get(source) != entry.input_kinds[alias]:
                    raise ValueError(f"Incompatible or unauthorized source at {step.id}.{alias}: {source}.")
            nodes.append(DagNode(id=step.id, operation=step.operator, inputs=step.inputs,
                                 config=entry.presets[step.preset].config))

        dependencies = {node.id: set(node.inputs.values()) & by_id.keys() for node in nodes}
        try:
            tuple(TopologicalSorter(dependencies).static_order())
        except CycleError as exc:
            raise ValueError("The proposed governance graph contains a cycle.") from exc
        upstream = {proposal.output}
        to_visit = [proposal.output]
        while to_visit:
            new = dependencies[to_visit.pop()] - upstream
            upstream.update(new)
            to_visit.extend(new)
        if upstream != by_id.keys():
            raise ValueError("Every governance step must contribute to the selected output.")
        return nodes

    def _repair(self, proposal: GovernanceProposal, result: DagResult) -> dict[str, str] | None:
        failed = [step for step in proposal.steps if result.nodes[step.id].state == "failed"]
        if len(failed) != 1:
            return None
        step, = failed
        verdict = result.nodes[step.id]
        if verdict.reason != "verification_failed":
            return None
        code = verdict.evidence.get("verification_code")
        matches = [rule for rule in self._catalog[step.operator].repairs
                   if (rule.failed_preset, rule.verification_code) == (step.preset, code)]
        if not matches:
            return None
        rule = matches[0]
        return {"step": step.id, "verification_code": rule.verification_code,
                "before": step.preset, "after": rule.replacement_preset}

    def execute(self, proposal: str | dict | GovernanceProposal, *, repair: bool = True) -> GovernanceRun:
        if isinstance(proposal, str):
            if len(proposal) > 48_000:
                raise ValueError("The governance proposal exceeds the size limit.")
            plan = GovernanceProposal.model_validate_json(proposal)
        else:
            plan = GovernanceProposal.model_validate(
                proposal.model_dump(mode="python") if isinstance(proposal, GovernanceProposal) else proposal)
        nodes = self._compile(plan)
        effects = {step.id: self._catalog[step.operator].effect_scope for step in plan.steps}
        used = {source for node in nodes for source in node.inputs.values()}
        values = {key: self._inputs[key].payload for key in sorted(used & self._inputs.keys())}
        first = run_dag(nodes, self._operations, values, scope=self._scope, cache_dir=self._cache_dir)
        rewrite = self._repair(plan, first) if repair else None
        if rewrite is None:
            return GovernanceRun(plan, first, plan, first, None, effects)
        updated = plan.model_dump(mode="python")
        for step in updated["steps"]:
            if step["id"] == rewrite["step"]:
                step["preset"] = rewrite["after"]
        final_plan = GovernanceProposal.model_validate(updated)
        second = run_dag(self._compile(final_plan), self._operations, values, scope=self._scope,
                         cache_dir=self._cache_dir, invalidate=(rewrite["step"],))
        return GovernanceRun(plan, first, final_plan, second, rewrite, effects)
