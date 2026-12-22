"""Run permission-scoped governance plans through registered, verified operations."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
import json
import marshal
from pathlib import Path
import tempfile
from types import MappingProxyType
from typing import Callable, Iterable, Literal, Mapping

from pydantic import ConfigDict, Field, JsonValue, model_validator

from .contracts import Contract, Digest, Name, Note
from .store import IntegrityError, canonical, digest


class DagScope(Contract):
    model_config = ConfigDict(frozen=True)

    organization: Note
    purpose: Note
    principal: Note
    policy_fingerprint: Digest


class DagCondition(Contract):
    input: Name
    path: tuple[str, ...] = ()
    equals: str | int | float | bool | None


class DagNode(Contract):
    id: Name
    operation: Name
    inputs: dict[Name, Name] = Field(default_factory=dict)
    config: dict[str, JsonValue] = Field(default_factory=dict)
    optional_inputs: tuple[Name, ...] = ()
    when: DagCondition | None = None

    @model_validator(mode="after")
    def verify_input_bindings(self):
        if not set(self.optional_inputs) <= self.inputs.keys():
            raise ValueError("Optional inputs must reference this node's input aliases.")
        if self.when and self.when.input not in self.inputs:
            raise ValueError("The branch condition must reference this node's input alias.")
        return self


@dataclass(frozen=True, slots=True)
class DagCheck:
    passed: bool
    evidence: dict[str, JsonValue] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DagOperation:
    """The version must cover dependencies the callable uses beyond its own body."""

    version: str
    execute: Callable[[dict[str, JsonValue], dict[str, JsonValue]], JsonValue]
    verify: Callable[[dict[str, JsonValue], dict[str, JsonValue], JsonValue], DagCheck]


NodeState = Literal["input", "executed", "reused", "skipped", "failed", "blocked"]


@dataclass(frozen=True, slots=True)
class DagNodeResult:
    state: NodeState
    fingerprint: str
    output_digest: str | None = None
    _payload: str | None = field(default=None, repr=False)
    evidence: dict[str, JsonValue] = field(default_factory=dict)
    cache: str | None = None
    reason: str | None = None

    def trace(self) -> dict:
        return {"state": self.state, "fingerprint": self.fingerprint, "output_digest": self.output_digest,
                "evidence": self.evidence, "cache": self.cache, "reason": self.reason}


@dataclass(frozen=True, slots=True)
class DagResult:
    scope_fingerprint: str
    plan_fingerprint: str
    input_fingerprints: dict[str, str]
    bindings: dict[str, dict]
    nodes: Mapping[str, DagNodeResult]

    @property
    def status(self) -> Literal["verified", "failed"]:
        return "failed" if any(node.state in {"failed", "blocked"} for node in self.nodes.values()) else "verified"

    @property
    def outputs(self) -> dict[str, JsonValue]:
        """Return verified node outputs, including internal results from an incomplete run."""
        return {key: json.loads(node._payload) for key, node in self.nodes.items() if node._payload is not None}

    def require_output(self, node: str) -> JsonValue:
        """Gate a result handed to the existing publication and approval workflow."""
        result = self.nodes.get(node)
        if self.status != "verified" or result is None or result._payload is None:
            raise IntegrityError("The governance DAG did not verify the requested output.")
        return json.loads(result._payload)

    def trace(self) -> dict:
        return {"status": self.status, "scope_fingerprint": self.scope_fingerprint,
                "plan_fingerprint": self.plan_fingerprint, "input_fingerprints": self.input_fingerprints,
                "bindings": self.bindings,
                "nodes": {key: node.trace() for key, node in self.nodes.items()}}


def _function_stamp(handler) -> tuple:
    code = getattr(handler, "__code__", None) or getattr(getattr(handler, "__call__", None), "__code__", None)
    # Version two omits reference-sharing flags that can vary with process state.
    fingerprint = sha256(marshal.dumps(code, 2)).hexdigest() if code is not None else None
    return (getattr(handler, "__module__", type(handler).__module__),
            getattr(handler, "__qualname__", type(handler).__qualname__), fingerprint)


def _operation_stamp(operation: DagOperation) -> str:
    if not operation.version.strip() or not callable(operation.execute) or not callable(operation.verify):
        raise ValueError("Registered operations require an implementation version, executor and verifier.")
    return digest([operation.version, _function_stamp(operation.execute), _function_stamp(operation.verify)])


def _payload_digest(payload: str) -> str:
    return sha256(payload.encode("utf-8")).hexdigest()


def _cached_payload(path: Path, fingerprint: str) -> str | None:
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict) or record.get("fingerprint") != fingerprint or "output" not in record:
        return None
    payload = canonical(record["output"])
    return payload if _payload_digest(payload) == record.get("output_digest") else None


def _save_checkpoint(path: Path, fingerprint: str, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(prefix=".dag-", dir=path.parent, mode="w", encoding="utf-8",
                                         delete=False) as writer:
            temporary = Path(writer.name)
            writer.write(canonical({"fingerprint": fingerprint, "output_digest": _payload_digest(payload),
                                    "output": json.loads(payload)}))
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _condition_met(condition: DagCondition, inputs: dict[str, JsonValue]) -> bool:
    if condition.input not in inputs:
        return False
    value = inputs[condition.input]
    for key in condition.path:
        if not isinstance(value, dict) or key not in value:
            raise ValueError("A configured branch condition path does not exist.")
        value = value[key]
    return type(value) is type(condition.equals) and value == condition.equals


def _verified(operation: DagOperation, input_payload: str, config: str, result: str) -> DagCheck:
    check = operation.verify(json.loads(input_payload), json.loads(config), json.loads(result))
    if not isinstance(check, DagCheck) or type(check.passed) is not bool or not isinstance(check.evidence, dict):
        raise TypeError("A governance verifier must return DagCheck with a boolean verdict and JSON evidence.")
    return DagCheck(check.passed, json.loads(canonical(check.evidence)))


def _run_node(node: DagNode, operation: DagOperation, operation_digest: str, scope_digest: str,
              upstream: dict[str, DagNodeResult], cache_dir: Path | None, invalidated: bool) -> DagNodeResult:
    bindings = {alias: upstream[source] for alias, source in node.inputs.items()}
    fingerprint = digest([1, scope_digest, node.model_dump(mode="json"), operation_digest,
                          {alias: [item.fingerprint, item.output_digest] for alias, item in bindings.items()}])
    failed = sorted(alias for alias, item in bindings.items() if item.state in {"blocked", "failed"})
    if failed:
        return DagNodeResult("blocked", fingerprint, evidence={"inputs": failed}, reason="upstream_failed")
    missing = sorted(alias for alias, item in bindings.items()
                     if item.state == "skipped" and alias not in node.optional_inputs)
    if missing:
        return DagNodeResult("skipped", fingerprint, evidence={"inputs": missing}, reason="required_branch_skipped")
    inputs = {alias: json.loads(item._payload) for alias, item in bindings.items() if item._payload is not None}
    if node.when:
        try:
            applies = _condition_met(node.when, inputs)
        except ValueError as exc:
            return DagNodeResult("failed", fingerprint, evidence={"error": type(exc).__name__},
                                 reason="invalid_condition")
        if not applies:
            return DagNodeResult("skipped", fingerprint, reason="condition_not_met")

    input_payload, config = canonical(inputs), canonical(node.config)
    path = cache_dir / (fingerprint + ".json") if cache_dir else None
    cache = "disabled" if path is None else "invalidated" if invalidated else "miss"
    if path is not None and not invalidated:
        try:
            payload = _cached_payload(path, fingerprint)
            cache = "rejected"
            if payload is not None:
                check = _verified(operation, input_payload, config, payload)
                if check.passed:
                    return DagNodeResult("reused", fingerprint, _payload_digest(payload), payload,
                                         check.evidence, "hit")
        except FileNotFoundError:
            pass
        except Exception:
            # An unreadable or unverifiable cache entry cannot authorize reuse.
            cache = "rejected"

    try:
        payload = canonical(operation.execute(json.loads(input_payload), json.loads(config)))
    except Exception as exc:
        return DagNodeResult("failed", fingerprint, evidence={"error": type(exc).__name__},
                             cache=cache, reason="execution_error")
    try:
        check = _verified(operation, input_payload, config, payload)
    except Exception as exc:
        return DagNodeResult("failed", fingerprint, evidence={"error": type(exc).__name__},
                             cache=cache, reason="verification_error")
    if not check.passed:
        return DagNodeResult("failed", fingerprint, evidence=check.evidence, cache=cache, reason="verification_failed")
    if path is not None:
        try:
            _save_checkpoint(path, fingerprint, payload)
        except OSError:
            cache = "write_failed"
    return DagNodeResult("executed", fingerprint, _payload_digest(payload), payload, check.evidence, cache)


def run_dag(nodes: Iterable[DagNode], operations: Mapping[str, DagOperation], external_inputs: Mapping[str, JsonValue],
            *, scope: DagScope, cache_dir: Path | None = None, max_workers: int = 2,
            invalidate: Iterable[str] = ()) -> DagResult:
    """Execute independent nodes in parallel, admitting only verified outputs to successors."""
    if not 1 <= max_workers <= 8:
        raise ValueError("Governance parallelism must be between one and eight workers.")
    specifications = [DagNode.model_validate(node.model_dump(mode="python")) for node in nodes]
    if not specifications:
        raise ValueError("A governance DAG requires at least one node.")
    by_id = {node.id: node for node in specifications}
    if len(by_id) != len(specifications) or by_id.keys() & external_inputs.keys():
        raise ValueError("Node names and external input names must be distinct.")
    dirty = set(invalidate)
    if missing := dirty - by_id.keys():
        raise ValueError(f"Unknown invalidation targets: {sorted(missing)}")
    registry = dict(operations)
    used = {node.operation for node in specifications}
    if missing := used - registry.keys():
        raise ValueError(f"Unregistered governance operations: {sorted(missing)}")

    dependencies = {node.id: frozenset(node.inputs.values()) for node in specifications}
    unknown = set().union(*dependencies.values()) - by_id.keys() - external_inputs.keys()
    if unknown:
        raise ValueError(f"Unknown governance input bindings: {sorted(unknown)}")
    schedule = TopologicalSorter({name: inputs & by_id.keys() for name, inputs in dependencies.items()})
    try:
        schedule.prepare()
    except CycleError as exc:
        raise ValueError("The governance DAG must be acyclic.") from exc

    stamps = {name: _operation_stamp(registry[name]) for name in used}
    scope_digest = digest(scope.model_dump(mode="json"))
    plan = [by_id[name].model_dump(mode="json") for name in sorted(by_id)]
    plan_digest = digest([plan, stamps])
    bindings = {node.id: {"operation": node.operation, "implementation_version": registry[node.operation].version,
                          "operation_fingerprint": stamps[node.operation], "inputs": node.inputs,
                          "optional_inputs": list(node.optional_inputs), "conditional": node.when is not None,
                          "config_fingerprint": digest(node.config)}
                for node in sorted(specifications, key=lambda node: node.id)}
    scope_cache = Path(cache_dir) / scope_digest if cache_dir is not None else None
    state = {}
    for name, value in external_inputs.items():
        payload = canonical(value)
        output_digest = _payload_digest(payload)
        state[name] = DagNodeResult("input", digest([name, output_digest]), output_digest, payload)
    input_fingerprints = {key: value.fingerprint for key, value in state.items()}

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        while schedule:
            ready = sorted(schedule.get_ready())
            futures = {}
            for name in ready:
                node = by_id[name]
                if dependencies[name] & dirty:
                    dirty.add(name)
                upstream = {key: state[key] for key in dependencies[name]}
                futures[name] = pool.submit(_run_node, node, registry[node.operation], stamps[node.operation],
                                            scope_digest, upstream, scope_cache, name in dirty)
            state.update((name, future.result()) for name, future in futures.items())
            schedule.done(*ready)
    return DagResult(scope_digest, plan_digest, input_fingerprints, bindings,
                     MappingProxyType({name: state[name] for name in sorted(by_id)}))
