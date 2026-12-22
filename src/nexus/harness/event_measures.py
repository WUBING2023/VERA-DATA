"""Reconcile ordered single-row counts against approved parent and event snapshots.

Only interpret a literal list of measures whose subjects match the local
catalogue. No guesses based on an English SQL alias, position or magnitude.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re

from sqlglot import exp,parse_one
from sqlglot.optimizer.scope import Scope,build_scope


@dataclass(frozen=True)
class Measures:
    titles: tuple[str,...]
    roles: tuple[str,...]
    totals: tuple[int,...]
    parent: str
    events: str

    def matches(self, rows, names, sources):
        if (set(sources)!={self.parent,self.events} or len(names)!=len(self.roles)
                or len(rows)!=1 or len(rows[0])!=len(names)):
            return False
        try:
            return all(not isinstance(value,bool) and Decimal(str(value))==n
                       for value,n in zip(rows[0],self.totals,strict=True))
        except (ValueError,InvalidOperation):
            return False

    def proof(self):
        # No values are needed outside the local comparison.
        return dict(labels=list(self.titles),roles=list(self.roles),parent=self.parent,
                    events=self.events,basis="ordered_counts_from_snapshots")

    def projected_total(self,sql,workspace):
        """Prove a pure rename of the requested scalar counts, never an arbitrary one-row CTE.

        Called after the usual source and join guards. The execution path
        must still compare the returned values with both registered snapshots.
        """
        tree=parse_one(sql,read="duckdb")
        if (not isinstance(tree,exp.Select) or not tree.args.get("with_")
                or tree.args["with_"].args.get("recursive")
                or tree.find(exp.Subquery,exp.Window,exp.SetOperation)
                or any(alias.args.get("columns") for alias in tree.find_all(exp.TableAlias))
                or not _plain_select(tree,{"with_"})):
            return False
        joins=list(tree.find_all(exp.Join))
        if len(joins)!=1 or joins[0].side!="LEFT" or not isinstance(joins[0].args.get("on"),exp.EQ):
            return False
        outer=build_scope(tree)
        if not outer or len(outer.selected_sources)!=1:
            return False
        owner,(_,source)=next(iter(outer.selected_sources.items()))
        if not isinstance(source,Scope) or source.outer_columns or not isinstance(source.expression,exp.Select):
            return False
        projections=source.expression.selects
        inner={c.alias_or_name.casefold():c.unalias() for c in projections}
        if len(inner)!=len(projections) or len(inner)!=len(self.roles) or len(tree.selects)!=len(self.roles):
            return False
        for block in tree.find_all(exp.Select):
            if block is tree:
                continue
            if not _plain_select(block,{"joins"}):
                return False
            if block is not source.expression and any(not isinstance(c.unalias(),exp.Column) for c in block.selects):
                return False
        spec=workspace.sources[self.events]
        for col,role in zip(tree.selects,self.roles,strict=True):
            ref=col.unalias()
            if not isinstance(ref,exp.Column) or ref.table and ref.table.casefold()!=owner.casefold():
                return False
            term=inner.get(ref.name.casefold())
            if role=="events":
                if isinstance(term,exp.Coalesce) and term.expressions==[exp.Literal.number(0)]:
                    term=term.this
                if not isinstance(term,exp.Sum) or not _projected_from(source,term.this,self.events,spec.event_count.output):
                    return False
                continue
            if role=="parents_without_events":
                if not isinstance(term,exp.Filter) or not isinstance(term.expression,exp.Where):
                    return False
                condition=term.expression.this
                if (not isinstance(condition,exp.Is) or not isinstance(condition.expression,exp.Null)
                        or not _projected_from(source,condition.this,self.events,spec.primary[0])):
                    return False
                term=term.this
            if not isinstance(term,exp.Count) or not isinstance(term.this,exp.Star) or term.expressions:
                return False
        return True


def _plain_select(node,extra):
    return (isinstance(node,exp.Select) and node.args.get("from_") is not None
            and not any(v for k,v in node.args.items() if k not in {"expressions","from_"}|extra))


def _projected_from(scope,col,table,field):
    """Follow unchanged, unambiguous column projections to a registered physical input."""
    while isinstance(col,exp.Column):
        refs=[ref for name,(_,ref) in scope.selected_sources.items()
              if not col.table or col.table.casefold()==name.casefold()]
        if len(refs)!=1:
            return False
        src=refs[0]
        if isinstance(src,exp.Table):
            return src.name.casefold()==table.casefold() and col.name.casefold()==field.casefold()
        if not isinstance(src,Scope) or src.outer_columns:
            return False
        terms=[p.unalias() for p in src.expression.selects if p.alias_or_name.casefold()==col.name.casefold()]
        if len(terms)!=1:
            return False
        scope,col=src,terms[0]
    return False


def _role(title,parent,event):
    def key(s):
        return (len(s)>=2 and parent.endswith(s))
    def entry(s):
        return (len(s)>=2 and event.endswith(s))
    if re.search("不同|唯一|去重|非重复|重复|平均|最多|最少|以外|以[上下]|有效|无效|特定",title):
        return
    word=re.sub(r"^(?:这段时间(?:内)?|本时段(?:内)?|该时段(?:内)?|期间|窗口内|区间内|全部|所有)","",title)
    miss=re.fullmatch(r"(?:没有|无|未关联到|没有关联到)(.{2,24}?)的(.{2,24}?)(?:总次数|次数|总数|数|数量)",word)
    if miss and entry(miss[1]) and key(miss[2]):
        return "parents_without_events"
    label=re.fullmatch(r"(.{2,30}?)(?:总次数|次数|总数|条数|数|数量)",word)
    if label and key(label[1])!=entry(label[1]):
        return "parents" if key(label[1]) else "events"


def prepare(workspace,tables,request,window):
    if (not window or len(tables)!=2 or window["source"] not in tables
            or not re.search(r"(?:全部|所有|全网|全体|全量)[\u3400-\u9fff]{0,12}?"
                             r"(?:合计(?:成|为)?一行|(?:只|仅)(?:给出|返回|输出)一行|汇总(?:为|成)一行)",request)
            or re.search(r"仅限|只看|只算|只统计|只纳入|仅统计|排除|去掉|状态|至少|超过|最多|少于|剔除|筛选|合格|[=<>]",request)):
        return
    match=re.search(r"(?:依次(?:列出|给出|显示|输出|返回)|按顺序(?:列出|输出|返回)|只输出|仅输出)"
                    r"\s*([\u3400-\u9fff、，, ]{5,144})[。.!！]?\s*$",request)
    if not match:
        return
    labels=tuple(t.strip() for t in re.split(r"[、，,]",match[1]))
    if not 2<=len(labels)<=3:
        return
    detail=window["source"]
    parent=next(k for k in tables if k!=detail)
    events,master=workspace.sources[detail],workspace.sources[parent]
    if (not events.event_count or master.event_count or len(events.primary)!=1
            or len(master.primary)!=1 or tables[detail].resource!=window["snapshot"]):
        return
    rid,eid=master.primary[0],events.primary[0]
    namespace=tables[parent].fields[rid].namespace
    if not namespace or namespace!=tables[detail].fields[eid].namespace:
        return
    output=events.event_count.output
    unit=re.sub(r"(?:编号|标识|号码|序号|代码|号|ID)$","",master.labels.get(rid,""),flags=re.I)
    volume=events.labels.get(output,"").split("。",1)[0].split("的")[-1]
    event=re.sub(r"(?:总次数|总数|条数|数量|次数|数)$","",volume)
    if not unit or not event or unit==event:
        return
    roles=tuple(_role(label,unit,event) for label in labels)
    if None in roles or len(set(roles))!=len(roles):
        return
    record_ids=[r["data"][rid] for r in tables[parent].records]
    linked=[r["data"][eid] for r in tables[detail].records]
    registered=set(record_ids)
    with_event=set(linked)
    if (not registered or len(registered)!=len(record_ids) or len(with_event)!=len(linked)
            or not with_event<=registered or any(not (v is not None and str(v).strip()) for v in registered)):
        raise ValueError("event_window_parent_conflict")
    totals=dict(parents=len(registered),parents_without_events=len(registered-with_event),
                events=sum(r["data"][output] for r in tables[detail].records))
    return Measures(labels,roles,tuple(totals[k] for k in roles),parent,detail)
