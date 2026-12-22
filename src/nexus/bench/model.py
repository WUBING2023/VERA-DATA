"""A bounded client for the authorized local Packy relay; no endpoint or key on disk."""
import hashlib
import json
import os
import re
from time import monotonic
from uuid import uuid4

import httpx

from . import require, write

MODEL = "deepseek-flash"


class ModelIssue(RuntimeError):
    """Non-retryable transport/billing failure. Never silently substitute another model."""


def wire_hash(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


class Metered:
    model = MODEL

    def __init__(self, job):
        self.url = os.environ.get("OPENAI_BASE_URL", "")
        self.token = os.environ.get("OPENAI_API_KEY", "")
        require(job.live and os.environ.get("NEXUS_RESEARCH_MODEL") == MODEL
                and re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}/v1", self.url)
                and self.token and os.environ.get("OPENAI_API_BASE") == self.url,
                "Start with the authorized public benchmark relay and --live")
        self.folder = job.out/"calls"
        self.folder.mkdir(mode=0o700)
        self.limit = job.max_calls
        self.entries = []
        self.trial = uuid4().hex[:14]

    @property
    def left(self):
        return self.limit - len(self.entries)

    def request(self, messages, *, task, tokens=1600, structured=False):
        if self.left < 1:
            raise ModelIssue("call_limit")
        payload = {"model": self.model, "messages": messages, "temperature": 0,
                   "thinking": {"type": "disabled"}, "max_tokens": tokens, "stream": False}
        if structured:
            payload["response_format"] = {"type": "json_object"}
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        require(len(raw) <= 245760 and 1 <= tokens <= 4096, "Bounded request exceeded")
        index = len(self.entries) + 1
        ticket = f"{self.trial}-{index}"
        record = dict(id=ticket, task=task, payload_sha256=wire_hash(payload), request_bytes=len(raw),
                      state="pending", model=self.model)
        self.entries.append(record)
        start = monotonic()
        write(self.folder/f"{index:03d}-request.json", payload)
        try:
            with httpx.Client(trust_env=False, follow_redirects=False, timeout=215) as client:
                reply = client.post(self.url+"/chat/completions", content=raw,
                                    headers={"Authorization": "Bearer " + self.token,
                                             "X-Nexus-Request-Id": ticket, "Content-Type": "application/json"})
            record["http_status"] = reply.status_code
            data = reply.json()
            if reply.status_code != 200:
                error = data.get("error", {})
                record.update(state="provider_error", kind=error.get("type", "Gateway"))
                # Retain only a category. Never persist a response body from
                # the relay or automatically repeat an authorization error.
                if (reply.status_code in {502,503,504} or
                        (reply.status_code==400 and "ended unverified; reservation kept" in
                         str(error.get("message","")))):
                    record["transport_interrupted"]=True
                raise ModelIssue(f"Metered relay {reply.status_code}: {record['kind']}")
            receipt = data["nexus_cost_receipt"]
            if receipt["state"] not in ("ok", "response_without_verified_usage") or (
                    data.get("model") not in {MODEL, "deepseek-v4.1-flash-1017"}):
                raise ModelIssue("unverified_provider")
            record.update(state=receipt["state"], receipt=receipt, returned=data.get("model"))
            choice = data["choices"][0]
            # Retain the public answer, never private reasoning or headers.
            text = choice["message"].get("content") or ""
            record["finish"] = choice.get("finish_reason")
            write(self.folder/f"{index:03d}-response.json", {"answer": text, "finish": record["finish"]})
            return text, record["finish"]
        except (httpx.HTTPError, KeyError, ValueError, TypeError, IndexError) as exc:
            record.update(state="invalid_response", kind=type(exc).__name__)
            raise ModelIssue("No usable metered response. Check the ledger before retrying.") from None
        finally:
            record["seconds"] = round(monotonic() - start, 3)
            write(self.folder/f"{index:03d}-receipt.json", record)

    def summary(self):
        totals = {field: sum((e.get("receipt", {}).get(field) or 0) for e in self.entries)
                  for field in ("prompt_tokens", "completion_tokens", "accounted_micro_cny")}
        return {"calls": len(self.entries), "model_requested": MODEL,
                "models_returned": sorted({e["returned"] for e in self.entries if "returned" in e}),
                "missing_receipts": sum("receipt" not in e for e in self.entries), **totals}
