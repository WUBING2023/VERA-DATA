"""Check the physical form of an explicitly labelled standalone calendar month."""
import re

from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import traverse_scope


_PERIOD = re.compile(r"(?<!\d)(0?[1-9]|1[0-2])月?\s*(?:至|到|—|~|～|-)\s*(0?[1-9]|1[0-2])月")
_MONTH = re.compile(r"(0?[1-9]|1[0-2])(月?)")
_SKIP = re.compile(r"""原样|字面|原值|精确匹配|按编码|包含文字|不含|除外|跨年|["“”‘’']""")


def profile(request, workspace, tables, aliases, observed):
    """Use approved labels and local shape only. No example cells go to the model."""
    if not workspace.allow_row_tables or _SKIP.search(request):
        return
    ranges = _PERIOD.findall(request)
    if len(ranges) != 1:
        return
    start, end = map(int, ranges[0])
    if start >= end:
        return
    fields = []
    for name, table in tables.items():
        src = workspace.sources[name]
        for col, label in (getattr(src, "labels", {}) or {}).items():
            field = table.fields.get(col)
            if (field and not field.namespace and name in aliases
                    and col in observed[aliases[name]]["columns"]
                    and re.fullmatch(r"(?:[\u3400-\u9fff]{1,6}的?)?月份|month(?:[ _]?(?:number|num|of[ _]?year))?",
                                     label.strip(), re.I)):
                fields.append((name, col))
    if len(fields) != 1:
        return
    name, col = fields[0]
    pads, suffixes = set(), set()
    for row in tables[name].records:
        value = row["data"].get(col)
        if value is None:
            continue
        match = _MONTH.fullmatch(str(value))
        if not match:
            return
        suffixes.add(match[2])
        if int(match[1]) < 10:
            pads.add(len(match[1]))
        if len(pads) > 1 or len(suffixes) > 1:
            return
    if not pads or not suffixes:
        return
    return dict(source=aliases[name], column=col, format="M"*pads.pop()+suffixes.pop(), start=start, end=end)


def align(sql, binding):
    """Maintain exactly the user's inclusive range. Never supply a missing month."""
    tree = parse_one(sql, read="duckdb")
    changed = 0
    for scope in traverse_scope(tree):
        select = scope.expression
        clause = select.args.get("where")
        if not isinstance(select, exp.Select) or not clause or len(scope.selected_sources) != 1:
            continue
        alias, (_, source) = next(iter(scope.selected_sources.items()))
        if not isinstance(source, exp.Table) or source.name.casefold() != binding["source"].casefold():
            continue
        cond = clause.this.unnest()
        for term in (cond.flatten() if isinstance(cond, exp.And) else [cond]):
            if not isinstance(term,exp.In) or not isinstance(term.this,exp.Column):
                continue
            column = term.this
            if ((column.table and column.table.casefold() != alias.casefold())
                    or column.name.casefold() != binding["column"].casefold()):
                continue
            values = term.expressions
            if not values or not all(isinstance(v, exp.Literal) and v.is_string for v in values):
                continue
            months = [_MONTH.fullmatch(v.this) for v in values]
            if not all(months) or sorted(int(m[1]) for m in months) != list(range(binding["start"],binding["end"]+1)):
                continue
            width = binding["format"].count("M")
            suffix = "月" if binding["format"].endswith("月") else ""
            for val, month in zip(values, months):
                rendered = str(int(month[1])).zfill(width) + suffix
                if val.this != rendered:
                    val.replace(exp.Literal.string(rendered))
                    changed += 1
    return (tree.sql(dialect="duckdb", comments=False), changed) if changed else (sql, 0)
