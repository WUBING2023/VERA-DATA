"""Rebuild a compact, database-native schema independent of any candidate text.
The metadata are the same type, primary-key ordinal and foreign-key fields produced
by the product catalogue. Use with an authorized source name only.
"""
from __future__ import annotations

import json
import re

SYSTEM = (
    "Solve the user's public BIRD question in read-only SQLite 3.45 with math functions. "
    "Use the supplied physical schema and the question's official evidence. Answer exactly what is asked, "
    "keeping eligibility, grouping units, measurement and displayed columns distinct."
)
DIRECT = "Return one executable SELECT or WITH SQL statement, with no commentary or code fence."


def _quoted(field):
    if not field or not isinstance(field, str) or "\0" in field:
        raise ValueError("Missing schema identifier")
    return '"' + field.replace('"', '""') + '"'


def render(tables):
    schema = []
    for name, spec in sorted(tables.items()):
        entries = []
        for label, kind, pk in spec["cols"]:
            entries.append(f"{_quoted(label)} {kind}" + (f" PK{pk}" if pk else ""))
        schema.append(f"{_quoted(name)}({', '.join(entries)})")
        for num, seq, col, ref, dest in spec.get("fk", ()):
            target = _quoted(dest) if dest else "[primary key]"
            schema.append(f"  FK{num}.{seq}: {_quoted(col)} -> {_quoted(ref)}.{target}")
    return "\n".join(schema)


def body(name, task, tables, thinking):
    if type(thinking) is not bool:
        raise ValueError("Choose an explicit inference mode")
    problem = {
        "database": name,
        "question": task["question"],
        "official_evidence": task.get("evidence") or "",
        "sqlite_schema": render(tables),
    }
    return {
        "model": "deepseek-flash",
        "temperature": 0,
        "max_tokens": 8192,
        "thinking": {"type": "enabled" if thinking else "disabled"},
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": DIRECT + "\n" + json.dumps(problem, ensure_ascii=False)},
        ],
    }


def checked_body(name, task, tables, safe_public):
    """Only called after permission to send the physical schema and alias.
    Reject oversized requests and block unsafe values rather than truncating a schema.
    """
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name):
        raise ValueError("Expected a public database identifier")
    payload = body(name, task, tables, True)
    if not all(safe_public(m["content"]) for m in payload["messages"]):
        raise ValueError("Blocked content in reasoning request")
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) > 16384:
        raise ValueError("Reasoning request is too large")
    return payload
