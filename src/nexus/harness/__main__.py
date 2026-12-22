"""Run only synthetic, in-memory cases. No model, credentials or external writes."""
import argparse
import json
from pathlib import Path

from ..contracts import Snapshot, SourceField
from ..governance_dag import DagScope
from ..store import digest
from .contracts import Lookup, Summary, TableTask
from .tables import run_table


def example(variant="local_ids"):
    def snapshot(source, names, rows):
        return Snapshot(source=source, connector="csv", resource="synthetic",
                        fields={k: SourceField(type="text", path=(k,)) for k in names},
                        records=[{"data": dict(zip(names, row, strict=True))} for row in rows])

    base = snapshot("orders", ("order", "customer", "site", "day", "amount"),
                    [("o1", "1", "A", "2026/12/15", "120"), ("o2", "2", "B", "16.12.2026", "90")])
    rows = [("1", "A", "silver"), ("2", "B", "gold")]
    if variant == "local_ids":
        rows.append(("1", "C", "bronze"))
    elif variant == "ambiguous":
        rows.append(("1", "A", "bronze"))
    elif variant == "wrong_site":
        rows[0] = ("1", "C", "bronze")
    elif variant != "unique":
        raise ValueError(variant)
    reference = snapshot("master", ("id", "branch", "tier"), rows)
    lookup = Lookup(keys=({"left": "customer", "right": "id"}, {"left": "site", "right": "branch"}),
                    value="tier", target="level")
    return base, reference, lookup


def grants():
    allowed = frozenset({"read_frozen", "transform"})
    writable = frozenset({"level", "day"})
    scope = DagScope(organization="demo", purpose="measurement", principal="local",
                     policy_fingerprint=digest([sorted(allowed), sorted(writable)]))
    return dict(scope=scope, allowed=allowed, writable=writable)


def scenarios():
    base, ref, lookup = example()
    yield "combined", "规范日期，再按客户和网点补齐等级", TableTask(date_column="day", lookup=lookup), base, ref, 8
    yield "normal", "补齐客户等级，允许先试单键", TableTask(lookup=lookup), base, ref, 8
    yield "tight", "同一批订单，只用两步补齐等级", TableTask(lookup=lookup), base, ref, 2
    for variant, title in [("unique", "核对唯一客户号并补齐等级"), ("wrong_site", "核对跨网点的可疑匹配"),
                           ("ambiguous", "处理网点内重复的客户档案")]:
        base, ref, lookup = example(variant)
        yield variant, title, TableTask(lookup=lookup), base, ref, 8
    base, ref, lookup = example("unique")
    yield "profile", "查看每列缺失数与不同值数", TableTask(), base, None, 8
    yield "dates", "只统一订单日期格式", TableTask(date_column="day"), base, None, 8
    yield "discovery", "查找可能关联的列对，暂不合并", TableTask(discover=True), base, ref, 8
    amounts = base.model_copy(deep=True)
    amounts.fields["amount"].type = "integer"
    for row in amounts.records:
        row["data"]["amount"] = int(row["data"]["amount"])
    amounts.records.append({"data": {**amounts.records[0]["data"], "order": "o3", "amount": 30}})
    summary = TableTask(lookup=lookup, summary=Summary(group="level", sum_integer="amount"))
    yield "totals", "按客户等级汇总订单数及金额", summary, amounts, ref, 8
    prior = amounts.model_copy(deep=True, update={"source": "previous"})
    prior.records[0]["data"]["amount"] = 100
    prior.records[2]["data"]["order"] = "o4"
    yield "batch", "找出本批新增、移除与修改的订单", TableTask(compare_by="order"), amounts, prior, 8
    base.fields["recorded"] = SourceField(type="text", path=("recorded",))
    base.records[0]["data"]["recorded"] = "silver"
    base.records[1]["data"]["recorded"] = None
    merge = TableTask(lookup=lookup.model_copy(update={"corroborate": "recorded"}))
    yield "fusion", "保留一致的等级，补上空缺", merge, base, ref, 8
    other = base.model_copy(deep=True)
    other.records[0]["data"]["recorded"] = "gold"
    yield "conflict", "识别两处来源的等级冲突", merge, other, ref, 8


def demonstrations():
    for case, title, task, base, ref, budget in scenarios():
        result = run_table(task, base, ref, max_steps=budget, **grants())
        sources = {s.source: [r["data"] for r in s.records] for s in (base, ref) if s}
        yield {"case": case, "title": title, "sources": sources, "budget": budget,
               "task": task.model_dump(mode="json", exclude_defaults=True),
               "status": result.status, "reason": result.reason, "steps": result.trace, "output": result.value}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html", type=Path, help="Generate an offline walkthrough using only synthetic data.")
    args = parser.parse_args()
    results = list(demonstrations())
    if args.html:
        from .report import render
        args.html.write_text(render(results), encoding="utf-8")
    for row in results:
        path = " → ".join(f"{s['tool']}[{s['preset']}]" for s in row["steps"])
        print(row["case"], row["status"], path, json.dumps(row["output"], ensure_ascii=False))


if __name__ == "__main__":
    main()
