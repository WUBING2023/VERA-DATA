"""Evidence about serials must not be transferred across scopes."""
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest
from nexus.harness.group_membership import verify


def example(with_registry=False):
    sources={}
    tables={}
    def add(name,pk,rows,*labels):
        cols=[f"f_{name}_{i}" for i in range(len(labels))]
        tables[name]=NS(fields={col:NS(type="text",namespace=role)
                                for col,(_,role) in zip(cols,labels)},
                        records=[{"data":dict(zip(cols,row))} for row in rows])
        sources[name]=NS(primary=cols[:pk],labels={col:label for col,(label,_) in zip(cols,labels)})
    add("s",1,[("a","W"),("b","W"),("c","Z")],("院区代码","unit"),("管理片区",None))
    add("d",1,[("1","a","1","有效"),("2","b","1","有效"),("3","a","1","有效"),
               ("4","a","2","有效"),("5","c","2","有效"),("6","c","3","作废")],
        ("日志号","log"),("院区代码","unit"),("院区内领用单编号","sheet"),("处理结论",None))
    if with_registry:
        add("r",2,[("a","1"),("a","2"),("b","1"),("c","2"),("c","3")],
            ("院区代码","unit"),("院区内领用单编号","sheet"))
    return NS(sources=sources,allow_row_tables=True),tables,{name:f"v_{name}" for name in tables}


BY_EVENT="各管理片区有多少张领用单至少有一次处理结论为有效？每张只计一次。仅列管理片区、张数。"
BY_CODE="在处理结论为有效的记录中，各管理片区有多少种不同的院区内领用单编号？不区分院区。只返回管理片区、种数。"


@pytest.mark.parametrize("with_registry",[True,False])
def test_scopes_change_verified_counts(with_registry):
    cfg=example(with_registry)
    a=verify(BY_EVENT,*cfg)
    b=verify(BY_CODE,*cfg)
    assert a.totals=={"W":3,"Z":1} and b.totals=={"W":2,"Z":1}
    assert a.verified_lookup is None and b.verified_lookup==("r" if with_registry else None)
    assert a.roles["dimension"]==["v_s","f_s_1"]
    if with_registry:
        for suffix in ("请联查三张表。","要求关联登记来源。","按表 r 的说明。","核对登记记录。"):
            assert verify(BY_CODE+suffix,*cfg).verified_lookup is None
    assert a.matches([("Z",1),("W",3)])
    assert not b.matches([("W",3),("Z",1)])
    assert not b.matches([("W",2),("W",2)])
    assert not b.matches([("W",2)])
    assert "作废" not in str(a.roles)
    assert "W" not in str(b.roles)
    assert not verify(BY_CODE.replace("不区分院区。",""),*cfg)
    assert not verify(BY_EVENT.replace("有效","未知"),*cfg)
    assert not verify(BY_EVENT+"至少两次",*cfg)
    assert not verify(BY_EVENT.replace("处理结论为有效","处理结论不是有效"),*cfg)


def test_ambiguous_identity_incomplete_registry_or_denied_data_has_no_claim():
    w,t,a=example(True)
    changed=deepcopy(t)
    changed["d"].fields["extra"]=NS(type="text",namespace="unit")
    assert verify(BY_EVENT,w,changed,a) is None
    changed=deepcopy(t)
    del changed["r"].records[0]
    assert verify(BY_EVENT,w,changed,a) is None
    w.allow_row_tables=False
    assert verify(BY_CODE,w,t,a) is None
