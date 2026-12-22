"""The portable verifier must preserve non-answers without counting a replay."""
from hashlib import sha256

import pytest
from research.verify_embedded_queries import bind_trials


def trials():
    full=sha256(b"11").hexdigest()
    blank=sha256(b"").hexdigest()
    integrity=dict(per_question=[dict(dataset="series",query=3,runs=[
        dict(answer=full,selected=0,passed=True,statuses=["ok"]),
        dict(answer=blank,selected=None,passed=False,statuses=["abstained"]),
    ])],total={"totals":{"empty":1}})
    traces=[dict(dataset="series",query="3",run="0",selected_index=0,answer="11",
                 steps=[dict(shape=dict(status="ok"),selected=True)], verified_answer_sha256=full),
            dict(dataset="series",query="3",run="1",selected_index=None,answer="",
                 steps=[dict(shape=dict(status="abstained"))])]
    return traces,integrity


@pytest.mark.parametrize("compact",[True,False])
def test_reordered_mixed_cohort(compact):
    rows,proof=trials()
    if compact:
        del rows[0]["steps"][0]["selected"]
    bind_trials(rows[::-1],proof)
    assert "verified_answer_sha256" not in rows[1]


@pytest.mark.parametrize("fault",["missing","extra","route","changed","hash","drop","fake","mask","repeat","success","wrong_selection"])
def test_reject_silent_empty_or_unverified_trials(fault):
    rows,proof=trials()
    if fault=="missing":
        rows.pop()
    elif fault=="extra":
        rows.append(rows[-1].copy())
    elif fault=="route":
        rows[1]["steps"][0]["selected"]=True
    elif fault=="changed":
        rows[0]["answer"]="12"
    elif fault=="hash":
        del rows[0]["verified_answer_sha256"]
    elif fault=="wrong_selection":
        rows[0]["steps"][0]["selected"]=False
    elif fault=="drop":
        rows[0]["selected_index"]=None
    elif fault=="fake":
        rows[1]["verified_answer_sha256"]=sha256(b"").hexdigest()
    elif fault=="mask":
        proof["total"]["totals"]["empty"]=0
    elif fault=="repeat":
        rows[1]["run"]="0"
    elif fault=="success":
        proof["per_question"][0]["runs"][1]["passed"]=True
    with pytest.raises(ValueError):
        bind_trials(rows,proof)


@pytest.mark.parametrize("totals", [{"correct": 1}, {"correct": 1, "empty": 0}])
def test_dense_and_sparse_zero_counts_require_complete_proof(totals):
    rows, proof = trials()
    proof["per_question"][0]["runs"].pop()
    proof["total"]["totals"] = totals
    bind_trials(rows[:1], proof)
    with pytest.raises(ValueError):
        bind_trials([], proof)


@pytest.mark.parametrize("totals", [{}, {"empty": True}, {"empty": 1.0}, {"empty": None}])
def test_missing_and_untyped_counts_cannot_hide_an_abstention(totals):
    rows, proof = trials()
    proof["total"]["totals"] = totals
    with pytest.raises(ValueError):
        bind_trials(rows, proof)
