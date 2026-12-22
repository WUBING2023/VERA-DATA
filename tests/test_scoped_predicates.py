"""Boundary tests for scoped membership and Chinese location phrases."""
import pytest
from nexus.algorithms.explicit_categories import category_context
from nexus.harness.local_sql import validate_join_scope


META = {"supply":{"depot":"org","number":"unit"},
        "scanner":{"place":"org","tag":"unit"}}
PAIR = [{"supply":["depot","number"],"scanner":["place","tag"]}]
TERMS = "s.depot=x.place AND x.tag=s.number"
CHECK = """SELECT s.depot FROM supply s WHERE s.amount>0 AND NOT EXISTS (
    SELECT 1 FROM scanner x WHERE s.depot=x.place AND x.tag=s.number AND x.note='ok')"""


@pytest.mark.parametrize("negation", ["NOT ", ""])
def test_only_a_structured_host_can_use_proved_membership(negation):
    sql = CHECK.replace("NOT ",negation)
    validate_join_scope(sql, META, membership=PAIR)
    with pytest.raises(ValueError, match="identity_scope"):
        validate_join_scope(sql, META)


@pytest.mark.parametrize("sql",[
    CHECK.replace(TERMS,"s.number=x.tag"),
    CHECK.replace(TERMS,"x.place=s.depot"),
    CHECK.replace(TERMS,"x.tag=s.depot AND x.place=s.number"),
    CHECK.replace(TERMS,"x.tag=s.number OR x.place=s.depot"),
    CHECK.replace(TERMS,"x.tag=s.number AND (x.place=s.depot OR x.place=3)"),
    CHECK.replace(TERMS,TERMS+" AND x.tag=s.amount"),
    CHECK.replace(TERMS,TERMS+" AND x.tag=s.depot"),
    CHECK.replace("1 FROM","COUNT(*) FROM"),
    CHECK.replace("1 FROM","s.depot FROM"),
    CHECK.replace("AND NOT EXISTS","OR NOT EXISTS"),
    CHECK.replace("x.note='ok')","x.note='ok' LIMIT 0)"),
    CHECK.replace("scanner x","scanner x(place,tag,note)"),
    CHECK.replace("scanner x","(SELECT place,tag,note FROM scanner) x"),
    CHECK.replace(TERMS,"s.depot=x.place AND s.number=CAST(x.tag AS BIGINT)"),
    CHECK.replace("scanner x", "scanner x JOIN scanner y ON y.place=x.place"),
])
def test_hidden_dropped_or_wrong_keys_cannot_prove_membership(sql):
    with pytest.raises(ValueError, match="identity_scope"):
        validate_join_scope(sql, META, membership=PAIR)


def test_namespace_is_not_a_status():
    labels = {"org":"院区编码","case":"转诊号","flag":"患者状态"}
    statement = "转诊号在不同院区之间会重复。"
    for text in ("从未处理过的在院患者","所有患者","不在院的患者","在院与不在院各有几人"):
        cleaned = category_context(statement+text,labels,["case","org"])
        assert len(cleaned)==len(statement+text)
        assert cleaned.strip().endswith(text)
        assert cleaned.count("在院")==text.count("在院")
    for ambiguous in ("转诊号在院就有效。", "在院人数。", "转诊号在院区之间转移。", "转诊号在院区之间会重复核查。"):
        assert category_context(ambiguous,labels,["case","org"]) == ambiguous
    assert category_context(statement,labels,["case"]) == statement
    assert category_context(statement,{},["case","org"]) == statement
