"""Read-only membership of a document as a whole, separate from its lines.

A line number identifies a line. Requiring it on a second copy of an order
would also *select* that line. Instead retain all declared parent components
and project membership flags without any self-join or change in row count.
"""
from dataclasses import dataclass
from collections import defaultdict
import re

from sqlglot import exp, parse_one

from ..algorithms.sql_checks import quote,require
from ..store import canonical


INSTRUCTION=(
    "Each document flag is an integer constant on ALL its lines. 1 means the named category "
    "appears anywhere in that document, 0 means absent. The scope already includes every local key. "
    "For a document filter use one flat SELECT with the appropriate flags = 1 or = 0 in WHERE, "
    "no self-join or CTE. Combine flags according to the question. Sum original amounts, never "
    "distinct amounts. For a whole-document total keep all its lines. For only the other items, "
    "also exclude the named category using the original item field. Do not group by line id. "
    "Use only columns requested in the answer."
)

_LINE=re.compile(r"(?:(?:[一-鿿]{1,8})?(?:内|明细|项目))?行(?:号|序号|编号)|"
                 r"(?:(?:order|invoice|receipt|document|item)[ _])?line[ _](?:no|number|id|index)",re.I)
_DOC=re.compile(r"(?P<kind>小票|单据|票据|结算单|订单|工单|出库单|领料单|采购单|凭证|发票|处方|"
                r"[一-鿿]{1,6}单)(?:号码|编号|流水号|号|标识)$|"
                r"\b(?P<english>order|receipt|voucher|invoice|ticket|document|prescription)[ _](?:number|no|id)$",re.I)
_CATEGORY=re.compile(r"(?:品类|货类|[一-鿿]{1,9}(?:种类|品类|类别|品名|分类|类型)|"
                     r"(?:item|product|line|material|service)[ _](?:type|category|class|kind))",re.I)
_WHOLE=re.compile(r"整(?:张|份|笔|个)?(?:票|单|发票|凭证|订单)|全部(?:商品|项目|明细|条目|货品|行)|"
                  r"所有(?:商品|明细|项目|货品|行)|\b(?:entire|whole|all (?:items|lines))\b",re.I)


@dataclass
class Scope:
    table: str
    parent: tuple
    field: str
    flags: dict
    incidence: dict
    whole: bool
    expected: str | None

    def columns(self,record):
        members=self.incidence[tuple(record[k] for k in self.parent)]
        return {flag:int(term in members) for flag,term in self.flags.items()}

    def describe(self):
        return dict(source=self.table,document_key=list(self.parent),line_category=self.field,
                    has_category=self.flags)

    def guide(self):
        return INSTRUCTION+" "+canonical(self.describe())

    def validate(self,db):
        """Check all bound observations with an independent SQL window in the private store."""
        partition=", ".join(map(quote,self.parent))
        checks=[]
        for name in self.flags:
            checks.append(f"{quote(name)} IS DISTINCT FROM MAX(CASE WHEN {quote(self.field)}=? "
                          f"THEN 1 ELSE 0 END) OVER (PARTITION BY {partition})")
        sql=f"SELECT count(*) FROM (SELECT 1 FROM {quote(self.table)} QUALIFY {' OR '.join(checks)})"
        require(not db.execute(sql,list(self.flags.values())).fetchone()[0],"document_scope_mismatch")

    def covers(self,stmt,source):
        """Check the actual filter path, never a flag in a dead projection.

        For an explicit whole-document amount, line filters and selective
        aggregation would silently remove parts of the qualifying document.
        Additional business criteria need their own scope rather than a guess.
        """
        tree=parse_one(stmt,read="duckdb")
        selected=tree.args.get("where")
        if (not isinstance(tree,exp.Select) or selected is None or tree.find(
                exp.Join,exp.With,exp.Subquery,exp.SetOperation) or
                len(list(tree.find_all(exp.Table)))!=1 or tree.find(exp.Table).name.casefold()!=source.casefold()):
            return False
        fields={v.name.casefold() for v in selected.find_all(exp.Column)}
        if not self.flags.keys()<=fields:
            return False
        if self.whole or self.expected=="other":
            allowed=set(self.flags)|{c.casefold() for c in self.parent}
            if self.expected=="other":
                allowed.add(self.field.casefold())
            if not fields<=allowed:
                return False
            if tree.find(exp.Filter,exp.Case,exp.If,exp.Window) or any(s.find(exp.Distinct) for s in tree.find_all(exp.Sum)):
                return False
            if self.expected and not _logical_filter(selected.this,self.flags,self.expected,self.field):
                return False
        return True


def _connective(request,terms):
    # Only bind explicit, short, adjacent connectives. A more detailed
    # statement can still use the measured features; no logic is invented.
    left=request[:request.index(terms[0])]
    if re.search(r"(?:不含|没有|未含|不包括|不买|未买|排除|without|excluding)\s*(?:买|买过|购买)?$",left,re.I):
        return "none" if len(terms)==1 else None
    if len(terms)==1:
        return "has"
    if len(terms)!=2:
        return
    sep=request[request.index(terms[0])+len(terms[0]):request.index(terms[1])].strip()
    if re.fullmatch(r"(?:或者|或|或是|or)",sep,re.I):
        return "either"
    if re.fullmatch(r"(?:和|与|及|以及|并且有|and)",sep,re.I):
        return "both"
    if re.fullmatch(r"(?:[，,]?\s*(?:但|并|却|而)?(?:没有|没|不|未)(?:买过?|购买|包含|含)?|but not|without)",sep,re.I):
        return "except"


def _logical_filter(clause,flags,expected,field):
    """Check the truth table even for absent combinations. Names alone prove nothing."""
    def evaluate(x,inputs):
        x=x.unnest()
        if isinstance(x,exp.Column) and x.name.casefold() in inputs:
            return inputs[x.name.casefold()]
        if isinstance(x,exp.Literal) and x.is_number and x.this in ("0","1"):
            return int(x.this)
        if expected=="other" and isinstance(x,exp.Literal) and x.is_string and x.this in flags.values():
            return x.this
        if isinstance(x,exp.Not):
            return not evaluate(x.this,inputs)
        for kind,op in ((exp.EQ,lambda a,b:a==b),(exp.NEQ,lambda a,b:a!=b),
                        (exp.GT,lambda a,b:a>b),(exp.LT,lambda a,b:a<b),
                        (exp.And,lambda a,b:a and b),(exp.Or,lambda a,b:a or b)):
            if isinstance(x,kind):
                return op(evaluate(x.this,inputs),evaluate(x.expression,inputs))
        raise ValueError("predicate_too_complex")
    for bits in range(1<<(len(flags)+int(expected=="other"))):
        inputs={name:(bits>>i)&1 for i,name in enumerate(flags)}
        if expected=="other":
            # If the current line has the requested category its document
            # must contain it, so there are only three attainable states.
            if bits==2:
                continue
            inputs[field.casefold()]=next(iter(flags.values())) if bits==3 else None
            target=bits==1
        elif expected=="none":
            target=bits==0
        elif expected=="both":
            target=bits==3
        elif expected=="either":
            target=bits!=0
        else:
            target=bits==1
        try:
            if bool(evaluate(clause,inputs))!=target:
                return False
        except (ValueError,TypeError):
            return False
    return True


def bind(workspace,tables,request):
    """Require an authorized line identity, one explicit document and one literal category field."""
    if (len(tables)!=1 or not workspace.allow_row_tables
            or not (_WHOLE.search(request) or re.search(
                r"其余|以外|之外|其他商品|其他项目|other (?:items|lines)",request,re.I))
            or re.search(r"截止|截至|最近|期间|时间|日期|退款|作废|退货|撤销|取消|状态|分母|比例|百分比|"
                         r"[上本这前下每去近今昨当]个?(?:月|季度|年|周|星期|日)|[今昨前]天|"
                         r"每月|每年|\d+[年月日天]|[<>]|(?:last|between|since|before|after|refund|cancel|status)\b",
                         request,re.I)):
        return
    table,data=next(iter(tables.items()))
    spec=workspace.sources[table]
    labels=getattr(spec,"labels",None) or {}
    line=[k for k in spec.primary if _LINE.fullmatch(labels.get(k,"").strip())]
    if len(line)!=1 or not 2<=len(spec.primary)<=6 or not data.records:
        return
    parent=tuple(k for k in spec.primary if k!=line[0])
    docs=[]
    for k in parent:
        m=_DOC.search(labels.get(k,"").strip().split("内")[-1])
        if m and re.search(re.escape(m["kind"] or m["english"]),request,re.I):
            docs.append(k)
    if len(docs)!=1 or any(data.fields[k].type not in ("text","integer") for k in spec.primary):
        return
    if re.search(r"跨店合并|按同号|忽略[^。]{0,5}(?:编号|门店|范围)|\bignore (?:local|store|scope)",request,re.I):
        return
    choices=[]
    for field,label in labels.items():
        if (field in spec.primary or field not in data.fields or data.fields[field].namespace or
                data.fields[field].type!="text" or not _CATEGORY.fullmatch(label.strip())):
            continue
        distinct=set()
        for rec in data.records:
            v=rec["data"][field]
            if not isinstance(v,str) or not v or v.strip()!=v or len(v)>64:
                break
            distinct.add(v)
            if len(distinct)>256:
                break
        else:
            terms=[v for v in distinct if re.fullmatch(r"[一-鿿]{2,18}|[a-zA-Z][a-zA-Z0-9 -]{1,31}",v) and
                   (v in request if not v.isascii() else re.search(r"(?<!\w)"+re.escape(v)+r"(?!\w)",request))]
            if (2<=len(distinct) and 1<=len(terms)<=4 and
                    not any(v!=w and v in w for v in terms for w in distinct)):
                choices.append((field,sorted(terms,key=request.index)))
    if len(choices)!=1:
        return
    field,terms=choices[0]
    flags={f"nx_doc_has_{i}":v for i,v in enumerate(terms,1)}
    if flags.keys() & {k.casefold() for k in data.fields}:
        return
    incidence=defaultdict(set)
    keys=set()
    for rec in data.records:
        row=rec["data"]
        p=tuple(row[k] for k in parent)
        key=(*p,row[line[0]])
        if key in keys or any(v is None or not str(v).strip() or str(v).strip()!=str(v) for v in key):
            return
        keys.add(key)
        incidence[p].add(row[field])
    if not any(len(s)>1 for s in incidence.values()):
        return
    whole=bool(_WHOLE.search(request)) and not re.search(
        r"以外|除外|扣除|另算|其余|之外|其他商品|\bother items\b",request,re.I)
    logic=_connective(request,terms) if whole else None
    if not whole and len(terms)==1 and re.search(
            r"除(?:去)?"+re.escape(terms[0])+r"(?:以外|之外|外)",request):
        logic="other"
    return Scope(table,parent,field,flags,dict(incidence),whole,logic)
