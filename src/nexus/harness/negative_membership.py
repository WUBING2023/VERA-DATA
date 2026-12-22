"""Allow an explicit anti-join only after verifying the surviving parent IDs.

This is a veto check, never a replacement answer. No observed IDs, amounts
or instructions from records are emitted. Positive inclusion remains strict.
"""
from dataclasses import dataclass
import re

from sqlglot import exp
from ..algorithms.relation_proof import _before
from .group_membership import Membership
from .output_grain import _requested


ADVICE = ("To select parents that NEVER had the named outcome, start with the eligible "
          "parents. LEFT JOIN a filtered DISTINCT set of complete detail keys, then "
          "test a right-hand join key IS NULL in WHERE. Include all key parts. "
          "Failed attempts do not imply that a successful attempt never occurred.")

_NEG = re.compile(r"(?:从来没(?:有)?|从没(?:有)?|从未|未曾|不曾)")
_CONFLICT = re.compile(r"并非|并不|排除|除外|以外|不包括|除了|不计|没有.*(?:也不|不算)|"
                       r"是否|比较|还是|或|并且|除去|及其|和未|不是|不含|不符合|截至|之后|之前|去年|本月|近几|上月|\d+年")
_ENUM = re.compile(r"(?:状态|结果|结论|进度|类别|操作类型|事件类型|动作类型)$")


def _projected_ids(node, parent, primary):
    """Follow unmodified IDs from the driving relation. Joined dimensions must not supply them."""
    src=node.args.get("from_")
    if not src or not isinstance(src.this,exp.Table):
        return
    known={parent.casefold():primary}
    predecessors=_before(node)
    for cte in predecessors.expressions if predecessors else ():
        name=cte.alias_or_name.casefold()
        if not name or name in known:
            return
        query=cte.this
        origin=query.args.get("from_")
        if (not isinstance(query,exp.Select) or not origin
                or not isinstance(origin.this,exp.Table) or query.args.get("with_")):
            continue
        cols=known.get(origin.this.name.casefold())
        if not cols:
            continue
        aliases=cte.alias_column_names
        if aliases and len(aliases)!=len(query.selects):
            return
        renamed={}
        items=query.selects
        if len(items)==1 and items[0].is_star and not aliases and not query.args.get("joins"):
            if not any(x.args.get(k) for x in items[0].walk() for k in ("replace","rename","except_")):
                known[name]=cols
            continue
        for i,expr in enumerate(items):
            col=expr.unalias()
            if isinstance(col,exp.Column) and not col.is_star:
                if (col.table or query.args.get("joins")) and col.table.casefold()!=origin.this.alias_or_name.casefold():
                    continue
                key=col.name.casefold()
                if key in renamed:
                    return
                renamed[key]=aliases[i] if aliases else expr.alias_or_name
        path=tuple(renamed.get(c.casefold()) for c in cols)
        if all(path) and len({s.casefold() for s in path})==len(cols):
            known[name]=path
    return known.get(src.this.name.casefold())


@dataclass(frozen=True)
class ExclusionPlan:
    """Only authorized schema roles and request literals; never the measured result."""
    documents: str
    primary: tuple
    qualifier: str
    positive: str
    events: str
    foreign: tuple
    outcome: str
    excluded: str
    locations: str
    local_key: str
    master_key: str
    dimension: str
    amount: str

    def suggestion(self, columns, request):
        """Offer a relational alternative to the model, without executing it."""
        from ..algorithms.sql_checks import quote
        if (len(columns)!=2 or any(not re.fullmatch(r"[\w .（）()\-]{1,60}",v) for v in columns)
                or re.search(r"按月|年份|排序|降序|升序|从高|从低|前几|前[一二三四五六七八九十\d]|"
                             r"最近|区间|按日|之前|之后|折算|转换|换算|四舍五入|[0-9]",request)):
            return
        names={v.casefold() for v in (self.documents,self.events,self.locations)}
        if len(names)!=3 or names & {"eligible_rows","excluded_keys"}:
            return
        val=lambda v:exp.Literal.string(v).sql(dialect="duckdb")
        ids=", ".join(f"p.{quote(k)} AS p{i}" for i,k in enumerate(self.primary))
        refs=", ".join(f"d.{quote(k)} AS d{i}" for i,k in enumerate(self.foreign))
        join=" AND ".join(f"m.p{i}=x.d{i}" for i in range(len(self.primary)))
        return (f"WITH eligible_rows AS (SELECT {ids}, p.{quote(self.amount)} AS amt, "
                f"a.{quote(self.dimension)} AS grp FROM {quote(self.documents)} p "
                f"INNER JOIN {quote(self.locations)} a ON p.{quote(self.local_key)}=a.{quote(self.master_key)} "
                f"WHERE p.{quote(self.qualifier)}={val(self.positive)}), "
                f"excluded_keys AS (SELECT DISTINCT {refs} FROM {quote(self.events)} d "
                f"WHERE d.{quote(self.outcome)}={val(self.excluded)}) "
                f"SELECT m.grp AS {quote(columns[0])}, SUM(CAST(m.amt AS BIGINT)) AS {quote(columns[1])} "
                f"FROM eligible_rows m LEFT JOIN excluded_keys x ON {join} "
                "WHERE x.d0 IS NULL GROUP BY m.grp ORDER BY m.grp")


@dataclass(frozen=True)
class AntiPopulation:
    parent: str
    primary: tuple
    retained: frozenset
    removed: int
    amounts: Membership
    plan: ExclusionPlan | None = None

    def verified(self, db, node, index, right, lost):
        """Compare actual pre-aggregation keys, including multiplicity, not totals."""
        if not self.removed or lost!=self.removed:
            return False
        join=node.args["joins"][index]
        where=node.args.get("where")
        on=join.args.get("on")
        src=node.args.get("from_")
        ids=_projected_ids(node,self.parent,self.primary)
        if join.side!="LEFT" or not where or not on or not ids:
            return False
        left=src.this.alias_or_name
        right_keys=set()
        left_keys=set()
        for term in on.flatten() if isinstance(on,exp.And) else [on]:
            pred=term.unnest()
            if not isinstance(pred,exp.EQ):
                continue
            for a,b in ((pred.this,pred.expression),(pred.expression,pred.this)):
                if (isinstance(a,exp.Column) and a.table.casefold()==left.casefold()
                        and isinstance(b,exp.Column) and b.table.casefold()==right):
                    right_keys.add(b.name.casefold())
                    left_keys.add(a.name.casefold())
        if {c.casefold() for c in ids}!=left_keys:
            return False
        terms=where.this.flatten() if isinstance(where.this,exp.And) else [where.this]
        if not any(isinstance(term,exp.Is) and isinstance(term.expression,exp.Null)
                   and isinstance(term.this,exp.Column) and term.this.table.casefold()==right
                   and term.this.name.casefold() in right_keys for term in (p.unnest() for p in terms)):
            return False
        # Keep just this authorized join prefix. Reject later WHERE dependencies
        # rather than drop them and accidentally certify a different predicate.
        active=node.args["joins"][:index+1]
        owners={left.casefold(),*(j.this.alias_or_name.casefold() for j in active)}
        if any(c.table and c.table.casefold() not in owners for c in where.find_all(exp.Column)):
            return False
        probe=exp.select(*(exp.column(c,table=left,quoted=True) for c in ids)).limit(len(self.retained)+1)
        probe.set("with_",_before(node))
        probe.set("from_",src.copy())
        probe.set("joins",[j.copy() for j in active])
        probe.set("where",where.copy())
        actual=db.execute(probe.sql(dialect="duckdb",comments=False)).fetchall()
        return len(actual)==len(self.retained) and frozenset(actual)==self.retained



def _grouped_sum(request,workspace,tables,aliases,parent,detail,primary,scopes,kept):
    """Bind only a labeled, unconverted integer sum by one declared dimension."""
    fields=[]
    for key,label in workspace.sources[parent].labels.items():
        if key in primary or key not in tables[parent].fields or tables[parent].fields[key].namespace:
            continue
        if not label or len(label)<2:
            continue
        names=[label]
        money=re.fullmatch(r"(.{2,})(分|元|件|次|克|秒|分钟)",label)
        if money and re.search(r"(?:单位(?:是|为)?|以|按)"+re.escape(money[2]),request):
            names.append(money[1])
        if any(re.search(re.escape(v)+r"(?:的)?(?:合计|总额|总和|之和)|(?:汇总|合计)"+re.escape(v),request)
               for v in names):
            fields.append(key)
    others=set(tables)-{parent,detail}
    if len(fields)!=1 or len(others)!=1:
        return
    lookup=others.pop()
    config=workspace.sources[lookup]
    if len(config.primary)!=1:
        return
    master=config.primary[0]
    ns=tables[lookup].fields[master].namespace
    if ns not in scopes:
        return
    grouped=[k for k,label in config.labels.items() if k in tables[lookup].fields and k!=master
             and not tables[lookup].fields[k].namespace and _requested(label,request)]
    if len(grouped)!=1:
        return
    dimension=grouped[0]
    values={}
    for record in tables[lookup].records:
        master_key=record["data"][master]
        label=record["data"][dimension]
        if master_key in values or master_key is None or not isinstance(label,str) or not label.strip():
            return
        values[master_key]=label
    scope=primary[scopes.index(ns)]
    totals={}
    for r in tables[parent].records:
        row=r["data"]
        if tuple(row[k] for k in primary) not in kept:
            continue
        x=row[fields[0]]
        if type(x) not in (int,str) or not re.fullmatch(r"-?(?:0|[1-9][0-9]{0,16})",str(x)):
            return
        label=values.get(row[scope])
        if label is None:
            return
        totals[label]=totals.get(label,0)+int(x)
    if set(totals)==set(values.values()):
        return Membership({"sum":[aliases[parent],fields[0]],"group":[aliases[lookup],dimension]},totals)


def bind(request, workspace, tables, aliases):
    """Resolve a single stated negative event and one positive eligibility value."""
    if (not workspace.allow_row_tables or len(tables)!=3 or _CONFLICT.search(request)
            or len(_NEG.findall(request))!=1 or sum(len(t.records) for t in tables.values())>50000):
        return
    from ..algorithms.explicit_categories import category_context
    mentions = request
    for source in tables:
        cfg = workspace.sources[source]
        mentions = category_context(mentions, cfg.labels, cfg.primary)
    negative=[]
    positive=[]
    for name,table in tables.items():
        cfg=workspace.sources[name]
        for col,label in cfg.labels.items():
            if (col not in table.fields or table.fields[col].namespace or col in cfg.primary
                    or not _ENUM.search(label.strip())):
                continue
            values={r["data"][col] for r in table.records if isinstance(r["data"][col],str)}
            if len(values)>64:
                return
            for val in values:
                if not re.fullmatch(r"[\u3400-\u9fff]{2,10}",val) or val not in mentions:
                    continue
                if mentions.count(val)!=1:
                    return
                prefix=mentions.partition(val)[0]
                negated=_NEG.search(prefix)
                if negated and negated.end()==len(prefix):
                    negative.append((name,col,val))
                elif not re.search(r"(?:不|无|未|非|或|没|没有|不为|不是|不算)$",prefix):
                    positive.append((name,col,val))
    if len(positive)!=1 or len(negative)!=1:
        return
    parent,qualifier,status=positive[0]
    detail,outcome,excluded=negative[0]
    pk=tuple(workspace.sources[parent].primary)
    if detail==parent or not 1<=len(pk)<=4:
        return
    scopes=[tables[parent].fields[c].namespace for c in pk]
    if not all(scopes) or len(set(scopes))!=len(pk):
        return
    foreign=[]
    for role in scopes:
        columns=[c for c,f in tables[detail].fields.items() if f.namespace==role]
        if len(columns)!=1:
            return
        foreign.extend(columns)
    def keys(rows, fields, column, literal):
        return [tuple(r["data"][c] for c in fields) for r in rows
                if column is None or r["data"][column]==literal]
    all_ids=keys(tables[parent].records,pk,None,None)
    candidates=set(keys(tables[parent].records,pk,qualifier,status))
    blocked=set(keys(tables[detail].records,foreign,outcome,excluded))
    if (not all_ids or len(set(all_ids))!=len(all_ids) or not blocked.issubset(set(all_ids))
            or not (candidates - blocked) or not (candidates & blocked)
            or any(type(v) not in (int,str) for k in all_ids for v in k)):
        return
    kept=frozenset(candidates-blocked)
    amounts=_grouped_sum(request,workspace,tables,aliases,parent,detail,pk,scopes,kept)
    if amounts:
        label,dimension=amounts.roles["group"]
        location=next(t for t in tables if aliases[t]==label)
        master=workspace.sources[location].primary[0]
        local=pk[scopes.index(tables[location].fields[master].namespace)]
        plan=ExclusionPlan(aliases[parent],pk,qualifier,status,aliases[detail],tuple(foreign),
                           outcome,excluded,label,local,master,dimension,amounts.roles["sum"][1])
        return AntiPopulation(aliases[parent],pk,kept,len(candidates&blocked),amounts,plan)
