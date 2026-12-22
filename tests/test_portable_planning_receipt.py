"""Transport fixtures, not model results. No question or solution bank is used."""
import json
from hashlib import sha256

import pytest
from nexus.bench.model import MODEL, wire_hash
from research.verify_embedded_planner import Exchanges, EvidenceChanged, reroute


def recorded(tmp_path):
    req=[{"role":"user","content":"count authorized records"}]
    payload=dict(messages=req,model=MODEL,max_tokens=250,temperature=0,
                 thinking={"type":"disabled"},stream=False,response_format={"type":"json_object"})
    receipt=dict(task="demo:8",id="r-123",http_status=200,finish="stop",state="ok",
                 payload_sha256=wire_hash(payload))
    seals={}
    for key,val in {"receipt":receipt,"request":payload,
                    "response":dict(answer="opaque fixture",finish="stop")}.items():
        path=tmp_path/("001-"+key+".json")
        path.write_text(json.dumps(val),encoding="utf8")
        seals[path.name]=sha256(path.read_bytes()).hexdigest()
    log=Exchanges(tmp_path,seals,[1],receipt["task"])
    return req,log


def test_relabel_transport_preserves_seal_and_withholds_task_from_solver(tmp_path):
    req,log=recorded(tmp_path)
    envelope=reroute(log,"anonymized")
    with pytest.raises(EvidenceChanged,match="route_changed"):
        envelope.request(req,task=log.task,tokens=250,structured=True)
    assert log.attempts==0
    assert envelope.request(req,task="anonymized",tokens=250,structured=True)==("opaque fixture","stop")
    assert log.entries[0]["task"]=="demo:8"
    assert envelope.entries==[{"id":"r-123","http_status":200}]
    with pytest.raises(EvidenceChanged,match="unrecorded_request"):
        envelope.request(req,task="anonymized",tokens=250,structured=True)


def test_relabel_transport_cannot_return_output_for_any_changed_request(tmp_path):
    req,log=recorded(tmp_path)
    hidden=reroute(log,"redacted")
    # A premature read would raise FileNotFoundError instead.
    (tmp_path/"001-response.json").unlink()
    for request,tokens,structured in [([],250,True),(req,249,True),(req,250,False)]:
        with pytest.raises(EvidenceChanged,match="payload_changed"):
            hidden.request(request,task="redacted",tokens=tokens,structured=structured)
    assert log.entries==[]


def test_relabel_transport_checks_original_receipt_before_payload(tmp_path):
    req,log=recorded(tmp_path)
    with pytest.raises(ValueError,match="Unchanged route"):
        reroute(log,log.task)
    log.task="demo:9"
    with pytest.raises(ValueError,match="Exchange task mismatch"):
        reroute(log,"redacted").request(req,task="redacted",tokens=250,structured=True)
    assert not log.entries
