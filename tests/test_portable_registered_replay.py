"""Portable replay tests. Local fixtures make no API calls and receive no score."""
from contextlib import contextmanager
import sys
from types import SimpleNamespace

import pytest

from research import verify_embedded_planner as replay
from research.verify_replay_compatibility import identities


def evidence():
    release=dict(wheel_sha256="first",inspection_sha256="audit")
    study=dict(release={"wheel_sha256":"first"},kind="five_repeat",reads=[1,2,3,4,5],
               per_question=[{"trials":5} for _ in range(54)])
    return release,study


def test_separate_measured_and_replayed_release():
    a,b=evidence()
    assert identities(a,b,"audit","next")=="first"


@pytest.mark.parametrize("change",["same","wrong","seal","chained","partial","partial_trial","partial_reads"])
def test_no_silent_promotion_to_measured_score(change):
    a,b=evidence()
    if change=="wrong":
        b["release"]["wheel_sha256"]="unrelated"
    if change=="chained":
        a["offline_replay_only"]=True
    if change=="partial":
        b["per_question"].pop()
    if change=="partial_trial":
        b["per_question"][0]["trials"]=4
    if change=="partial_reads":
        b["reads"].pop()
    with pytest.raises(ValueError):
        identities(a,b,"different" if change=="seal" else "audit","first" if change=="same" else "next")


def test_registered_host_bypasses_legacy_solver(monkeypatch,tmp_path):
    from nexus.harness import documented

    def forbidden(*a,**kw):
        raise AssertionError("legacy solver path")
    monkeypatch.setitem(sys.modules,"strict_dab_sources",SimpleNamespace(Sources=forbidden))
    @contextmanager
    def files(root, asset):
        assert root==tmp_path and asset=={"authorized":True}
        yield SimpleNamespace(db="lease",relations={"events":["day"]},notes={"events":"approved"},
                              max_rows=12,max_chars=221)
    monkeypatch.setattr(replay,"projected_snapshot",files)

    def probe(db,fields,q,call,**kw):
        assert db=="lease" and fields=={"events":["day"]} and q=="business question"
        assert kw==dict(notes={"events":"approved"},description="doc",guidance="note",attempts=4,
                        seconds=38,max_rows=12,max_chars=221)
        return "verified fixture"
    monkeypatch.setattr(documented,"answer",probe)
    extras=(tmp_path,{"authorized":True},"business question",{"db_description":"doc","db_description_withhint":"note"},
            None,"opaque",4)
    assert replay.direct_replay(*extras,interface="nexus.harness.documented.answer")=="verified fixture"
    with pytest.raises(ValueError,match="Unknown request interface"):
        replay.direct_replay(*extras,interface="older_private_path")
