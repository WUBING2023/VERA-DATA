"""R47 dialect-specific parsing. Physical decision tests are used in the regular reader too."""
import re

from sqlglot import exp

from ..algorithms.query_identity import projected_identity, entity_count


def repair_key(task,old,new,db,adapter):
    normalize, clause_hash, BLOCKS = adapter.normalize, adapter.clause_hash, adapter.BLOCKS
    stripped, sql_fields, conjunction = adapter.stripped, adapter.sql_fields, adapter.conjunction
    resolve, sql_text, shape = adapter.resolve, adapter.sql_text, adapter.shape
    if not adapter.RELATION.search(task["question"]):
        return None
    a,b=normalize(old,db),normalize(new,db)
    if not a or not b or a[1]!=b[1]:
        return None
    if any(clause_hash(a[0],fields)!=clause_hash(b[0],fields) for name,fields in BLOCKS.items() if name!="projection"):
        return None
    legacy, revised=a[0],b[0]
    aa=[stripped(x) for x in legacy.expressions]
    bb=[stripped(x) for x in revised.expressions]
    if len(aa)!=len(bb)+1 or len(bb)<1 or any(x.find(exp.AggFunc) for x in aa+bb):
        return None
    refs=sql_fields(legacy,db)
    pred=legacy.args.get("where")
    if not pred:
        return None
    matches=[]
    for piece in conjunction(pred.this):
        if not isinstance(piece,exp.In) or piece.args.get("query") or not isinstance(piece.this,exp.Column):
            continue
        field=resolve(piece.this,refs)
        if not field or not field.pk:
            continue
        vals=[x.this for x in piece.expressions if isinstance(x,exp.Literal)]
        if not 2<=len(vals)==len(piece.expressions)<=10 or len(set(vals))!=len(vals):
            continue
        question=task["question"]
        if not all(re.search(r"(?<!\w)"+re.escape(v)+r"(?!\w)",question,re.I) for v in vals):
            continue
        pos=[i for i,x in enumerate(aa) if isinstance(x,exp.Column) and resolve(x,refs)==field]
        if len(pos)!=1:
            continue
        remainder=[sql_text(x) for i,x in enumerate(aa) if i!=pos[0]]
        if remainder==[sql_text(x) for x in bb]:
            matches.append((field.table,field.name,len(vals),pos[0]))
    if len(matches)!=1:
        return None
    left=shape(old,db,seconds=.8,cap=12000)[1]
    right=shape(new,db,seconds=.8,cap=12000)[1]
    t,c,n,pos=matches[0]
    return projected_identity(left, right, n, pos, t, c)


def repair_count(task,old,new,db,adapter):
    count_node, original_population, shape = adapter.count_node, adapter.original_population, adapter.shape
    resolve, content = adapter.resolve, adapter.content
    NON_ENTITY = adapter.NON_ENTITY
    source=adapter.COUNT_ENTITY.search(task["question"])
    if not source or NON_ENTITY.search(source[1]):
        return None
    a,b=count_node(old,db),count_node(new,db)
    if not a or not b:
        return None
    first,base,lookup=a
    last,changed,fields=b
    if not isinstance(base.this,exp.Distinct) or len(base.this.expressions)!=1 or isinstance(changed.this,exp.Distinct):
        return None
    expr=base.this.expressions[0]
    if not isinstance(expr,exp.Column) or not (f:=resolve(expr,lookup)) or not f.pk:
        return None
    if not content(source[1]) & (content(f.table)|content(f.name)):
        return None
    matching=[candidate for block in fields.values() for candidate in block.values() if candidate.address==f.address]
    if len(matching)!=1:
        return None
    ra=shape(original_population(first,f),db,seconds=.8,cap=12000)[1]
    rb=shape(original_population(last,matching[0]),db,seconds=.8,cap=12000)[1]
    if not ra or ra!=rb or any(v[0] is None for v in ra):
        return None
    aa=shape(old,db,seconds=.8,cap=2)[1]
    bb=shape(new,db,seconds=.8,cap=2)[1]
    return entity_count(ra, rb, aa, bb, f.address)
