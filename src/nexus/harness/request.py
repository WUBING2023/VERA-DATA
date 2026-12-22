"""Optional natural-language front end over a finite menu of authorized table tasks."""
from collections.abc import Mapping
from dataclasses import dataclass

from ..contracts import Snapshot
from ..model import ModelError
from .runtime import Result
from .tables import TableTask, run_table


@dataclass(frozen=True)
class Option:
    """Trusted host supplies user-visible semantics and a pre-bound task."""
    description: str
    task: TableTask


def select_goal(requirement: str, menu: Mapping[str, str], policy) -> str | Result:
    """Route before loading any snapshot. Expose only approved descriptions to the model."""
    if not requirement.strip() or len(requirement) > 4000 or not 1 <= len(menu) <= 32:
        raise ValueError("Expected a bounded request and a nonempty approved menu.")
    identifiers = {f"goal{i}": name for i, name in enumerate(menu)}
    context = {"goal": "Choose the exact approved goal for the user request. If ambiguous, review.",
               "request": requirement, "actions": {k: menu[name] for k, name in identifiers.items()}}
    try:
        choice = policy(context)
    except ModelError:
        return Result("review", "model_unavailable", [])
    if choice == "review":
        return Result("review", "clarify_goal", [])
    if not isinstance(choice, str) or choice not in identifiers:
        return Result("blocked", "invalid_goal", [])
    name = identifiers[choice]
    if list(menu.values()).count(menu[name]) > 1:
        return Result("review", "ambiguous_goal", [])
    return name


def for_goal(policy, description):
    """Carry approved intent through later decisions without replaying free-form input."""
    def choose(context):
        return policy({**context, "approved_goal": description})
    return choose


def run_request(requirement: str, options: Mapping[str, Option], base: Snapshot,
                reference: Snapshot | None = None, *, policy, scope, allowed, writable, max_steps=8):
    """One intent decision, then a bounded sequence of tool decisions."""
    name = select_goal(requirement, {k: o.description for k, o in options.items()}, policy)
    if isinstance(name, Result):
        return name
    chosen = options[name]
    result = run_table(chosen.task, base, reference if chosen.task.needs_reference else None, scope=scope,
                       allowed=allowed, writable=writable, policy=for_goal(policy, chosen.description),
                       max_steps=max_steps)
    return Result(result.status, result.reason,
                  [{"goal": name, "description": chosen.description}, *result.trace], result.value)
