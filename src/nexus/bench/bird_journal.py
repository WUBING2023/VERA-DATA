"""Opt-in local continuity for one authorized BIRD API run.

The journal is a private file. It contains model answer text in clear text, but
neither the API credential, raw prompts nor the provider's reasoning field.
An HMAC binds each receipt to the ordered run, in addition to a progress lock.
It detects corrupt/spliced entries, not deletion of a whole valid suffix by an
operator. The provider ledger remains authoritative for real billing.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
from secrets import token_hex

from . import require
from .model import wire_hash


def _exclusive(stream):
    # Held until the file descriptor is closed, also after a process crash.
    if os.name == "nt":
        import msvcrt

        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


class Journal:
    """Use a secure, local directory. A second caller never shares a run."""

    def __init__(self, path, manifest, api, *, resume=False, accept_missing=False):
        self.path = Path(path)
        self.api = api
        self.scope = wire_hash(manifest)
        self.resume = resume
        self.accept_missing = accept_missing
        self._chain = "0" * 64
        self._seen = {}
        self._pending = None
        self._reused = 0
        self._started = 0
        self._omitted = 0
        self._touched = set()
        self._done = False
        self._file = None

    def __enter__(self):
        require(
            self._file is None and self.api.calls == 0 and self.api.tokens == 0,
            "Journal requires its own unused provider",
        )
        require(not self.accept_missing or self.resume, "Only resume can acknowledge a missing receipt")
        require(not self.path.is_symlink(), "Journal cannot be redirected")
        if self.resume:
            require(self.path.is_file(), "Missing private journal")
        flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        if not self.resume:
            flags |= os.O_CREAT | os.O_EXCL
        stream = os.fdopen(os.open(self.path, flags, 0o600), "r+b", buffering=0)
        try:
            _exclusive(stream)
            require(os.fstat(stream.fileno()).st_nlink == 1, "Do not share a journal by link")
            stream.seek(0)
            self._file = stream
            self._key = hmac.digest(
                self.api._token.encode("utf-8"),
                b"VERA-DATA BIRD API progress v1\x00" + self.scope.encode("ascii"),
                "sha256",
            )
            if self.resume:
                self._load()
            else:
                self._record(dict(kind="header", scope=self.scope, run=token_hex(16)))
            return self
        except BaseException:
            stream.close()
            self._key = b""
            raise

    def __exit__(self, *exc):
        self._file.close()
        self._key = b""

    def _signature(self, data):
        payload = bytes.fromhex(self._chain) + _canonical(data)
        return hmac.digest(self._key, payload, "sha256").hex()

    def _record(self, entry):
        require(not self._done, "Run already finalized")
        tag = self._signature(entry)
        line = _canonical([tag, entry]) + b"\n"
        require(len(line) < 2**20, "Journal entry too large")
        require(self._file.write(line) == len(line), "Short journal write")
        self._file.flush()
        os.fsync(self._file.fileno())
        self._chain = tag

    def _load(self):
        flag = False
        while line := self._file.readline(2**20):
            require(line.endswith(b"\n") and len(line) < 2**20, "Truncated journal")
            try:
                tag, entry = json.loads(line)
                valid = (
                    type(tag) is str
                    and type(entry) is dict
                    and line == _canonical([tag, entry]) + b"\n"
                    and hmac.compare_digest(tag, self._signature(entry))
                )
            except (RecursionError, ValueError, TypeError, OverflowError):
                valid = False
            require(valid, "Journal authentication failed. Check credential and exact run manifest.")
            self._chain = tag
            if not flag:
                require(entry["kind"] == "header" and entry["scope"] == self.scope, "Wrong run")
                flag = True
                continue
            require(entry["kind"] != "complete", "Run already finalized")
            if entry["kind"] == "reserve":
                require(self._pending is None, "Previous provider attempt not settled")
                self._pending = entry
            else:
                self._remember(entry)
        require(flag, "Empty private journal")
        if self._pending is not None:
            require(
                self.accept_missing,
                "Unsettled API request. Check provider usage. --accept-missing will record "
                "a lost result at the full reserved cost without retrying.",
            )
            require(
                self.api.calls < self.api.limit
                and self.api.tokens + self._pending["maximum"] <= self.api.maximum,
                "Previous requests and missing result exceed run allowance",
            )
            lost = dict(kind="missing")
            self._record(lost)
            self._remember(lost)
        require(
            self.api.calls <= self.api.limit and self.api.tokens <= self.api.maximum,
            "Previous requests already exceed run allowance",
        )

    def _remember(self, entry):
        txn = self._pending
        require(txn is not None, "Unexpected provider receipt")
        identity = (txn["q"], txn["stage"])
        require(identity not in self._seen, "Repeated journal stage")
        if entry["kind"] == "missing":
            self._omitted += 1
            answer, charge = "", txn["maximum"]
            receipt = {"model": "unavailable", "finish": "unsettled", "usage": {}}
        else:
            require(entry["kind"] == "reply", "Unexpected provider receipt type")
            answer, receipt = entry["text"], entry["receipt"]
            charge = sum(receipt["usage"].values())
            require(0 <= charge <= txn["maximum"], "Invalid accounting")
        self._seen[identity] = (txn["body"], answer, receipt)
        self.api.calls += 1
        self.api.tokens += charge
        self._pending = None

    def call(self, q, stage, body):
        require(self._file is not None and not self._file.closed, "Journal is not open")
        require(not self._done and self._pending is None, "Cannot continue an unresolved run")
        key = q, stage
        digest = wire_hash(body)
        require(key not in self._touched, "Repeated question stage")
        self._touched.add(key)
        if key in self._seen:
            previous, answer, receipt = self._seen[key]
            require(previous == digest, "Resumed request differs from the archived request")
            self._reused += 1
            return answer, receipt, True
        _, bound = self.api.preflight(body)
        self._pending = dict(kind="reserve", q=q, stage=stage, body=digest, maximum=bound)
        self._record(self._pending)
        self._started += 1
        raw, receipt = self.api(stage, body)
        self._record(dict(kind="reply", text=raw, receipt=receipt))
        self._pending = None
        return raw, receipt, False

    def stats(self):
        return dict(
            reused=self._reused,
            started_now=self._started,
            missing_receipts=self._omitted,
            cumulative_calls=self.api.calls,
            cumulative_tokens_with_reserves=self.api.tokens,
            unused_prior_stages=len(set(self._seen) - self._touched),
            last_receipt=self._chain,
        )

    def finish(self, proof):
        require(self._pending is None, "Unresolved response")
        self._record(dict(kind="complete", proof=hashlib.sha256(_canonical(proof)).hexdigest()))
        self._done = True
