"""Run the Nexus workbench with entirely synthetic cross-industry examples."""

import argparse
import csv
import json
import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from random import Random

import polars as pl
import uvicorn
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from .api import Actor, Settings, create_app
from .contracts import Equality, Proposal, Source, Standard, TargetField
from .demo import verified_response
from .model import ChatModel, ModelResult


@dataclass(frozen=True)
class Example:
    id: str
    title: str
    domain: str
    primary: str
    lookup: str
    formats: tuple[str, str]
    raw_columns: tuple[str, str, str, str, str]
    lookup_key: str
    lookup_label: str
    labels: tuple[str, str, str]
    categories: tuple[str, ...]
    state: str
    magnitude: int
    ambiguous: bool = False

    @property
    def purpose(self):
        return self.id + "-analysis"

    @property
    def standard_ref(self):
        return self.id + "@1"

    @property
    def sources(self):
        return self.primary, self.lookup

    @property
    def requirement(self):
        dimension, metric, identity = self.labels
        return f"整理每笔{identity}的日期、{dimension}和{metric}，只保留{self.state}状态，每笔一行，用于{self.title}。"

    def standard(self):
        dimension, metric, identity = self.labels
        return Standard(
            ref=self.standard_ref, dataset=self.id, title=self.title,
            description=f"{self.domain}的{identity}级数据。按日期和{dimension}查看{metric}。",
            row_grain=f"每笔{identity}一行", primary_key="record_id",
            fields=(
                TargetField(id="record_id", type="text", semantic="record-identifier", description=identity + "编号"),
                TargetField(id="event_date", type="text", semantic="event-date", description="日期"),
                TargetField(id="group_name", type="text", semantic="group-name", description=dimension),
                TargetField(id="quantity", type="integer", semantic=self.raw_columns[3], description=metric, minimum=0),
                TargetField(id="record_state", type="text", semantic="event-state", description="状态",
                            values=(self.state, "待处理")),
            ),
            required_filters=(Equality(field="record_state", equals=self.state),),
        )


EXAMPLES = (
    Example("industry", "工厂产量分析", "制造", "production_log", "workshop_catalog", ("parquet", "tsv"),
            ("lot", "check_day", "cell", "good_units", "phase"), "cell_id", "shop_name",
            ("车间", "合格产量", "生产批次"), ("总装", "精加工", "表面处理", "成品检测"), "已验收", 190),
    Example("enterprise", "企业采购分析", "企业采购", "purchase_ledger", "supplier_catalog", ("sqlite", "csv"),
            ("voucher", "paid_day", "vendor_ref", "total_cny", "payment_state"), "vendor_key", "market_segment",
            ("供应商类别", "采购金额（元）", "付款凭证"), ("办公与行政", "信息服务", "生产物料", "运输服务"), "已付款", 2400),
    Example("hospital", "医院门诊运营", "非临床门诊运营", "appointment_slots", "clinic_directory", ("sqlite", "ndjson"),
            ("slot_ref", "work_day", "clinic_ref", "attended", "slot_state"), "unit_current", "section_name",
            ("科室", "到诊人数", "预约时段"), ("全科门诊", "眼科门诊", "口腔门诊", "体检中心"), "已结束", 29, True),
    Example("transit", "公交客流分析", "公共交通", "trip_counts", "route_directory", ("parquet", "ndjson"),
            ("trip_code", "service_day", "route_key", "boardings", "trip_state"), "line_code", "route_name",
            ("线路", "上车人数", "发车班次"), ("环城 2 路", "滨河 6 路", "中心 18 路", "北站 31 路", "大学城 72 路"),
            "已运营", 54),
)


def data_for(example: Example) -> tuple[list[dict], list[dict]]:
    sequence, when, foreign, amount, status = example.raw_columns
    keys = [example.id[0].upper() + str(i + 21) for i in range(len(example.categories))]
    directory = [{example.lookup_key: key, example.lookup_label: label}
                 for key, label in zip(keys, example.categories, strict=True)]
    if example.ambiguous:
        for i, row in enumerate(directory):
            row["unit_historical"] = keys[(i + 1) % len(keys)]
    random = Random(example.id)
    records = []
    for day in range(14):
        for i in range(7):
            value = max(1, example.magnitude + (example.magnitude // 4) * (day % 5 - 2)
                        + random.randint(-example.magnitude // 2, example.magnitude // 2))
            records.append({sequence: example.id[0].upper() + f"-{day + 1:02d}{i + 1:02d}",
                            when: (date(2026, 11, 1) + timedelta(days=day)).isoformat(),
                            foreign: keys[(i + day) % len(keys)], amount: value,
                            status: "待处理" if (day * 7 + i) % 13 == 0 else example.state})
    return records, directory


def write_source(root: Path, source_id: str, connector: str, rows: list[dict]) -> Source:
    path = root / (source_id + "." + connector)
    if not path.exists():
        if connector == "sqlite":
            with closing(sqlite3.connect(path)) as db, db:
                cols = [name + (" INTEGER" if isinstance(value, int) else " TEXT") for name, value in rows[0].items()]
                db.execute("CREATE TABLE records (" + ", ".join(cols) + ")")
                placeholders = ", ".join("?" for _ in cols)
                db.executemany("INSERT INTO records VALUES (" + placeholders + ")", [tuple(row.values()) for row in rows])
        elif connector == "parquet":
            pl.DataFrame(rows).write_parquet(path)
        elif connector == "ndjson":
            path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
        else:
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(rows[0]), delimiter="\t" if connector == "tsv" else ",")
                writer.writeheader()
                writer.writerows(rows)
    return Source(id=source_id, connector=connector, location=str(path), table="records" if connector == "sqlite" else None)


class DemoPlanner:
    """Known proposals for a reproducible local showcase, visibly labelled as offline."""

    def propose(self, context: dict) -> ModelResult:
        example = next(item for item in EXAMPLES if item.purpose == context["purpose_ref"])
        standard = example.standard()
        identity, when, left_key, quantity, status = example.raw_columns
        clarifications = context.get("expert_clarifications", [])
        chosen = next((reply["selected_candidate"] for reply in reversed(clarifications) if reply["selected_candidate"]), None)
        right_key = chosen.rsplit(".", 1)[-1] if chosen else ("unit_historical" if example.ambiguous else example.lookup_key)
        mappings = {
            target: {"source": source, "field": field, "operator": "copy", "reason": reason}
            for target, source, field, reason in (
                ("record_id", example.primary, identity, "业务记录编号"),
                ("event_date", example.primary, when, "来源记录日期"),
                ("group_name", example.lookup, example.lookup_label, "目录中的业务分组名称"),
                ("quantity", example.primary, quantity, "和交付指标单位一致"),
                ("record_state", example.primary, status, "原始状态字段"),
            )
        }
        return ModelResult(Proposal.model_validate({
            "standard_ref": standard.ref, "standard_reason": "与需求的指标、范围和行粒度一致。",
            "objective": example.requirement, "row_grain": standard.row_grain,
            "filters": [item.model_dump() for item in standard.required_filters], "mappings": mappings,
            "join": {"left": {"source": example.primary, "field": left_key},
                     "right": {"source": example.lookup, "field": right_key}, "cardinality": "many_to_one",
                     "reason": "临时候选，需专家澄清。" if example.ambiguous and not clarifications else "业务标识匹配。"},
            "questions": [],
        }), {"mode": "fixture", "returned_model": "offline-workbench-fixture"})


def setup_demo(state_dir: Path, *, live: bool = False):
    state_dir.mkdir(parents=True, exist_ok=True)
    inputs = state_dir / "sources"
    inputs.mkdir(exist_ok=True)
    sources = []
    for case in EXAMPLES:
        data = data_for(case)
        sources.extend(write_source(inputs, name, connector, rows)
                       for name, connector, rows in zip(case.sources, case.formats, data, strict=True))
    tokens = {role: secrets.token_urlsafe(24) for role in ("requester", "reviewer", "approver")}
    purposes = tuple(case.purpose for case in EXAMPLES)
    actors = {token: Actor(name, role, purposes if role == "requester" else ()) for (role, token), name in
              zip(tokens.items(), ("data-analyst", "domain-expert", "delivery-owner"), strict=True)}
    app = create_app(Settings(
        state=state_dir / ("live.sqlite" if live else "offline.sqlite"), sources=tuple(sources),
        standards=tuple(example.standard() for example in EXAMPLES), actors=actors, default_sources=EXAMPLES[-1].sources,
        default_purpose=EXAMPLES[-1].purpose, model=ChatModel.from_env() if live else DemoPlanner(), sample_values=True,
    ))

    @app.get("/demo/catalog", include_in_schema=False)
    def demo_catalog():
        return JSONResponse(
            {"mode": "live" if live else "fixture", "roles": tokens,
             "examples": [{"title": case.title, "purpose": case.purpose, "sources": case.sources,
                           "requirement": case.requirement} for case in EXAMPLES]},
            headers={"Cache-Control": "no-store"},
        )

    return app, tokens


def authorized_demo(client: TestClient, tokens: dict, example: Example, *, label: str = "seed") -> dict:
    headers = {role: {"Authorization": "Bearer " + token} for role, token in tokens.items()}
    created = verified_response(client.post("/v1/runs", json={"requirement": example.requirement,
                                "source_refs": example.sources, "purpose_ref": example.purpose},
                                headers={**headers["requester"], "Idempotency-Key": label + "-" + example.id}), 201)
    if created["state"] == "released":
        return created
    if created["state"] != "needs_mapping_review":
        raise RuntimeError(created.get("error", created["state"]))
    if created["model_proposal"]["standard_ref"] != example.standard_ref:
        raise RuntimeError("Model selected an unintended standard.")
    path = "/v1/runs/" + created["id"]
    pending = created["questions"]
    original = created
    if pending:
        answers = []
        for question in pending:
            if question["kind"] == "association":
                best = next((option for option in question["options"] if option["right"]["field"] == example.lookup_key), None)
                if best is None:
                    raise RuntimeError("The correct key is missing from the expert options.")
                answers.append({"question_id": question["id"], "candidate": best["id"],
                                "answer": f"业务目录使用 {example.lookup_key} 对应当期记录。历史编号只用于旧系统查询。"})
            else:
                answers.append({"question_id": question["id"],
                                "answer": f"按已登记标准的粒度、状态和原始单位交付。{example.lookup_key} 是当前目录标识。"})
        created = verified_response(client.post(path + "/clarifications", headers=headers["reviewer"],
                                    json={"plan_digest": created["plan_digest"], "revision": created["revision"],
                                          "answers": answers}))
    approved = verified_response(client.post(path + "/decisions", headers=headers["reviewer"], json={
        "kind": "mapping", "decision": "approve", "plan_digest": created["plan_digest"],
        "confirmed_joins": [item["id"] for item in created["join_review"]],
        "note": "合成样例复核，核实当期业务键及字段口径。",
    }))
    if approved["state"] != "awaiting_release":
        raise RuntimeError(approved["state"])
    version = approved["version"]
    endpoint = f"/v1/datasets/{version['dataset']}/versions/{version['id']}/artifacts/"
    purpose = {"purpose_ref": example.purpose}
    assert client.get(endpoint + "data", headers=headers["requester"], params=purpose).status_code == 403
    replay = verified_response(client.post(path + "/replay", headers=headers["requester"]))
    assert replay["matches"] and replay["model_calls"] == 0
    released = verified_response(client.post(path + "/decisions", headers=headers["approver"],
                                 json={"kind": "release", "decision": "approve", "version": version["id"],
                                       "purpose_ref": example.purpose, "content_digest": version["content_digest"],
                                       "note": "允许对合成分析样例生成图表。"}))
    dataset = verified_response(client.get(endpoint + "data", headers=headers["requester"], params=purpose))
    rows, lookup = data_for(example)
    key, when, foreign, measure, status = example.raw_columns
    names = {row[example.lookup_key]: row[example.lookup_label] for row in lookup}
    truth = {row[key]: {"record_id": row[key], "event_date": row[when], "group_name": names[row[foreign]],
                        "quantity": row[measure], "record_state": row[status]}
             for row in rows if row[status] == example.state}
    assert {row["record_id"]: row for row in dataset} == truth
    return {**released, "verification": {"initial_model": original["model"], "initial_questions": len(pending),
                                         "rows": len(dataset), "replay": replay}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=Path(".runtime/workbench"))
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--verify", type=Path, help="Verify all synthetic examples and write evidence to a new JSON file.")
    args = parser.parse_args()
    app, tokens = setup_demo(args.state_dir, live=args.live)
    if args.verify or not args.live:
        with TestClient(app) as client:
            results = [authorized_demo(client, tokens, case) for case in EXAMPLES]
        if args.verify:
            with args.verify.open("x", encoding="utf-8") as stream:
                json.dump(results, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            print(f"Verified {len(results)} examples with {'live' if args.live else 'fixture'} planning.")
            return
    print(f"Open http://127.0.0.1:{args.port}/workspace?demo=1", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, ws="none")


if __name__ == "__main__":
    main()
