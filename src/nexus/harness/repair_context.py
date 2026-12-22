"""Bounded retries with host-confirmed facts only. Every attempt remains in the audit."""
from ..store import canonical, digest


def coverage(aliases, origins, needed, *, exclusive, minimum):
    seen = set(origins)
    return dict(missing=sorted(aliases[t] for t in needed - seen if t in aliases),
                outside=sorted(aliases[t] for t in seen - needed if exclusive and t in aliases),
                used=sorted(aliases[t] for t in seen if t in aliases), minimum=minimum)


def source_advice(details):
    if details["outside"]:
        return "An exclusive source scope applies. Remove the listed outside sources. Never infer a wider grant."
    return (
        "The read omits required sources. Identify what each contributes to the requested "
        "population, filters, measures or grouping. Anchor qualifying keys to the population "
        "table. For eligibility use one row per complete key. Reduce independent repeating "
        "details separately before joining so eligible amounts cannot multiply. Group by the "
        "requested final dimension after any lookup. No dummy joins. Abstain if unsupported."
    )


class RepairContext:
    """On an exact duplicate, remove failed SQL without rewarding or erasing it.

    Keep the original policy, request, allowed catalog and measured reason for
    this exact rejected action. A retry after A, B, A must not blame B for A.
    """

    def __init__(self, ask):
        self.ask = ask
        self.diagnostics = {}

    def __call__(self, messages, feedback):
        if len(messages) < 4 or messages[-2]["role"] != "assistant":
            return self.ask([*messages[:-1], {"role": "user", "content": canonical(feedback)}])
        key = digest(messages[-2]["content"])
        repeated = feedback.get("repeated_problem")
        if not repeated:
            self.diagnostics[key] = dict(feedback)
        elif repeated in {"source_coverage", "identity_scope", "measurement_conflict"}:
            previous = self.diagnostics.get(key, {})
            if previous.get("status") == repeated and (repeated != "measurement_conflict" or
                    previous.get("measurement", {}).get("check") == "output_group"):
                # Avoid carrying SQL text, raw cells or driver messages in the fresh request.
                allowed = ("identity_check", "measured_paths", "measurement", "source_check",
                           "instruction", "resolution", "filter_checks", "metric_scope")
                clean = {k: previous[k] for k in allowed if k in previous}
                clean.update(status=repeated, remaining_calls=feedback.get("remaining_calls"),
                             action="Replan from the original request. The previous approach was rejected twice.")
                if feedback.get("expanded_catalog"):
                    clean["expanded_catalog"] = feedback["expanded_catalog"]
                return self.ask([*messages[:2], {"role": "user", "content": canonical(clean)}])
        return self.ask([*messages[:-1], {"role": "user", "content": canonical(feedback)}])
