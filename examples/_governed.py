"""Local demonstration only. Run a predeclared public-data plan through the Nexus API.

No inference endpoint or server is opened. Scripted approvals check the software
boundary, not the identity infrastructure or release process of any institution.
"""
from contextlib import closing
import hashlib
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient
import pyarrow as pa
from pyarrow.parquet import ParquetFile

from nexus.api import Actor, Settings, create_app
from nexus.contracts import AIReviewProposal, SourceLimits
from nexus.governance import joins_needing_review
from nexus.model import AIReviewResult, ModelResult

ROLES = {"reader": "requester", "peer": "requester", "review": "reviewer", "approve": "approver"}


def require(test, reason):
    if not test:
        raise RuntimeError(reason)


class FixedPlan:
    def __init__(self, plan):
        self.plan = plan

    def propose(self, context):
        require(context["requirement"] == self.plan.objective, "Unexpected task")
        return ModelResult(self.plan, {"mode": "configured"})

    def review(self, context):
        return AIReviewResult(AIReviewProposal(), {"mode": "configured"})


def run_authorized(registered, contract, *, purpose, note, approval, max_records):
    """Check the four identities and frozen replay before returning the in-memory projection."""
    standard, plan, links = contract
    tokens = {name: secrets.token_urlsafe(32) for name in ROLES}
    actors = {tokens[name]: Actor(name, role, (purpose, "other")) for name, role in ROLES.items()}
    auth = {name: {"Authorization": f"Bearer {token}"} for name, token in tokens.items()}
    with TemporaryDirectory(prefix="vera-governed-") as tmp:
        setup = Settings(state=Path(tmp) / "state.sqlite", sources=registered, standards=(standard,),
                         actors=actors, model=FixedPlan(plan), default_purpose=purpose,
                         default_sources=tuple(s.id for s in registered),
                         source_limits=SourceLimits(max_records=max_records, max_file_bytes=128 * 1024**2))
        with TestClient(create_app(setup)) as client:
            def post(path, actor, body):
                return client.post(path, headers=auth[actor], json=body).raise_for_status().json()

            run = post("/v1/runs", "reader", dict(requirement=plan.objective, standard_ref=standard.ref,
                                                  source_refs=[s.id for s in registered]))
            initial = run["state"]
            path = "/v1/runs/" + run["id"]
            if initial == "needs_mapping_review":
                if run["questions"]:
                    choices = []
                    for item in run["questions"]:
                        candidates = [x["id"] for x in item["options"] if x["id"] in links
                                      and x["id"] not in item.get("disallowed_options", ())]
                        require(len(candidates) <= 1, "Unresolved role ambiguity")
                        choices.append(dict(question_id=item["id"], answer=note,
                                            candidate=candidates[0] if candidates else None))
                    run = post(path + "/clarifications", "review", dict(
                        plan_digest=run["plan_digest"], revision=run["revision"], answers=choices))
                decision = dict(kind="mapping", decision="approve", plan_digest=run["plan_digest"], note=note)
                if run["issues"]:
                    checks = joins_needing_review(plan, run["join_evidence"], include_close=True,
                                                  strict_relationships=True)
                    ids = {c["id"] for c in checks if c["reason"] != "missing_relationship_constraint"}
                    require(ids <= links, "Unrecognized join")
                    decision.update(replacement=plan.model_dump(mode="json"), confirmed_joins=sorted(ids))
                run = post(path + "/decisions", "review", decision)
            require(run["state"] == "awaiting_release", "Not ready for approval: " + run["state"])
            version = run["version"]
            base = f"/v1/datasets/{version['dataset']}/versions/{version['id']}/artifacts/"
            params = dict(purpose_ref=purpose, format="parquet")
            release = dict(kind="release", decision="approve", version=version["id"],
                           content_digest=version["content_digest"], purpose_ref=purpose,
                           note=approval)
            denied = dict(before_approval=client.get(base+"data", headers=auth["reader"], params=params).status_code,
                          requester_approval=client.post(path+"/decisions", headers=auth["reader"],
                                                         json=release).status_code)
            require(post(path+"/decisions", "approve", release)["state"] == "released", "Approval failed")
            denied["other_reader"] = client.get(base+"data", headers=auth["peer"], params=params).status_code
            denied["other_purpose"] = client.get(base+"data", headers=auth["reader"],
                                                 params=dict(params, purpose_ref="other")).status_code
            require(set(denied.values()) == {403}, "An access test failed")
            manifest = client.get(base+"manifest", headers=auth["reader"],
                                  params={"purpose_ref": purpose}).raise_for_status().json()
            for name in ("data", "lineage"):
                payload = client.get(base+name, headers=auth["reader"], params=params).raise_for_status().content
                require(hashlib.sha256(payload).hexdigest() == manifest["files"][name], "Digest failed: " + name)
                if name == "data":
                    data = payload
                else:
                    with closing(ParquetFile(pa.BufferReader(payload))) as lineage:
                        lineage_rows = lineage.metadata.num_rows
                del payload
            replay = client.post(path+"/replay", headers=auth["reader"]).raise_for_status().json()
            require(replay["matches"] and replay["model_calls"] == 0, "Frozen-plan replay failed")
            with closing(ParquetFile(pa.BufferReader(data))) as delivered:
                require(delivered.metadata.num_rows == lineage_rows, "Lineage row count differs")
    return data, dict(plan="fixed", initial_state=initial, state="released", denied=denied,
                      metadata_and_payload_hashes_checked=True, lineage_rows=lineage_rows,
                      replay_matches=True, model_calls=0)
