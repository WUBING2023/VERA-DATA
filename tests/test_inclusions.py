"""Invented materials and service codes. No benchmark IDs, questions or outputs."""
import pytest

from nexus.algorithms.inclusions import Catalogue, Rule, compare


def kit():
    return Catalogue([("001","阀块"),("002","力矩表"),("003","橡胶圈"),
                      ("a","Valve"),("ab","Valve XL"),("b","Gasket"),("c","Meter")])


def test_same_slip_only():
    c=kit()
    notices=[("W","耗材确认\n1. 采购阀块时，必须同时包含橡胶圈、力矩表。")]
    checked,counts=compare(c,notices,{("南","01"):{"002","001"},("北","01"):{"003","002","001"},
                                       ("南","02"):{"003"}})
    assert len(checked)==4 and counts==dict(sets=3,articles=1,unresolved_clauses=0,
                                        requirements=1,checked_sets=2,missing=1,rows=4)
    assert [row for row in checked if row[-1]=="缺少"]==[["南","01","W",2,"001","003","缺少"]]
    with pytest.raises(ValueError,match="unknown_item"):
        compare(c,notices,{("南","01"):{"1","2"}})
    with pytest.raises(ValueError,match="invalid_policy"):
        compare(c,notices*2,{})
    with pytest.raises(ValueError,match="incomplete_identifier"):
        compare(c,notices,{("","01"):{"001"}})


def test_catalogue_collision_and_long_name():
    c=kit()
    assert c.parse("Valve XL requires a Gasket.")[0]==[]
    assert c.parse("Valve XL requires Gasket and Meter.")[0]==[Rule(1,"ab",("b","c"))]
    assert c.parse("2. Valve Kit: When purchasing Valve, customers must also include the Gasket and Meter in their package.")[0]==[Rule(1,"a",("b","c"))]
    ambiguous=Catalogue([(1,"AX"),(5,"Ax"),(2,"组件")])
    assert not ambiguous.parse("组件必须配备 AX。")[0]
    with pytest.raises(ValueError,match="duplicate_code"):
        Catalogue([(1,"甲"),("1","乙")])


@pytest.mark.parametrize("line",[
    "阀块建议配备力矩表。","阀块需要配备橡胶圈或力矩表。","阀块必须同时包含力矩表和未登记配件。",
    "阀块必须同时配备力矩表。例外情况请参阅附录。","仅当达到数量，阀块必须配备力矩表。",
    "阀块不需要配备力矩表。","阀块必须配备力矩表和阀块。",
    "Valve must also consider purchasing Meter.", "Valve must include Gasket or Meter.",
    "Valve must include Gasket and Meter unless waived.", "Valve must include Gasket for new customers.",
    "Valve must include Gasket. Exceptions apply.", "Valve must include a Meter with prior approval.",
    "Valve XL bundle: Valve requires a Meter.","Valve must include Meter and Meter.",
    "Valve must include Gasket and Spring.", "Valve must include Gaskets."
])
def test_no_partial_requirement(line):
    assert not kit().parse(line)[0]
