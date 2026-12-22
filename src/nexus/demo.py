"""Start Nexus on loopback with synthetic sources, or verify the full API flow."""

import argparse
import csv
import hashlib
import json
import os
import secrets
import socket
import time
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from threading import Thread
from uuid import UUID, uuid4

import httpx
import uvicorn

from .api import Actor, Planner, Settings, create_app
from .fixtures import DATASET, PAID_STANDARD, PURPOSE, REQUIREMENT, customer_directory, seed_orders, sources, standards
from .model import ChatModel, ModelError
from .store import digest


@contextmanager
def http_service(app):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning", ws="none"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True, name="nexus-http")
        thread.start()
        deadline = time.monotonic() + 8
        try:
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("Nexus API 启动失败。")
                time.sleep(0.02)
            yield url
        finally:
            server.should_exit = True
            thread.join(timeout=7)


class CountedPlanner:
    def __init__(self, planner: Planner | None):
        self.planner = planner
        self.calls = 0

    def propose(self, context):
        self.calls += 1
        if self.planner is None:
            raise ModelError("离线复核使用已保存的模型计划。")
        return self.planner.propose(context)


def settings(directory, customer_url, planner, tokens):
    order_file = directory / "orders.sqlite"
    seed_orders(order_file)
    return Settings(
        state=directory / "nexus.sqlite",
        sources=sources(order_file, customer_url), standards=standards(),
        actors={
            tokens["analyst"]: Actor("analyst", "requester", (PURPOSE, "other-analysis")),
            tokens["mapping"]: Actor("mapping-reviewer", "reviewer"),
            tokens["release"]: Actor("release-approver", "approver"),
            tokens["outsider"]: Actor("other-analyst", "requester", (PURPOSE,)),
        },
        default_sources=("orders", "customer_profiles"),
        default_purpose=PURPOSE, model=planner,
    )


def verified_response(response, expected=200):
    if response.status_code != expected:
        raise AssertionError(f"{response.request.method} {response.request.url.path}: "
                             f"expected {expected}, received {response.status_code}: {response.text[:400]}")
    return response.json()


def verify(
    directory: Path, planner: Planner | None, mode: str, *,
    resume: UUID | None = None, review_note: str | None = None,
) -> dict:
    if resume is None:
        directory.mkdir(parents=True, exist_ok=False)
    elif not (directory / "nexus.sqlite").is_file():
        raise FileNotFoundError("未找到要续跑的验收状态库。")
    expected_new_calls = 1 if resume is None else 0
    counted = CountedPlanner(planner)
    tokens = {key: secrets.token_urlsafe(24) for key in ("analyst", "mapping", "release", "outsider")}
    analyst, reviewer, approver, outsider = (
        {"Authorization": f"Bearer {tokens[key]}"} for key in ("analyst", "mapping", "release", "outsider")
    )
    with customer_directory() as (customer_url, stop_source):
        app = create_app(settings(directory, customer_url, counted, tokens))
        source_hash = hashlib.sha256((directory / "orders.sqlite").read_bytes()).hexdigest()
        with http_service(app) as nexus_url, httpx.Client(base_url=nexus_url, trust_env=False, timeout=85) as client:
            available = verified_response(client.get("/v1/standards", headers=analyst))
            assert len(available) == 2
            start_headers = {**analyst, "Idempotency-Key": "synthetic-paid-orders"}
            body = {"requirement": REQUIREMENT}
            if resume is None:
                plan = verified_response(client.post("/v1/runs", headers=start_headers, json=body), 201)
            else:
                plan = verified_response(client.get(f"/v1/runs/{resume}", headers=analyst))
            if plan["state"] == "failed":
                raise RuntimeError(plan["error"])
            assert plan["state"] == "needs_mapping_review" and plan["model"]["mode"] == mode
            assert plan["dataset_spec"]["standard_ref"] == PAID_STANDARD, plan["model_proposal"]
            assert plan["model_proposal"]["join"]["right"]["field"] == "billing_key", plan["join_evidence"]
            if plan["issues"]:
                if plan["issues"] != plan["model_proposal"]["questions"] or not review_note:
                    raise RuntimeError(f"运行 {plan['id']} 等待复核。{plan['issues']}")
            assert {source["connector"] for source in plan["profiles"]} == {"sqlite", "http-json"}
            evidence = [candidate for candidate in plan["join_evidence"]
                        if candidate["left"]["source"] == "orders"]
            assert len(evidence) == 2 and {candidate["matches"] for candidate in evidence} == {11}
            assert {candidate["namespace_matches"] for candidate in evidence} == {True, False}

            path = "/v1/runs/" + plan["id"]
            decisions = path + "/decisions"
            repeated = verified_response(client.post("/v1/runs", headers=start_headers, json=body), 201)
            assert repeated["id"] == plan["id"] and counted.calls == expected_new_calls
            assert client.post("/v1/runs", headers=start_headers,
                               json={"requirement": "不同的业务需求"}).status_code == 409
            mapping = {
                "kind": "mapping", "decision": "approve", "plan_digest": plan["plan_digest"],
                "note": review_note or "复核字段、状态码表和金额单位。当前账单号命名空间与样本基数均通过。",
            }
            if plan["issues"]:
                mapping["replacement"] = {**plan["model_proposal"], "questions": []}
            assert client.post(decisions, headers=analyst, json=mapping).status_code == 403
            assert client.post(decisions, headers=reviewer,
                               json={**mapping, "plan_digest": "0" * 64}).status_code == 409
            weak = deepcopy(plan["model_proposal"])
            weak["join"]["right"]["field"] = "legacy_key"
            weak["questions"] = []
            assert client.post(decisions, headers=reviewer,
                               json={**mapping, "replacement": weak}).status_code == 422
            reviewed = verified_response(client.post(decisions, headers=reviewer, json=mapping))
            assert reviewed["state"] == "awaiting_release"
            quality = reviewed["quality"]
            assert [quality[key] for key in ("source_records", "accepted", "filtered", "quarantined",
                                            "duplicates_removed")] == [12, 4, 1, 6, 1]
            assert quality["passed"] and all(quality["recheck"].values())

            prefix = f"/v1/datasets/{DATASET}/versions/{reviewed['version']['id']}/artifacts/"
            purpose = {"purpose_ref": PURPOSE}
            assert client.get(prefix + "data", headers=analyst, params=purpose).status_code == 403
            stop_source()
            try:
                with httpx.Client(trust_env=False, timeout=2) as disconnected:
                    disconnected.get(customer_url)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                pass
            else:
                raise AssertionError("The source was reachable during replay.")
            replayed = verified_response(client.post(path + "/replay", headers=analyst))
            assert replayed["matches"] and replayed["model_calls"] == 0 and counted.calls == expected_new_calls
            assert replayed["input_snapshots"] == plan["inputs"]

            release = {
                "kind": "release", "decision": "approve", "version": reviewed["version"]["id"],
                "content_digest": reviewed["version"]["content_digest"], "purpose_ref": PURPOSE,
                "note": "批准此数据集版本用于内部订单分析。",
            }
            assert client.post(decisions, headers=reviewer, json=release).status_code == 403
            assert client.post(decisions, headers=approver,
                               json={**release, "version": str(uuid4())}).status_code == 409
            released = verified_response(client.post(decisions, headers=approver, json=release))
            assert released["state"] == "released"
            assert client.get(prefix + "data", headers=outsider, params=purpose).status_code == 403
            assert client.get(prefix + "data", headers=analyst,
                              params={"purpose_ref": "other-analysis"}).status_code == 403
            assert client.get(prefix + "data", params=purpose).status_code == 401
            artifacts = {
                name: verified_response(client.get(prefix + name, headers=analyst, params=purpose))
                for name in ("data", "dictionary", "quality", "lineage", "manifest")
            }
            assert artifacts["data"] == [
                {"order_id": order, "payment_status": "paid", "amount_cny": amount, "customer_tier": tier}
                for order, amount, tier in (
                    ("O100", "123.45", "gold"), ("O101", "66.00", "silver"),
                    ("O102", "25.99", "gold"), ("O103", "4.99", "bronze"),
                )
            ]
            assert all(len(row["inputs"]) == 2 for row in artifacts["lineage"]["rows"])
            assert len(artifacts["lineage"]["columns"]) == 4
            content = {key: value for key, value in artifacts.items() if key != "manifest"}
            assert digest(content) == released["version"]["content_digest"] == replayed["content_digest"]
            audits = verified_response(client.get(path + "/audit", headers=approver))
            assert len([event for event in audits if event.get("result") == "allowed"]) == 5
            assert any(event.get("reason") == "purpose_mismatch" for event in audits)
            assert counted.calls == expected_new_calls
            assert hashlib.sha256((directory / "orders.sqlite").read_bytes()).hexdigest() == source_hash

    evidence = {
        "mode": mode, "status": "passed", "run_id": plan["id"], "requirement": REQUIREMENT,
        "standards_available": [item["ref"] for item in available], "model": plan["model"],
        "model_calls": 1, "new_model_calls": counted.calls, "sources": plan["inputs"],
        "connector_types": ["sqlite", "http-json"],
        "orders_source_file_sha256": source_hash,
        "standard": released["dataset_spec"]["standard_ref"], "join_evidence": evidence,
        "approved_plan_digest": released["approved_plan_digest"], "quality": quality,
        "model_questions": plan["model_proposal"]["questions"], "mapping_review": released["review"],
        "replay": {**replayed, "http_source_stopped": True},
        "version": released["version"], "release": released["release"],
        "checks": ["idempotent start", "idempotency conflict", "mapping role separation", "stale mapping",
                   "misleading key rejected", "pre-approval read denied", "offline replay",
                   "release role separation", "wrong-version approval rejected", "other subject denied",
                   "wrong purpose denied", "unauthenticated read denied", "authorized artifacts",
                   "source row and column lineage", "artifact digest and audit"],
    }
    for name, value in {**artifacts, "run": released, "audit": audits, "acceptance": evidence}.items():
        (directory / f"{name}.json").write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with (directory / "dataset.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, [field["id"] for field in artifacts["dictionary"]["fields"]])
        writer.writeheader()
        writer.writerows(artifacts["data"])
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("verify", help="Run the complete synthetic workflow against a real model API")
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--resume", type=UUID, help="Resume a saved run awaiting mapping review")
    run.add_argument("--review-note", help="Reviewer's resolution of the saved model questions")
    serve = commands.add_parser("serve", help="Start a local Nexus API and the synthetic customer source")
    serve.add_argument("--state-dir", type=Path, required=True)
    serve.add_argument("--port", type=int, default=8765)
    arguments = parser.parse_args()
    if arguments.command == "verify":
        planner = None if arguments.resume else ChatModel.from_env()
        result = verify(arguments.output, planner, mode="live",
                        resume=arguments.resume, review_note=arguments.review_note)
        print(json.dumps({"result": result["status"], "model": result["model"], "run_id": result["run_id"],
                          "rows": result["quality"]["accepted"], "digest": result["version"]["content_digest"]}))
        return
    model = ChatModel.from_env()
    roles = {
        "analyst": "NEXUS_REQUEST_TOKEN", "mapping": "NEXUS_REVIEW_TOKEN",
        "release": "NEXUS_APPROVAL_TOKEN", "outsider": "NEXUS_SECOND_REQUEST_TOKEN",
    }
    tokens = {role: os.environ.get(var) for role, var in roles.items()}
    if not all(tokens[key] for key in ("analyst", "mapping", "release")):
        parser.error("Set NEXUS_REQUEST_TOKEN, NEXUS_REVIEW_TOKEN and NEXUS_APPROVAL_TOKEN.")
    tokens["outsider"] = tokens["outsider"] or secrets.token_urlsafe(24)
    if len(set(tokens.values())) != 4:
        parser.error("Request, review and approval tokens must be different.")
    with customer_directory() as (url, _):
        app = create_app(settings(arguments.state_dir, url, model, tokens))
        uvicorn.run(app, host="127.0.0.1", port=arguments.port, access_log=False, ws="none")


if __name__ == "__main__":
    main()
