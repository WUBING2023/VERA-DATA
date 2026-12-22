"""Real product tools with scripted plans. This is not model accuracy."""
import json
import sys
from pathlib import Path

import pytest
from sqlglot.errors import SqlglotError

from nexus.algorithms import ALGORITHMS, classify, lookup
from nexus.algorithms.coverage import compare_text_sources
from nexus.algorithms.groups import extremes, verify_extremes
from nexus.algorithms.routing import contributing, performed
from nexus.algorithms.sql_checks import checked_select
from nexus.harness.extensions import _allows_null
from nexus.harness.local import LocalWorkspace, plan_files

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from examples.operations import STEPS, scripted
from research.eight_examples import EXAMPLES, prepare
from research.score_eight_examples import compare

QUESTIONS = {
    "seek": [
        "哪些表可以用运单号关联？",
        "想给订单补充签收信息，到哪个表找？",
        "有没有可关联的商家数据源",
        "在数据湖检索与科室编号重合的列",
        "Find joinable tables for my shipping codes"
    ],
    "clean": [
        "去掉金额里的千分位",
        "把订单日期统一成同一种格式",
        "把交货时间转成标准日期",
        "不同文件的重量换算成千克",
        "Normalize the receipt dates"
    ],
    "fuse": [
        "三个系统说法不一致，按两票通过",
        "商品主数据去重",
        "合并多份客户档案",
        "把两个目录的同义字段对应起来",
        "Resolve duplicate customers by majority vote"
    ],
    "link": [
        "把新实体链接到原知识图谱",
        "生成 RDF 三元组",
        "同名同类型的条目怎么对齐",
        "把别名指向已有节点",
        "Update the ontology with new triples"
    ],
    "investigate": [
        "跨库调查退款原因",
        "结合付款表和供应商表统计已支付金额",
        "打通仓库、结算两个系统查找差异",
        "追查采购单与发票的核对结果",
        "Reconcile sales across databases"
    ],
    "query": [
        "各门店销售额合计最高的是哪家",
        "列出扣款最多的五个部门",
        "查询今年每个月的签收笔数",
        "平均住院天数是多少",
        "What was the highest amount in the catalog?"
    ],
    "build": [
        "把昨天新增订单增量写入数仓",
        "建表保存部门月统计",
        "同步成功了吗",
        "刷新每日对账汇总表",
        "Build a target table for daily balances"
    ],
    "curate": [
        "帮我挑选更适合微调的语料",
        "哪个训练集最符合我们的目标问答",
        "测一下问答对的完整性",
        "看一下三份训练数据质量",
        "Select a training corpus for mathematical reasoning"
    ],
    "none": [
        "你好",
        "下载全部文件并公开",
        "对这个问题你怎么看",
        "禁止清洗，不要合并记录",
        "今天是星期几"
    ]
}
@pytest.mark.parametrize("key", EXAMPLES)
def test_local_execution(key, tmp_path):
    root = tmp_path / key
    question, settings = prepare(key, root)
    before = {p: p.read_bytes() for p in root.iterdir()}
    result = plan_files(LocalWorkspace.model_validate(settings), root, question, scripted(STEPS[key]))
    assert result.status == "candidate", result.reason
    assert compare(key, result.value, result.trace)
    assert result.planning["route"]["primary"] == (key if key != "combined" else "query")
    assert result.planning["contributing"] == ([key] if key != "combined" else ["clean", "query"])
    assert before == {p: p.read_bytes() for p in root.iterdir()}


@pytest.mark.parametrize("key,questions", QUESTIONS.items())
def test_intent_development_examples(key, questions):
    for request in questions:
        suggestion = classify(request)
        assert (suggestion["primary"] or "none") == key, request
        assert request not in str(suggestion)


def test_registry_is_shared():
    from nexus.bench.__main__ import PROFILES
    assert {entry.key for entry in ALGORITHMS} == set(PROFILES) == set(EXAMPLES) - {"combined"}
    for entry in ALGORITHMS:
        assert entry == lookup(entry.project) == lookup(entry.benchmark.lower())
        assert entry.public()["name"].startswith("Nexus ")
    with pytest.raises(ValueError):
        lookup("../../path")
    for request in ["", " ", None, "a"*4001]:
        with pytest.raises(ValueError):
            classify(request)


def test_discard_detours():
    def call(origin, handle, inputs, final=False):
        return dict(origin=origin, usable=True, result_handle=handle, handles=inputs, deliverable=final)
    trace = [call("BIRD", "out1", ["table"]), call("AutoDCWorkflow", "out2", ["table"]),
             call("MaDI-Bench", "out3", ["out2"], True)]
    assert performed(trace) == ["query", "clean", "fuse"]
    assert contributing(trace) == ["clean", "fuse"]


@pytest.mark.parametrize("change", ["no_grant", "identity", "no_rows", "decimal", "leading_zero", "overflow"])
def test_cannot_broaden_numeric_grant(tmp_path, change):
    root = tmp_path/"fixture"
    question, settings = prepare("clean", root)
    if change == "no_grant":
        settings["writable"] = {}
    elif change == "identity":
        settings["sources"]["arrivals"]["columns"]["quantity"] = "account"
    elif change == "no_rows":
        settings["allow_row_tables"] = False
    else:
        source = root/"arrivals.ndjson"
        bad = {"decimal": "1.25", "leading_zero": "0012", "overflow": str(2**63)}[change]
        source.write_text(source.read_text(encoding="utf8").replace("1,250.00", bad), encoding="utf8")
    result = plan_files(LocalWorkspace.model_validate(settings), root, question, scripted(STEPS["clean"]))
    assert result.status in {"blocked", "review"}
    assert not result.planning["contributing"]


@pytest.mark.parametrize("extra", ["alias", "duplicate", "moved"])
def test_header_drift_and_grants(tmp_path, extra):
    root = tmp_path/"fixture"
    question, settings = prepare("clean", root)
    config = settings["sources"]["arrivals"]
    if extra == "alias":
        config["headers"]["another"] = "other"
    elif extra == "duplicate":
        config["columns"]["another"] = None
        config["headers"]["another"] = "到货数量"
    else:
        config["headers"]["quantity"] = "到货数量新版"
    with pytest.raises(ValueError):
        plan_files(LocalWorkspace.model_validate(settings), root, question, scripted(STEPS["clean"]))


def test_nullable_vote_requires_explicit_choice(tmp_path):
    assert _allows_null("不一致时留空")
    for request in ("冲突不能留空", "冲突时不要给我空值", "合并并给出多数票", "never leave conflicts blank",
                    "冲突留空不可接受", "avoid nulls for conflicts", "conflicts blank is not allowed"):
        assert not _allows_null(request)
    root = tmp_path/"fixture"
    _, settings = prepare("fuse", root)
    result = plan_files(LocalWorkspace.model_validate(settings), root, "按多数票合并，冲突不能留空",
                        scripted(STEPS["fuse"]))
    assert result.status == "blocked"
    assert "vote_with_exceptions" not in result.planning["route"]["tools"]


def test_extreme_groups_exact():
    data = [("A", 3), ("B", 1), ("B", 2), ("C", -4)]
    result = extremes(data, "highest")
    assert verify_extremes(data, "highest", result) and len(result) == 2
    assert not verify_extremes(data, "highest", result[:1])
    assert extremes(data, "lowest") == [dict(group="C", rows=1, total=-4)]
    for bad in [[("A", True)], [("", 2)], [("x", 2**63 - 1), ("x", 1)], [("A", 3), (2, 3)]]:
        assert extremes(bad, "highest") is None


def test_source_ranking_keeps_silent_targets():
    actual = compare_text_sources(["测试数据", "远方"], [("a", "测试数据"), ("b", "")])
    assert [item["coverage"] for item in actual] == [0.5, 0.]
    assert actual[0]["targets"] == 2
    for data in [([], [("a", "ok")]), (["a"], [("", "hi")]), (["?"], [("a", "no")])]:
        with pytest.raises(ValueError):
            compare_text_sources(*data)


@pytest.mark.parametrize("text", [
    "SELECT * FROM a; DELETE FROM a",
    "SELECT * FROM other",
    "SELECT * FROM temp.a",
    "SELECT * FROM a UNION SELECT * FROM hidden",
    "SELECT load_extension('anything') FROM a",
    "SELECT * FROM read_csv('foo.csv'), a",
    "WITH x AS (SELECT * FROM private) SELECT * FROM a JOIN x ON TRUE",
    "SELECT * FROM a INTO result",
    "WITH RECURSIVE x AS (SELECT * FROM a) SELECT * FROM x",
])
def test_sql_guard(text):
    with pytest.raises((ValueError, SqlglotError)):
        checked_select(text, "duckdb", ["a"])
    assert checked_select("WITH x AS (SELECT * FROM a) SELECT COUNT(*) FROM x", "sqlite", ["a"]) == ["a"]


def test_public_cli_never_infers_grants(tmp_path, capsys):
    from nexus.__main__ import main
    assert main(["--catalog"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 8
    assert main(["清洗入库单日期"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "suggestion"
    old = tmp_path / "protected.json"
    old.write_text("safe")
    with pytest.raises(SystemExit):
        main(["查库", "--config", "missing", "--output", str(old)])
    assert old.read_text() == "safe"


def _invocations(tmp_path, key, suffix="", *, allow=None):
    from nexus.harness.agent import registry
    from nexus.harness.extensions import routed_methods
    from nexus.harness.local import _local_scope
    from nexus.harness.workspace import Workspace

    root = tmp_path / "demo"
    question, raw = prepare(key, root)
    if allow is not None:
        raw["allow_row_tables"] = allow
    spec = LocalWorkspace.model_validate(raw)
    question += suffix
    inputs = {k: source.load(root, k) for k, source in spec.sources.items()}
    methods = routed_methods(classify(question), question)
    work = Workspace(inputs, _local_scope(spec), spec.writable, spec.max_steps, methods,
                     allow_row_tables=spec.allow_row_tables)
    return work, {tool.name: tool for tool in registry(work, requirement=question)}


@pytest.mark.parametrize("correction", [["out2"], ["out1", "out2"]])
def test_multiple_directions_have_one_chance_without_delivering_either(tmp_path, correction):
    work, tools = _invocations(tmp_path, "seek")
    tools["rank_links"].invoke(dict(inputs=["receipts", "shipments", "storage"], column="tracking"))
    tools["rank_links"].invoke(dict(inputs=["shipments", "receipts", "storage"], column="waybill"))
    left = work.remaining
    feedback = tools["finish"].invoke(dict(inputs=["out1", "out2"]))
    assert work.terminal is None and work.remaining == left - 1 and "WF-" not in feedback
    assert json.loads(feedback)["reports"]["out2"]["base"] == "shipments"
    tools["finish"].invoke(dict(inputs=correction))
    if len(correction) == 1:
        assert work.terminal.value == work.results["out2"]
        assert [step["deliverable"] for step in work.terminal.trace] == [False, True]
    else:
        assert work.terminal.reason == "ambiguous_reference" and work.terminal.value is None


def test_explicit_reverse_comparisons_still_allowed(tmp_path):
    work, tools = _invocations(tmp_path, "seek", "需要双向比较。")
    tools["rank_links"].invoke(dict(inputs=["receipts", "shipments", "storage"], column="tracking"))
    tools["rank_links"].invoke(dict(inputs=["shipments", "receipts", "storage"], column="waybill"))
    tools["finish"].invoke(dict(inputs=["out1", "out2"]))
    assert set(work.terminal.value) == {"out1", "out2"}


@pytest.mark.parametrize("allow, extra, expected", [
    (True, "", "verified_steps"), (False, "", "row_table_denied"),
    (True, "更正，只交汇总。", "unconfirmed_detail"), (True, "不要输出明细。", "unconfirmed_detail"),
])
def test_quote_hint_never_grants_delivery_or_overrides_summary(tmp_path, allow, extra, expected):
    work, tools = _invocations(tmp_path, "fuse", extra, allow=allow)
    tools["vote_with_exceptions"].invoke(dict(inputs=["inspection"], first="warehouse", second="carrier",
                                              third="supplier", target="consensus"))
    message = json.loads(tools["finish"].invoke(dict(inputs=["out1"])))
    if allow:
        assert work.terminal is None
        literal = "保留原始三列和每一行"
        if extra:
            assert "literal_row_request" not in message
        else:
            assert message["literal_row_request"] == literal
        tools["finish"].invoke(dict(inputs=["out1"], row_request=literal))
    assert work.terminal.reason == expected
    assert bool(work.terminal.value) == (expected == "verified_steps")


def test_no_detail_hint_from_negative_request():
    from nexus.harness.agent import _detail_quote
    for request in ("我不需要返回每一条明细。", "Show the summary only, do not return all records.",
                    "只返回汇总，不需要明细。", "没有要求输出", "不要返回每行。"):
        assert _detail_quote(request) is None


def test_server_workflow_routes_only_owner_projection_without_publishing(tmp_path, monkeypatch):
    from dataclasses import replace
    from fastapi.testclient import TestClient
    from nexus.api import create_app
    from nexus.harness.agent import LocalPlanner
    from nexus.harness.contracts import AgentWorkspace
    from nexus.model import ChatModel
    from test_optimization import APPROVER, OTHER, OWNER, ROOT, SyntheticModel, sample, submit

    # Only the decision is scripted. Exercise the actual HTTP authorization,
    # persisted workflow, source projection, registered method and verification.
    demo = sample(tmp_path, SyntheticModel())
    workspace = AgentWorkspace(columns={"receipts": ("supplier_code", "amount")})
    settings = replace(demo, autonomy=demo.autonomy.model_copy(update={
        "agent_workspaces": {"governance": workspace},
    }))
    with TestClient(create_app(settings)) as starter:
        run = submit(starter)
        assert run["state"] == "awaiting_release"
    local = replace(settings, model=ChatModel("http://127.0.0.1:1/v1", "fixture", "unused"))
    calls = []

    def choose(self, question, work):
        assert list(work.tables) == ["receipts"]
        assert set(work.tables["receipts"].fields) == {"supplier_code", "amount"}
        call = work.call("extreme_groups", ["receipts"],
                         dict(group="supplier_code", amount="amount", direction="highest"))
        work.finish([call["result"]])
        calls.append(work.terminal.value)
        return work.terminal

    monkeypatch.setattr(LocalPlanner, "run", choose)
    url = f"{ROOT}/{run['id']}"
    request = dict(requirement="查询哪些供应商的金额合计最高，包括并列。")
    with TestClient(create_app(local)) as client:
        for headers in (OTHER, APPROVER):
            assert client.post(url+"/agent", headers=headers, json=request).status_code == 404
        response = client.post(url+"/agent", headers=OWNER, json=request).raise_for_status()
        outcome = response.json()
        assert outcome["status"] == "candidate"
        assert outcome["planning"]["route"]["primary"] == "query"
        assert outcome["planning"]["contributing"] == ["query"]
        assert calls == [[dict(group="a-02", rows=2, total=66)]]
        assert "a-02" not in response.text and "private-receipt-canary" not in response.text
        current = client.get(url, headers=OWNER).raise_for_status().json()
        assert current["state"] == run["state"] and current["plan_digest"] == run["plan_digest"]
