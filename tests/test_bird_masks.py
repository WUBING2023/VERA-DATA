"""BIRD: sealed input, delexicalization, and batch retrieval invariance."""

import json
import hashlib

import pytest

from nexus.bench import bird_masks as masks
from nexus.algorithms.sql_grounding import shape_index


def test_only_frozen_public_train_can_be_parsed(tmp_path, monkeypatch):
    train = tmp_path / "other.jsonl"
    train.write_text("not even json")
    out = tmp_path / "index.json"
    monkeypatch.setattr(
        masks, "_shape", lambda _: pytest.fail("parsed untrusted input")
    )
    with pytest.raises(ValueError, match="original"):
        masks.build(train, out)
    assert not out.exists()


def test_index_roles_never_embed_queries_or_business_values():
    question = "List the names of customers of 'SecretCo' in 2042"
    assert (
        shape_index.pattern(question)
        == "begin show the name of entity of quoted in digit end"
    )
    assert masks._shape(
        "SELECT t.clientID AS ident, surname, event_date, SUM(net), COUNT(DISTINCT t.id), "
        "ROUND(AVG(net)/3, 2) FROM orders AS t WHERE city='Unknown' GROUP BY 1 LIMIT 2"
    ) == [6, "identifier/name/time/sum/unique_count/fraction", True, True, True]
    assert masks._shape("SELECT 1 UNION SELECT 2") is None


def test_retrieval_keeps_ties_and_nonsequential_ids_across_batch_boundary(
    tmp_path, monkeypatch
):
    pytest.importorskip("sklearn")
    pytest.importorskip("scipy")
    questions = [
        "What is the name of the vendor?",
        "How many packages were sold in 2038?",
        "List the top five clients by payment.",
    ]
    rows = [
        [str(i), shape_index.pattern(q), [1, role, False, i % 2 == 0, False]]
        for i in range(8)
        for q, role in zip(questions, ["name", "count", "identifier"], strict=True)
    ]
    idx = tmp_path / "index.json"
    idx.write_text(json.dumps({"rows": rows}))
    with pytest.raises(ValueError, match="fixed"):
        shape_index.summaries({}, idx)
    monkeypatch.setattr(
        shape_index, "MASK_DIGEST", hashlib.sha256(idx.read_bytes()).hexdigest()
    )
    sparse = {10_000 - 7 * i: dict(question=questions[i % 3]) for i in range(67)}
    whole = shape_index.summaries(sparse, idx)
    one_at_a_time = [
        shape_index.summaries({42: dict(question=q)}, idx)[42] for q in questions
    ]
    assert list(whole) == list(sparse)
    assert list(whole.values()) == [one_at_a_time[i % 3] for i in range(67)]
    assert [r["prior"]["layout"][0] for r in one_at_a_time] == [
        "name",
        "count",
        "identifier",
    ]
