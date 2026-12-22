"""Offline dependency, sync, reconciliation and batch adapters. No SQL, job submission or writes."""
from collections import Counter, defaultdict
from datetime import date
from graphlib import CycleError, TopologicalSorter
from itertools import groupby

from pydantic import Field

from ..contracts import Contract, Name, SourceField
from .investigation import adapter, evidence, present, rows


class Edges(Contract):
    model: Name
    parent: Name


def dependency_review(tables, params, counts):
    """Suggest plausible node columns. Never transmit, remap or invent a node ID."""
    if not counts.get("external_parents"):
        return None
    table, = tables
    references = {r["data"][params.parent] for r in table.records if present(r["data"][params.parent])}
    candidates = []
    for name, field in table.fields.items():
        if name in (params.parent, params.model) or field.type != table.fields[params.parent].type:
            continue
        values = {r["data"][name] for r in table.records}
        if not all(map(present, values)) or not references <= values:
            continue
        # Matching values alone can describe a self-loop or a longer cycle.
        graph = defaultdict(set)
        for record in table.records:
            row = record["data"]
            if present(row[params.parent]):
                graph[row[name]].add(row[params.parent])
        try:
            TopologicalSorter(graph).prepare()
        except CycleError:
            continue
        candidates.append(name)
    if candidates:
        return {"selected": params.model, "references": params.parent,
                "fully_covered_by": sorted(candidates)}
    return None


def _graph(data):
    p = data["params"]
    graph = defaultdict(set)
    for r in rows(data):
        child, parent = r[p["model"]], r[p["parent"]]
        if not present(child):
            return None
        graph[child]
        if present(parent):
            graph[child].add(parent)
            graph[parent]
    return graph


def _layers(data, preset):
    graph = _graph(data)
    if not graph:
        return None
    sorter = TopologicalSorter(graph)
    try:
        sorter.prepare()
    except CycleError:
        return None
    layers = []
    while sorter.is_active():
        ready = sorted(sorter.get_ready())
        layers.append(ready)
        sorter.done(*ready)
    return layers


def _layers_check(data, preset, output):
    graph = _graph(data)
    if not graph:
        return evidence(output, None, {"invalid": 1}, usable=False)
    children, counts = defaultdict(list), {}
    for child, parents in graph.items():
        counts[child] = len(parents)
        for parent in parents:
            children[parent].append(child)
    wave = [node for node, n in counts.items() if not n]
    expected, done = [], 0
    while wave:
        expected.append(sorted(wave))
        done += len(wave)
        batch, wave = wave, []
        for parent in batch:
            for child in children[parent]:
                counts[child] -= 1
                if counts[child] == 0:
                    wave.append(child)
    blocked = len(graph) - done
    declared = {r[data["params"]["model"]] for r in rows(data)}
    return evidence(output, None if blocked else expected, {
        "models": len(graph), "blocked": blocked, "layers": len(expected),
        "external_parents": len(graph.keys() - declared),
    }, usable=not blocked)


layers_tool = adapter("dependency_layers", "Order declared dependencies in ready waves",
                      "topological", _layers, _layers_check)


class Sync(Contract):
    connection: Name
    job: Name
    status: Name


TERMINAL = {"succeeded", "failed", "cancelled", "incomplete"}


def _jobs(data, i):
    p = data["params"]
    jobs = {}
    for r in rows(data, i):
        cid, job, status = (r[p[k]] for k in ("connection", "job", "status"))
        if (not present(cid) or not str(job).isascii() or not str(job).isdecimal()
                or not present(status) or str(job) in jobs):
            return None
        jobs[str(job)] = (cid, status)
    return jobs


def _sync(data, preset):
    before, after = _jobs(data, 0), _jobs(data, 1)
    if before is None or after is None or any(before[j][0] != after[j][0] for j in before.keys() & after.keys()):
        return None
    latest = defaultdict(list)
    for job in after.keys() - before.keys():
        latest[after[job][0]].append(job)
    out = []
    for cid in sorted({c for c, _ in [*before.values(), *after.values()]}):
        jobs = latest[cid]
        if len(jobs) != 1:
            out.append({"connection": cid, "state": "ambiguous" if jobs else "no_new_job"})
        else:
            job, = jobs
            status = after[job][1]
            out.append({"connection": cid, "job": job, "state": status if status in TERMINAL else "pending"})
    return out


def _sync_check(data, preset, output):
    old, new = _jobs(data, 0), _jobs(data, 1)
    if old is None or new is None:
        return evidence(output, None, {"invalid_job": 1}, usable=False)
    candidates = {c: [] for c, _ in [*old.values(), *new.values()]}
    for job, (cid, status) in new.items():
        if job in old:
            if old[job][0] != cid:
                return evidence(output, None, {"rebound": 1}, usable=False)
        else:
            candidates[cid].append((job, status))
    expected = []
    for cid, matches in sorted(candidates.items()):
        entry = {"connection": cid, "state": "ambiguous" if matches else "no_new_job"}
        if len(matches) == 1:
            job, status = matches[0]
            entry.update(job=job, state=status if status in TERMINAL else "pending")
        expected.append(entry)
    counts = Counter(row["state"] for row in expected)
    return evidence(output, expected, {"connections": len(expected), **counts})


sync_tool = adapter("reconcile_sync", "Resolve one new job per connection from before and after journals",
                    "journal", _sync, _sync_check)


class Reconcile(Contract):
    group: Name = Field(description="First input: key that defines the groups under audit.")
    amount: Name = Field(description="First input: integer measure to sum for the audit, after any required calculation.")
    output_group: Name = Field(description="Second input: reported group key.")
    output_count: Name = Field(description="Second input: reported number of detail rows per group.")
    output_sum: Name = Field(description="Second input: reported total of the audited measure per group.")


def _totals(data, preset):
    p = data["params"]
    expected, actual = defaultdict(lambda: [0, 0]), {}
    for row in rows(data):
        if row[p["amount"]] is None:
            return None
        item = expected[row[p["group"]]]
        item[0] += 1
        item[1] += row[p["amount"]]
    for row in rows(data, 1):
        k = row[p["output_group"]]
        if k in actual:
            return None
        actual[k] = [row[p["output_count"]], row[p["output_sum"]]]
    common = expected.keys() & actual.keys()
    counts = {"missing": len(expected.keys() - actual.keys()), "unexpected": len(actual.keys() - expected.keys()),
              "count_mismatch": sum(expected[k][0] != actual[k][0] for k in common),
              "sum_mismatch": sum(expected[k][1] != actual[k][1] for k in common)}
    return {"passed": not any(counts.values()), **counts}


def _totals_check(data, preset, output):
    p = data["params"]
    counts = dict.fromkeys(("missing", "unexpected", "count_mismatch", "sum_mismatch"), 0)
    source, actual = rows(data), rows(data, 1)
    frequency = Counter(r[p["group"]] for r in source)
    sums = Counter()
    for r in source:
        if r[p["amount"]] is None:
            return evidence(output, None, {"missing_amount": 1}, usable=False)
        sums[r[p["group"]]] += r[p["amount"]]
    seen = set()
    for r in actual:
        k = r[p["output_group"]]
        if k in seen:
            return evidence(output, None, {"duplicate_group": 1}, usable=False)
        seen.add(k)
        if k not in frequency:
            counts["unexpected"] += 1
        else:
            counts["count_mismatch"] += int(frequency[k] != r[p["output_count"]])
            counts["sum_mismatch"] += int(sums[k] != r[p["output_sum"]])
    counts["missing"] = sum(k not in seen for k in frequency)
    return evidence(output, {"passed": not any(counts.values()), **counts}, counts)


totals_tool = adapter("reconcile_totals", "Full outer group count and integer sum comparison",
                      "full", _totals, _totals_check)


class Balance(Contract):
    account: Name
    day: Name
    amount: Name
    target: Name


def balance_field(tables, p):
    return {p.target: SourceField(type="integer", path=(p.target,))}


def _transactions(data):
    p = data["params"]
    for r in rows(data):
        account, day, amount = r[p["account"]], r[p["day"]], r[p["amount"]]
        if not present(account) or not day or amount is None or date.fromisoformat(day).isoformat() != day:
            raise ValueError
        yield account, day, amount


def _balance(data, preset):
    daily = defaultdict(int)
    try:
        for key, day, amount in _transactions(data):
            daily[key, day] += amount
    except ValueError:
        return None
    current = Counter()
    for key, day in sorted(daily):
        current[key] += daily[key, day]
        if not -(2**63) <= current[key] < 2**63:
            return None
        daily[key, day] = current[key]
    p = data["params"]
    return [{**r, p["target"]: daily[r[p["account"]], r[p["day"]]]} for r in rows(data)]


def _balance_check(data, preset, output):
    p = data["params"]
    try:
        transactions = list(_transactions(data))
    except ValueError:
        return evidence(output, None, {"invalid_transaction": 1}, usable=False)
    expected = rows(data)
    total = 0
    last = None
    ordered = sorted(enumerate(transactions), key=lambda t: t[1][:2])
    groups = 0
    for (account, _), entries in groupby(ordered, key=lambda t: t[1][:2]):
        group = list(entries)
        total = (total if account == last else 0) + sum(item[2] for _, item in group)
        if not -(2**63) <= total < 2**63:
            return evidence(output, None, {"overflow": 1}, usable=False)
        for i, _ in group:
            expected[i] = {**expected[i], p["target"]: total}
        groups += 1
        last = account
    return evidence(output, expected, {"rows": len(expected), "account_days": groups})


balance_tool = adapter("daily_balance", "Append cumulative account closing balance on each transaction",
                       "daily", _balance, _balance_check, effect="transform")
