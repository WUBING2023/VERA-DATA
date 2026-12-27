"""Check product replay bindings before any query reaches SQLite."""

import json
from hashlib import sha256

import pytest

from nexus.bench.bird_portfolio import SNAPSHOT, binding, proposals, validate
from nexus.bench.query import SEPARATOR
from nexus.bench import sha, write


@pytest.fixture
def intake(tmp_path):
    question = dict(
        question="How many different lots passed?",
        evidence="Accepted equals pass",
        db="qa",
        qid=0,
    )
    candidate = "SELECT COUNT(DISTINCT lot) FROM checks WHERE outcome='pass'"
    row = dict(
        db=question["db"],
        request=binding(question),
        slots={"c": candidate, "full_maximal": candidate},
    )
    db_hash = sha256(b"qa").hexdigest()
    meta = {"dev/qa": {"sha256": db_hash}}
    p = tmp_path / "proposals.json"
    write(
        p,
        dict(
            protocol="sqlite/views/1",
            version=SNAPSHOT,
            dbs={"qa": db_hash},
            source={},
            rows={"0": row},
        ),
    )
    write(tmp_path / "index.json", dict(sha256=sha(p)))
    return tmp_path, question, row, meta


def test_frozen_input_and_exact_provenance(intake):
    folder, question, _, meta = intake
    digest, raw = validate(folder, [question], meta)
    assert digest == sha(folder / "proposals.json")
    slots = proposals(raw["0"], question)
    assert [(c.owner, c.stage) for c in slots] == [("c", "direct"), ("ask", "draft")]


def test_score_and_hidden_instructions_are_not_slots(intake):
    _, question, row, _ = intake
    for record in [
        dict(row, pass_rate=1),
        dict(row, answer="x"),
        dict(row, slots={"unrecognized": "x"}),
        dict(row, slots={"chess": "abc" + SEPARATOR + "other"}),
        dict(row, slots={"ask": ""}),
    ]:
        with pytest.raises(ValueError):
            proposals(record, question)


def test_stale_question_or_schema_rejected(intake):
    folder, question, row, meta = intake
    for edit in [
        dict(evidence="Different meaning"),
        dict(question="How many checks passed?"),
        dict(db="other"),
    ]:
        with pytest.raises(ValueError, match="request"):
            proposals(row, question | edit)
    with pytest.raises(ValueError, match="revision"):
        validate(folder, [question], {"dev/qa": {"sha256": "wrong"}})
    with pytest.raises(ValueError, match="roster"):
        validate(folder, [question, dict(question, qid=1)], meta)
    (folder / "proposals.json").write_text(json.dumps({}), encoding="utf-8")
    with pytest.raises(ValueError, match="manifest"):
        validate(folder, [question], meta)
