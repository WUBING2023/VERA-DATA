"""Answer formatting checks do not grade answers or fill failed cells."""
from hashlib import sha256
import pytest
from research import audit_investigate_outputs as screen


@pytest.mark.parametrize(("answers","code"),[
    (["a | id\nb | x"]*5,0),
    (["b | x\na | id","a | id\nb | x"],1),
    (["a | 7.12","a | 7.124799"],2),
    (["a | 7.12","a | 7.1261"],4),
    (["a | 07.12","a | 7.12"],4),
    (["001","1"],4),
    (["0.1","0.059","0.148"],4),
    (["ab | 3.024","time | ab | 3.02"],3),
    (["a | 1\nb | 2","a | 1 | red\nb | black | 2"],4),
    (["a\nb\na","a\nb\nb"],4),
    (["a","a","","a","a"],5),
])
def test_screen_is_conservative(answers,code):
    assert screen.review(answers)==screen.review(answers[::-1])==screen.NAMES[code]


def test_screen_rejects_modified_or_missing_rows(tmp_path):
    digest=lambda v:sha256(v.encode()).hexdigest()
    folders=[]
    for k in range(5):
        folder=tmp_path/str(k)
        (folder/"predictions").mkdir(parents=True)
        folders.append(folder)
        for field in ["seal.json","score.json"]:
            (folder/field).write_text(str(k),encoding="utf8")
        screen.write(folder/"predictions/roster-1.json",dict(answer="observed"))
    row=dict(query=1,dataset="roster",passed=4,runs=[{"answer":digest("observed")}]*5)
    use=tmp_path/"inspection.json"
    screen.write(use,dict(kind="five_repeat",per_question=[row],
        reads=[dict(seal_sha256=digest(str(k)),score_sha256=digest(str(k))) for k in range(5)]))
    with pytest.raises(ValueError,match="54"):
        screen.audit(use,folders)
    with pytest.raises(ValueError,match="seal changed"):
        screen.audit(use,folders[::-1])
    (folders[0]/"predictions/roster-1.json").write_text('{"answer":"changed"}',encoding="utf8")
    with pytest.raises(ValueError,match="Changed answer"):
        screen.audit(use,folders)
