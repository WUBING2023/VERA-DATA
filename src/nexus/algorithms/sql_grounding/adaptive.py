"""Local execution feedback for new SQLite requests.

The caller owns identity, consent, usage limits and model transport. This module
never opens a prediction file. Comparison does not grant release permission.
"""

from __future__ import annotations

from dataclasses import dataclass
import copy
import json
import sqlite3

from sqlglot.errors import SqlglotError

from nexus.algorithms.sql_grounding import QueryGrounder, _stamp
from nexus.algorithms.sql_grounding.committee import Observation, _read
from nexus.algorithms.sql_grounding.observations import active_journal
from pathlib import Path

from .generation import (
    bridge_request,
    compact_request,
    clean,
    evidence,
    message,
    relevant_notes,
    safe_public,
)
from .profiling import fingerprint, render, links
from .label_binding import literal_case
from . import nohit, reports, schema_solo
from .shape_index import summaries, template

_INVALID = (
    sqlite3.Error,
    SqlglotError,
    ValueError,
    RecursionError,
    TypeError,
    UnicodeError,
    OverflowError,
)
_STAGES = {
    "typed": 2240,
    "schema": 1620,
    "independent": 1800,
    "report": 3456,
    "empty_review": 1024,
}


@dataclass(frozen=True)
class Choice:
    sql: str
    paths: tuple[str, ...]
    observations: tuple[str, ...]
    decision: str
    rules: tuple[str, ...]
    primary_vote: str
    alternate_vote: str


def payload(stage, messages):
    """Last check, before handing a request to a provider adapter."""
    if stage not in _STAGES or [m["role"] for m in messages] != ["system", "user"]:
        raise ValueError("Unrecognized generation stage")
    if any(
        set(m) != {"role", "content"} or not safe_public(m["content"]) for m in messages
    ):
        raise ValueError("Unsafe outgoing draft")
    body = dict(
        model="deepseek-flash",
        messages=messages,
        temperature=0,
        stream=False,
        max_tokens=_STAGES[stage],
        thinking={"type": "disabled"},
    )
    if stage != "schema":
        body["response_format"] = {"type": "json_object"}
    if (
        len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode())
        > 16384
    ):
        raise ValueError("Prompt exceeds bounded metadata budget")
    return body


def read_question(request):
    """Only the user question and its evidence are admissible here."""
    if not isinstance(request, dict) or set(request) - {"question", "evidence"}:
        raise ValueError("Unknown question fields")
    q = request.get("question")
    e = request.get("evidence")
    if (
        not isinstance(q, str)
        or not q.strip()
        or (e is not None and not isinstance(e, str))
    ):
        raise ValueError("Expected nonempty question and optional evidence")
    if len(q) + len(e or "") > 12000:
        raise ValueError("Request too long")
    return {"question": q, "evidence": e}


def _choose(candidates, readings):
    a, b, c = candidates
    x, y, z = [v.group for v in readings]
    fallback = a or b or c or ""
    if x and x == y:
        return a, a, "consensus"
    if z and z in (x, y):
        chosen, reason = (
            (a, "corroborated_typed") if z == x else (b, "corroborated_schema")
        )
    elif x:
        chosen, reason = a, "unresolved_prefer_typed"
    elif y:
        chosen, reason = b, "schema_only"
    elif z:
        chosen, reason = c, "resolver_only"
    else:
        chosen, reason = fallback, ("no_complete_vote" if fallback else "no_query")
    return chosen, (c if z and not (x and y) else chosen), reason


def shape_hints(requests, index=None):
    prepared = {key: read_question(t) for key, t in requests.items()}
    if index is None:
        return {}
    return {k: template(summary) for k, summary in summaries(prepared, index).items()}


class FreshSession:
    """For an authorized frozen snapshot. Inputs must be filtered for the current user.
    The default preserves order and multiplicity. Only BIRD uses set comparison.
    """

    def __init__(
        self,
        catalog,
        requests,
        *,
        glossary=(),
        notes=(),
        semantics="ordered",
        seconds=3,
    ):
        if semantics not in ("ordered", "set", "bag") or not 0.01 <= seconds <= 15:
            raise ValueError("Bad comparison settings")
        self.meta = copy.deepcopy(catalog)
        self.sem = semantics
        self.seconds = seconds
        self.requests = {k: read_question(t) for k, t in requests.items()}
        self.grounder = QueryGrounder(
            self.meta, (v["question"] for v in self.requests.values())
        )
        self._initial = _stamp(self.meta)
        self.glossary = list(glossary)
        self.notes = list(notes)
        valid = {
            t: {c for c, _, _ in spec["cols"]}
            for t, spec in self.meta["tables"].items()
        }
        for table, col, text in self.notes + self.glossary:
            if col not in valid.get(table, set()) or not isinstance(text, str):
                raise ValueError("Unbound or non-text catalogue description")
        self.schema = render(self.meta, fingerprint(self.meta))
        self.hits = links(self.meta, self.requests)
        self._unchanged()

    def _unchanged(self):
        if self._initial != _stamp(self.meta) or active_journal(
            Path(self.meta["path"])
        ):
            raise ValueError("SQLite snapshot changed")

    def verify(self):
        self._unchanged()
        self.grounder.verify()

    def observe(self, raw):
        sql = clean(raw)
        if not sql:
            return "", Observation("absent")
        self._unchanged()
        try:
            obs = _read(sql, self.meta, self.seconds, self.sem, 20000)
        except _INVALID as exc:
            if (
                isinstance(exc, sqlite3.Error)
                and getattr(exc, "sqlite_errorname", "") == "SQLITE_INTERRUPT"
            ):
                return sql, Observation("timeout")
            return "", Observation("invalid")
        return sql, obs

    def _review(self, task, phrase, generate, original, reading, paths, readings):
        """One observation-driven attempt. Fail closed on ambiguous or invalid repairs.

        Provider and budget errors must propagate. A failed read is never evidence.
        """
        issue = nohit.concern(reading)
        if not issue:
            return original, ""
        try:
            prompt = nohit.request(
                task, self.meta, self.notes + self.glossary, phrase, original, issue
            )
            body = payload("empty_review", prompt)
        except (*_INVALID, KeyError, IndexError, AttributeError):
            self._unchanged()
            paths.append("empty_review_blocked")
            return original, "retained_on_review_block"
        self._unchanged()
        paths.append("empty_review")
        raw = generate("empty_review", body)
        self._unchanged()
        try:
            proposed = nohit.proposed(raw)
            if not proposed or proposed == original:
                return original, "retained_on_" + issue
            candidate, got = self.observe(proposed)
            readings.append(got)
            if (
                got.state == "ok"
                and got.group
                and got.width == reading.width
                and not nohit.concern(got)
                and nohit.compatible(self.meta, original, candidate)
            ):
                return candidate, "reviewed_" + issue
        except (*_INVALID, KeyError, IndexError, AttributeError):
            self._unchanged()
        return original, "retained_on_" + issue

    def review_generated(self, key, sql, generate):
        """Review an authorized upstream generator's output against the same snapshot.

        This is separate from the fresh benchmark path. Only pass SQL approved
        for the provider. The model never receives results or correctness labels.
        """
        candidate, obs = self.observe(sql)
        if (
            not candidate
            or candidate != sql.strip()
            or obs.state not in ("ok", "empty")
        ):
            raise ValueError("A complete, authorized, read-only candidate is required")
        paths, readings = [], [obs]
        chosen, change = self._review(
            self.requests[key],
            self.hits.get(key, []),
            generate,
            candidate,
            obs,
            paths,
            readings,
        )
        self._unchanged()
        return Choice(
            chosen,
            tuple(paths),
            tuple(r.state for r in readings),
            "prior_generation",
            (change,) if change else (),
            candidate,
            candidate,
        )

    def solve(
        self,
        key,
        generate,
        *,
        hint="",
        ground=True,
        match_labels=True,
        report_plans=False,
        review_empty=False,
        split_database=None,
    ):
        """Call generate(stage, payload) at most three times by default.
        Only table and field dependencies of previous drafts enter the third view.
        An explicit opt-in permits one independent report for a long request.
        A second opt-in permits at most one diagnostic on empty/null/zero results.
        An approved database alias opts into one more independent reasoning
        draft if only one vote supported the previous decision. This stage is
        independent of candidate SQL and never overrides a local correction.
        """
        if type(review_empty) is not bool:
            raise ValueError("Expected an explicit review flag")
        self._unchanged()
        task = self.requests[key]
        phrase = self.hits.get(key, [])
        q = task["question"]
        e = evidence(task)
        tables = self.meta["tables"]
        paths = []
        readings = []
        choices = []

        def propose(stage, prompt):
            try:
                body = payload(stage, prompt)
            except ValueError:
                paths.append(stage + "_blocked")
                return "", Observation("blocked")
            paths.append(stage)
            raw = generate(stage, body)
            self._unchanged()
            if stage == "report":
                try:
                    query, details = reports.assemble(raw, tables)
                    sql, reading = self.observe(query)
                except (*_INVALID, AttributeError, KeyError):
                    self._unchanged()
                    return "", Observation("invalid_plan")
                if reading.state == "ok" and reading.width != details["width"]:
                    return "", Observation("invalid_width")
                return sql, reading
            return self.observe(raw)

        for role, prompt in (
            ("typed", message(task, self.schema, self.glossary, phrase, hint)),
            ("schema", compact_request(q, e, tables)),
        ):
            sql, obs = propose(role, prompt)
            readings.append(obs)
            choices.append(sql)
        if readings[0].group and readings[0].group == readings[1].group:
            pair = "", Observation("skipped")
        else:
            pair = propose(
                "independent",
                bridge_request(
                    q,
                    e,
                    tables,
                    [s for s in choices if s],
                    relevant_notes(task, self.notes),
                    phrase,
                ),
            )
        choices.append(pair[0])
        readings.append(pair[1])
        original, alternate, reason = _choose(choices, readings)
        answer = original
        changes = []
        if report_plans and reports.is_report(q, task["evidence"]):
            draft, observation = propose(
                "report", reports.request(task, tables, self.notes)
            )
            readings.append(observation)
            if observation.state == "ok" and observation.group:
                answer = draft
                changes.append("report_plan")
            else:
                changes.append("retained_after_report_check")
        try:
            if answer and ground:
                checks = self.grounder.alternatives(q, answer, e)
                if checks:
                    answer = checks[0].sql
                    changes.append(checks[0].kind)
            if answer and match_labels:
                case = literal_case(answer, q, e, self.meta)
                if case:
                    answer = case.sql
                    changes.append(case.kind)
        except _INVALID:
            self._unchanged()
            changes.append("retained_on_check_failure")
        if review_empty and answer:
            reading = next(
                (
                    obs
                    for s, obs in zip(choices, readings)
                    if s == answer and obs.state in ("ok", "empty")
                ),
                None,
            )
            if reading is None:
                _, reading = self.observe(answer)
            answer, correction = self._review(
                task, phrase, generate, answer, reading, paths, readings
            )
            if correction:
                changes.append(correction)
        if split_database is not None and not changes:
            draft, note = self._split_vote(
                split_database, task, generate, answer, choices, paths, readings
            )
            if note:
                changes.append(note)
                answer = draft
        self._unchanged()
        return Choice(
            answer,
            tuple(paths),
            tuple(x.state for x in readings),
            reason,
            tuple(changes),
            original,
            alternate,
        )

    def _split_vote(self, name, task, generate, answer, choices, paths, readings):
        votes = [r.group for r in readings[:3]]
        home = next((g for sql, g in zip(choices, votes) if sql == answer), "")
        if not home or votes.count(home) != 1:
            return answer, ""
        try:
            body = schema_solo.checked_body(name, task, self.meta["tables"], safe_public)
        except ValueError:
            paths.append("schema_reason_blocked")
            return answer, "retained_on_blocked_reasoning"
        paths.append("schema_reason")
        raw = generate("schema_reason", body)
        self._unchanged()
        candidate, obs = self.observe(raw)
        readings.append(obs)
        if not obs.group or obs.state != "ok" or obs.group == home:
            return answer, "retained_after_reasoning"
        if obs.group in votes:
            return choices[votes.index(obs.group)], "reasoning_supported_alternative"
        return candidate, "reasoning_new_result"
