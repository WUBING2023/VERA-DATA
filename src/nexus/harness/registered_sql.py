"""Small expression families for a fully projected, registered connector.

The caller applies the same closed-world table and function checks to all
children. These permissions do not apply to an ordinary file workspace.
"""
from sqlglot import exp


def _literal_tuple(values):
    return (1 <= len(values) <= 32 and
            all(isinstance(v, exp.Literal) and v.is_string and len(v.this) <= 128 for v in values))


def _binary_stat(fn):
    """Two ordered sufficient-statistic arrays, aligned by the same key."""
    if not isinstance(fn, exp.Anonymous) or fn.name.lower() != "nx_pearson_binary":
        return False
    args = fn.expressions
    if len(args) != 2:
        return False
    for arg in args:
        if not (isinstance(arg, exp.ArrayAgg) and isinstance(arg.this, exp.Order)
                and isinstance(arg.this.this, exp.Column) and len(arg.this.expressions) == 1
                and isinstance(arg.this.expressions[0].this, exp.Column)):
            return False
    return args[0].this.expressions == args[1].this.expressions


def allowed(fn):
    if isinstance(fn, exp.Exists):
        return isinstance(fn.this, exp.Select)
    if isinstance(fn, exp.Anonymous) and fn.name.lower() == "link_key":
        return len(fn.expressions) == 1 and isinstance(fn.expressions[0], exp.Column)
    if isinstance(fn, exp.ArrayAgg):
        return _binary_stat(fn.parent)
    if isinstance(fn, exp.Anonymous):
        return _binary_stat(fn)
    # A short, fixed list of constants. No expansion of columns, nested
    # arrays, ranges, parameters or a runtime expression.
    if isinstance(fn, exp.Array):
        return isinstance(fn.parent, exp.Explode) and _literal_tuple(fn.expressions)
    if isinstance(fn, exp.Explode):
        return (isinstance(fn.this, exp.Array) and _literal_tuple(fn.this.expressions)
                and not fn.expressions and isinstance(fn.parent, (exp.Select, exp.Alias)))
    return False


def internal_projection(star, catalog):
    """Only an internal CTE projecting one already approved flat input.

    A final wildcard, external tables, dynamic columns, multi-input stars
    and arbitrary subqueries remain forbidden. Only the registered host
    has verified the exact columns of each relation before calling here.
    """
    node = star.parent
    if not (isinstance(node, exp.Select) and isinstance(node.parent, exp.CTE)
            and not any(star.args.values()) and len(node.selects) == 1
            and not node.args.get("joins") and node.args.get("from_")):
        return False
    source = node.args["from_"].this
    if isinstance(source, exp.Table):
        if source.name.casefold() not in {k.casefold() for k in catalog}:
            return False
        # Reject shadowed names, so the manifest refers to an actual input.
        return not any(c.alias.casefold() == source.name.casefold()
                       for c in node.root().find_all(exp.CTE))
    if isinstance(source, exp.Values):
        return (1 <= len(source.expressions) <= 32 and
                all(isinstance(row, exp.Tuple) and len(row.expressions) == 1
                    and _literal_tuple(row.expressions) for row in source.expressions))
    return False
