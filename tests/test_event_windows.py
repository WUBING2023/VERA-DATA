"""Elapsed-time statistics must use a declared zero and a preauthorized duration."""
from types import SimpleNamespace
import json

import pytest
from pydantic import ValidationError
from nexus.harness.databases import load_tables
from nexus.harness.event_windows import select
from nexus.harness.local import LocalWorkspace,_local_scope,plan_files
from nexus.harness.ordinary import run
from nexus.harness.workspace_web import _safe_result


HEADER="job,occurrence,tick,last_update,secret\n"
LOGS=(
    "01,hidden1,-1,1,a\n"
    "01,hidden2,0,61,b\n"
    "01,hidden3,59,130,c\n"
    "01,hidden4,60,140,d\n"
    "02,hidden5,119,121,e\n"
    "02,hidden6,120,122,f\n"
    "03,hidden7,121,122,g\n"
)
QUESTION="统计每次签收后首 1 小时的记录，含起点、不含终点。各地只返回 site、单据数 n、条目数 total，按 site 升序，没有条目也保留单据。"


def workspace(tmp_path, grant=True, data=LOGS, **changes):
    (tmp_path/"private.csv").write_text(HEADER+data, encoding='utf8')
    (tmp_path/"work.csv").write_text("site,job\nA,01\nA,02\nB,03\nB,04\n",encoding='utf8')
    count=dict(event_id="occurrence",output="events")
    if grant:
        count["clock"]={**dict(anchor="签收",offset_minutes="tick",allowed_minutes=[60,120]),**changes}
    return LocalWorkspace(sources=dict(
        work=dict(file="work.csv",columns=dict(site=None,job="local"),primary=["job"]),
        detail=dict(file="private.csv",columns=dict(key="local",events=None),headers=dict(key="job"),
                    primary=["key"],labels=dict(events="处理记录数"),event_count=count)),max_steps=4)


class Script:
    model=SimpleNamespace(model="unit-test")
    def __init__(self):
        self.receipts=[]
        self.sent=[]
    def __call__(self,messages):
        self.receipts.append({})
        self.sent.append(json.dumps(messages,ensure_ascii=False))
        plan=dict(action="investigate",sources=["work","detail"])
        sql=("SELECT a.site,COUNT(*) AS n,COALESCE(SUM(b.events),0) AS total "
             "FROM work a LEFT JOIN detail b ON a.job=b.key GROUP BY a.site ORDER BY a.site")
        return json.dumps([plan,dict(sql=sql),dict(keep=True)][len(self.sent)-1]),"stop",len(self.sent)


def test_same_sql_answers_two_granted_windows_and_unfiltered_without_leaks_or_cross_task_mutation(tmp_path):
    cfg=workspace(tmp_path)
    scope=_local_scope(cfg)
    tables=load_tables(cfg,tmp_path)
    before=tables["detail"].model_dump_json()
    hashes=set()
    for phrase,target,n in [("首 1 小时",[("A",2,2),("B",2,0)],60),
                            ("60 分钟内",[("A",2,2),("B",2,0)],60),
                            ("的前 120 分钟",[("A",2,4),("B",2,0)],120),
                            ("全部时段",[("A",2,6),("B",2,1)],None)]:
        ask=Script()
        question=QUESTION.replace("首 1 小时",phrase)
        result=run(cfg,tmp_path,tables,scope,question,ask)
        assert result.status=="candidate" and result.value["rows"]==target
        assert result.planning["event_counts"]["detail"]["events"]==sum(row[2] for row in target)
        hashes.add(result.planning["snapshots"]["detail"])
        if n:
            proof=result.value["lineage"]["event_window"]
            assert proof==result.planning["event_window"]
            assert proof['stop_minute']==n and proof['start_minute']==0
            assert proof['original']==tables["detail"].resource
            assert proof['snapshot']==result.planning["event_counts"]["detail"]["fingerprint"]
            reply=_safe_result(SimpleNamespace(spec=SimpleNamespace(preview_rows=0)),result,"test")
            assert reply["event_window"]["stop_minute"]==n and not reply["rows"]
            assert "original" not in reply["event_window"]
        else:
            assert "event_window" not in result.planning
        exposed=str(ask.sent)+str(result.planning)+str(result.value)+before
        for secret in ["private.csv","hidden2","last_update","occurrence","secret","\"tick\""]:
            assert secret not in exposed
    assert len(hashes)==3 and tables["detail"].model_dump_json()==before
    assert _local_scope(cfg)==scope and cfg.sources["detail"].labels=={"events":"处理记录数"}


@pytest.mark.parametrize("changed,reason",[
    ("签收后首 6 小时","not_granted"),
    ("提交后首 1 小时","anchor"),
    ("签收前 1 小时","anchor"),
    ("签收后首 1 小时和首 2 小时","ambiguous"),
    ("签收后首 1 小时，包括终点，包含终点","ambiguous"),
    ("签收后首 1 小时之后","ambiguous"),
    ("签收后首 1 小时与全期","ambiguous"),
    ("签收后首 1 小时，不含起点","ambiguous"),
    ("签收后首 1 小时至次日","ambiguous"),
    ("签收后第 1 小时","anchor"),
    ("签收后首 0.1 小时","ambiguous"),
    ("签收后首 1 个小时","ambiguous"),
    ("签收后首 1 小时和前半天","ambiguous"),
    ("签收后首 1 小时，包括终点","ambiguous"),
])
def test_cannot_widen_or_substitute_elapsed_time(tmp_path,changed,reason):
    cfg=workspace(tmp_path)
    ask=Script()
    result=run(cfg,tmp_path,load_tables(cfg,tmp_path),_local_scope(cfg),
               QUESTION.replace("签收后首 1 小时",changed),ask)
    assert result.reason=="event_window_"+reason and result.value is None
    assert not ask.receipts and result.status=="review"


def test_no_clock_no_grant_no_answer_and_no_legacy_fallback(tmp_path):
    cfg=workspace(tmp_path,False)
    assert "clock" not in cfg.model_dump(mode="json")["sources"]["detail"]["event_count"]
    ask=Script()
    result=run(cfg,tmp_path,load_tables(cfg,tmp_path),_local_scope(cfg),QUESTION,ask)
    assert result.reason=="event_window_not_registered" and not ask.receipts
    with pytest.raises(ValueError,match="window_not_applied"):
        plan_files(cfg,tmp_path,QUESTION,ask)
    assert not ask.receipts


def test_no_row_grant_blocks_even_empty_window_metadata(tmp_path):
    cfg=workspace(tmp_path,data="01,hidden1,-1,0,a\n")
    cfg=cfg.model_copy(update={"allow_row_tables":False})
    ask=Script()
    result=run(cfg,tmp_path,load_tables(cfg,tmp_path),_local_scope(cfg),QUESTION,ask)
    assert result.status=="blocked" and result.reason=="row_table_denied"
    assert "event_window" not in result.planning and not ask.receipts


@pytest.mark.parametrize('invalid',["", " 0", "1.0", "1:00", "01", "- 4", "NaN", "1e1", "５"])
def test_do_not_discard_invalid_clocks_even_on_out_of_window_rows(tmp_path,invalid):
    cfg=workspace(tmp_path,data=LOGS.replace("-1,1",invalid+",1"))
    with pytest.raises(ValueError):
        load_tables(cfg,tmp_path)


def test_out_of_scope_duplicates_still_rejected_and_metadata_cannot_rebind(tmp_path):
    cfg=workspace(tmp_path,data=LOGS.replace("hidden7","hidden2"))
    with pytest.raises(ValueError,match="not unique"):
        load_tables(cfg,tmp_path)
    cfg=workspace(tmp_path)
    tables=load_tables(cfg,tmp_path)
    revised=workspace(tmp_path,offset_minutes="last_update")
    assert load_tables(revised,tmp_path)["detail"].resource!=tables["detail"].resource
    with pytest.raises(ValueError,match="stale"):
        select(revised,tables,QUESTION)
    cfg=workspace(tmp_path,data="01,hidden10,-1,10,x\n")
    with pytest.raises(ValueError,match="empty"):
        select(cfg,load_tables(cfg,tmp_path),QUESTION)


@pytest.mark.parametrize("args",[dict(anchor=" "), dict(allowed_minutes=[0]),dict(allowed_minutes=[True]),
                          dict(allowed_minutes=[60,60]),dict(allowed_minutes=[1.5]),dict(allowed_minutes=[525601])])
def test_reject_invalid_grants(tmp_path,args):
    with pytest.raises(ValidationError):
        workspace(tmp_path,**args)


@pytest.mark.parametrize("phrase",[
    "首1h内", "首１Ｈ内", "首个1小时", "前1hr", "前一小时", "前六十分钟",
    "前60mins", "首60min内", "首 1 hour", "1小时内",
])
def test_duration_variants_share_the_authorized_slice(tmp_path,phrase):
    cfg=workspace(tmp_path)
    scope=_local_scope(cfg)
    tables=load_tables(cfg,tmp_path)
    # Non-prefix "内" is accepted only because QUESTION excludes the endpoint.
    res=run(cfg,tmp_path,tables,scope,QUESTION.replace("首 1 小时",phrase),Script())
    assert res.status=="candidate" and res.value["rows"]==[("A",2,2),("B",2,0)]
    _,_,expected=select(cfg,tables,QUESTION)
    assert res.value["lineage"]["event_window"]==expected


@pytest.mark.parametrize("text",[
    "首周","第一班次","前三个工作日","第一个自然日","第7日","首０小时","前半小时",
    "首1.5h","前1h到2h","首 1 小时和次日","首24h内","前1小时，另外给出全程数",
    "前1小时，出库后不计","第 2 个 1h","首1h和首2h内","首1h（含终点）",
    "1h内","首1小时半","首1小时30分","首1h30","首1h（含）","首一十小时",
])
def test_calendar_or_unsupported_shorthand_never_uses_lifetime(tmp_path,text):
    cfg=workspace(tmp_path)
    ask=Script()
    result=run(cfg,tmp_path,load_tables(cfg,tmp_path),_local_scope(cfg),
               "看每次签收后"+text+"的处理记录数",ask)
    assert result.status=="review" and result.reason.startswith("event_window_")
    assert not result.value and not ask.receipts


def test_abbreviated_duration_needs_clock_and_does_not_break_ordinary_identifiers(tmp_path):
    from nexus.harness.event_windows import relevant
    cfg=workspace(tmp_path,grant=False)
    tables=load_tables(cfg,tmp_path)
    with pytest.raises(ValueError,match="not_registered"):
        select(cfg,tables,"签收后前1h内的统计")
    assert not relevant(cfg,"汇总所有 A24home 和 6minors 的处理条目，合计一行")
    assert "event_window" not in run(cfg,tmp_path,tables,_local_scope(cfg),
                                     "按地区汇总所有登记与处理次数",Script()).planning


def test_explicit_chinese_and_english_boundaries_use_the_same_minutes(tmp_path):
    cfg=workspace(tmp_path,allowed_minutes=[1440])
    tables=load_tables(cfg,tmp_path)
    _,_,span=select(cfg,tables,"签收后前二十四小时")
    assert span["stop_minute"]==1440
    eng=workspace(tmp_path,allowed_minutes=[1440],anchor="check in")
    _,_,other=select(eng,load_tables(eng,tmp_path),"first 24hrs after check in")
    assert other["stop_minute"]==span["stop_minute"]
