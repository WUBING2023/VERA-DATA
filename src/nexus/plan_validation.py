"""Bind typed governance plans against frozen schemas and independently check supported projections."""

from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
import re

import duckdb
from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError
from sqlglot.lineage import lineage
from sqlglot.optimizer.qualify import qualify

from .autonomy_planning import declared_targets, document, recognized_kind
from .autonomy_transform import compile_mapping
from .key_preparation import pair_steps
from .optimization_definitions import plan_nodes
from .relationships import field_pairs
from .autonomy_relationship import relation_key
from .sources import record_value, typed
from .store import digest


MAX_ROWS = 2_000
SQL_TYPES = {"text": "VARCHAR", "integer": "BIGINT", "number": "DOUBLE", "boolean": "BOOLEAN"}
WHITESPACE = "".join(chr(code) for code in range(0x3100) if chr(code).isspace())
ROW_REF = "_nexus_source_row"
LEFT_REF, RIGHT_REF = "_nexus_left", "_nexus_right"
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z", re.ASCII)


@dataclass(frozen=True)
class ShadowEdge:
    key: str
    link: object
    predicate: exp.Expression
    cardinality: str


@dataclass(frozen=True)
class Projection:
    sources: tuple[str, ...]
    outputs: tuple[str, ...]
    primary: str
    query: exp.Select
    schema: dict
    bindings: tuple
    targets: tuple
    links: tuple
    aliases: dict[str, str]
    edges: tuple[ShadowEdge, ...]


def problem(kind, node, code, **details):
    return {"kind": kind, "node": node, "code": code, **details}


def reference_nodes(plan):
    positions = Counter()
    for kind, _, item, refs, _ in plan_nodes(plan):
        section = {"mapping": "mappings", "relationship": "associations", "quality": "quality"}[kind]
        node = f"{section}[{positions[section]}]"
        positions[section] += 1
        if kind == "relationship" and not item.use_for_delivery:
            continue
        yield node, refs


def bind(query, schema):
    # Parse only the SQL emitted by our own typed AST builders.
    parsed = parse_one(query.sql(dialect="duckdb"), read="duckdb")
    return qualify(parsed, dialect="duckdb", schema=schema)


def check_columns(session, nodes, restricted):
    by_source = defaultdict(lambda: defaultdict(list))
    issues, qualified = [], 0
    for node, refs in nodes:
        for source, fields in refs.items():
            for field in dict.fromkeys(fields):
                if (source, field) in restricted:
                    issues.append(problem("physical", node, "restricted_dependency"))
                else:
                    by_source[source][field].append(node)
    for source, refs in sorted(by_source.items()):
        if source not in session.snapshots:
            issues.extend(problem("physical", node, "unknown_source", source=source)
                          for node in sorted({node for names in refs.values() for node in names}))
            continue
        schema = {name: SQL_TYPES[field.type] for name, field in session.snapshots[source].fields.items()
                  if (source, name) not in restricted}
        query = exp.select(*(exp.column(name, "src", quoted=True) for name in refs)).from_("src")
        unknown = refs.keys() - schema.keys()
        try:
            bind(query, {"src": schema})
            qualified += 1
        except SqlglotError:
            if not unknown:
                issues.append(problem("structure", "plan", "column_binding_failed", source=source))
        for field in sorted(unknown):
            issues.extend(problem("physical", node, "unknown_column", source=source, field=field) for node in refs[field])
    return issues, qualified


def primary_mapping_candidate(session, plan, targets, root):
    key = tuple(session.schemas.get(root, {}).get("primary_key", ()))
    if len(key) != 1 or plan.primary_key != key[0]:
        return None
    outputs = {target.name for target in targets}
    declared = session.request.primary_key or (targets[0].name if session.request.targets else None)
    if session.request.standard_ref:
        declared = session.standards[session.request.standard_ref].primary_key
    copies = [item for item in plan.mappings if item.target in outputs and (declared is None or item.target == declared)
              and item.op == "copy" and not item.params and len(item.inputs) == 1 and item.inputs[0].source == root]
    return (copies[0], key[0]) if len(copies) == 1 else None


def normalized_text(column):
    trimmed = exp.Anonymous(this="trim", expressions=[column, exp.Literal.string(WHITESPACE)])
    return exp.Nullif(this=trimmed, expression=exp.Literal.string(""))


def key_expression(column, operation):
    if operation is None:
        return column
    if operation.op == "trim":
        return normalized_text(column)
    values = exp.Anonymous(this="string_split", expressions=[normalized_text(column), exp.Literal.string(operation.separator)])
    count = exp.Anonymous(this="array_length", expressions=[values.copy()])
    parts = [normalized_text(exp.Anonymous(this="list_extract", expressions=[values.copy(), exp.Literal.number(i + 1)]))
             for i in range(operation.parts)]
    valid = exp.and_(exp.EQ(this=count, expression=exp.Literal.number(operation.parts)),
                     *(exp.Not(this=exp.Is(this=item.copy(), expression=exp.Null())) for item in parts))
    return exp.Case(ifs=[exp.If(this=valid, true=parts[operation.index])])


def projection_expression(item, target, columns, types):
    if target.enum and {type(value) for value in target.enum} != {str}:
        return None
    if item.op in {"copy", "cast"} and not item.params and types == [recognized_kind(target.kind)]:
        column, = columns
        if types == ["text"] and target.kind in {"text", "string", "enum"}:
            blank = exp.Is(this=normalized_text(column.copy()), expression=exp.Null())
            return exp.Case(ifs=[exp.If(this=blank, true=exp.Null())], default=column)
        if target.kind in SQL_TYPES:
            return column
    if item.op == "scaled_product" and target.kind == "integer" and types == ["integer", "integer"]:
        try:
            compile_mapping(document(item), document(target))
        except ValueError:
            return None
        power = item.params["scale_power"]
        if not -9 <= power <= 0:
            return None
        left, right = (exp.Cast(this=column, to=exp.DataType.build("HUGEINT", dialect="duckdb")) for column in columns)
        product = exp.Mul(this=left, expression=right)
        divisor = exp.Literal.number(10 ** -power)
        # Integer division would silently truncate a non-integral amount. Compare exact products first.
        whole = exp.EQ(this=exp.Mod(this=product.copy(), expression=divisor.copy()), expression=exp.Literal.number(0))
        return exp.Case(ifs=[exp.If(this=whole, true=exp.IntDiv(this=product, expression=divisor))])
    return None


def interval_conditions(session, link, schema, aliases):
    if not link.valid_to:
        return None
    refs = ((link.left.source, link.left.field), (link.right.source, link.right.field), (link.right.source, link.valid_to))
    terms = []
    for source, name in refs:
        snapshot = session.snapshots[source]
        field = snapshot.fields[name]
        if field.type != "text" or any(
                value is not None and (not isinstance(value, str) or not ISO_DATE.fullmatch(value) or value.startswith("0000"))
                for row in snapshot.records for value in (record_value(row, field),)):
            return None
        alias = aliases[source]
        schema[alias][name] = "VARCHAR"
        terms.append(exp.column(name, alias, quoted=True))
    event, start, until = (exp.TryCast(this=column.copy(), to=exp.DataType.build("DATE")) for column in terms)
    return [exp.GTE(this=event.copy(), expression=start),
            exp.or_(exp.Is(this=terms[-1], expression=exp.Null()), exp.LT(this=event, expression=until))]


def edge_predicate(session, link, schema, aliases):
    if link.method not in {"exact", "effective"} or link.supplement:
        return None, "unsupported_shadow_relationship"
    sources = link.left.source, link.right.source
    predicates = []
    if link.method == "effective":
        interval = interval_conditions(session, link, schema, aliases)
        if interval is None:
            return None, "effective_shadow_requires_iso_dates_and_an_end_column"
        predicates.extend(interval)
    steps = (pair_steps(link)[int(link.method == "effective"):] if getattr(link, "key_preparation", ()) else
             [(left, right, None, None) for left, right in field_pairs(link)])
    for left, right, left_op, right_op in steps:
        fields = left, right
        kinds = [session.snapshots[source].fields[field].type for source, field in zip(sources, fields, strict=True)]
        operations = left_op, right_op
        if len(set(kinds)) != 1 or any(op and (op.op not in {"trim", "split"} or kind != "text")
                                      for op, kind in zip(operations, kinds, strict=True)):
            return None, "key_types_or_preparation_outside_shadow_subset"
        columns = []
        for table, field, kind, op in zip((aliases[name] for name in sources), fields, kinds, operations, strict=True):
            schema[table][field] = SQL_TYPES[kind]
            columns.append(key_expression(exp.column(field, table, quoted=True), op))
        predicates.append(exp.EQ(this=columns[0], expression=columns[1]))
    return exp.and_(*predicates), None


def build_projection(session, plan, root, primary, targets, links):
    sources = (root, *(link.right.source for _, link in links))
    if sum(len(session.snapshots[name].records) for name in sources) > MAX_ROWS:
        return None, "shadow_row_limit"
    labels = ["events", "registry", *(f"source_{index}" for index in range(2, len(sources)))]
    aliases = dict(zip(sources, labels))
    schema = {alias: {ROW_REF: "VARCHAR"} for alias in aliases.values()}
    row_aliases = [LEFT_REF, RIGHT_REF, *(f"_nexus_path_{index}" for index in range(2, len(sources)))]
    select = [exp.alias_(exp.column(ROW_REF, alias, quoted=True), name, quoted=True)
              for alias, name in zip(aliases.values(), row_aliases)]
    by_output = {item.target: item for item in plan.mappings}
    bindings = tuple(by_output[target.name] for target in targets)
    for item, target in zip(bindings, targets, strict=True):
        columns, types = [], []
        for ref in item.inputs:
            field = session.snapshots[ref.source].fields[ref.field]
            schema[aliases[ref.source]][ref.field] = SQL_TYPES[field.type]
            columns.append(exp.column(ref.field, aliases[ref.source], quoted=True))
            types.append(field.type)
        expression = projection_expression(item, target, columns, types)
        if expression is None:
            return None, f"unsupported_shadow_projection:{item.op}:{target.kind}"
        select.append(exp.alias_(expression, item.target, quoted=True))
    query = exp.select(*select).from_(aliases[root])
    edges = []
    cardinalities = {relation_key(item): item.cardinality for item in plan.associations if item.use_for_delivery}
    for key, link in links:
        predicate, reason = edge_predicate(session, link, schema, aliases)
        if predicate is None:
            return None, reason
        query = query.join(aliases[link.right.source], on=predicate.copy())
        edges.append(ShadowEdge(key, link, predicate, cardinalities[key]))
    if any(len({field.casefold() for field in fields}) != len(fields) for fields in schema.values()):
        return None, "case_colliding_physical_columns"
    bound = bind(query, schema)
    return Projection(sources, tuple(target.name for target in targets), primary, bound, schema, bindings, targets,
                      tuple(links), aliases, tuple(edges)), None


def check_plan(session, plan, protected=()):
    nodes = list(reference_nodes(plan))
    refs = {tuple(item.split(".", 1)) for item in protected}
    problems, qualified = check_columns(session, nodes, refs)
    targets, primary, _, _ = declared_targets(session.request, plan, session.standards)
    names = [item.name for item in targets]
    root = plan.root
    mappings = Counter(item.target for item in plan.mappings)
    primary_output = next((item for item in plan.mappings if item.target == primary), None)
    if root is None and primary_output and len({ref.source for ref in primary_output.inputs}) == 1:
        root = primary_output.inputs[0].source
    if names and (primary not in names or not root):
        problems.append(problem("primary_key", "primary_key", "invalid_output_primary_key", claimed=plan.primary_key))
    candidate = primary_mapping_candidate(session, plan, targets, root)
    if candidate and candidate[0].inputs[0].field != candidate[1]:
        problems.append(problem("primary_key", f"mappings[{plan.mappings.index(candidate[0])}]", "primary_key_projection_conflict",
                                source=root, claimed=candidate[1], projected=candidate[0].inputs[0].field))
    links, reached, graph_errors = session.topology(plan, root)
    for index, item in enumerate(plan.associations):
        if item.use_for_delivery and any(step.pair >= 1 + len(item.pairs) for step in item.key_preparation):
            problems.append(problem("structure", f"associations[{index}].key_preparation", "key_preparation_has_no_pair"))
    problems.extend(problem("structure", item["id"], item["reason"]) for item in graph_errors)
    if len(set(names)) != len(names):
        problems.append(problem("structure", "proposed_targets", "duplicate_output_fields"))
    for name in names:
        if mappings[name] != 1:
            problems.append(problem("structure", "mappings", "expected_one_output_mapping", target=name))
    for index, item in enumerate(plan.mappings):
        if item.target not in names:
            problems.append(problem("structure", f"mappings[{index}]", "mapping_is_not_an_output", target=item.target))
        elif any(ref.source not in reached for ref in item.inputs):
            problems.append(problem("structure", f"mappings[{index}]", "mapping_source_not_reached"))
    if session.request.dataset and not names:
        problems.append(problem("structure", "proposed_targets", "missing_dataset_outputs"))
    report = {"status": "failed" if problems else "passed", "plan_digest": digest(document(plan)), "issues": problems,
              "qualified_sources": qualified, "root": root, "primary_key": primary,
              "primary_key_inputs": [document(ref) for ref in primary_output.inputs] if primary_output else [],
              "relationship_dependencies": {node: fields for node, fields in nodes if node.startswith("associations[")},
              "output_lineage": {item.target: [document(ref) for ref in item.inputs] for item in plan.mappings if item.target in names}}
    if problems or not names:
        return report, None
    try:
        projection, reason = build_projection(session, plan, root, primary, targets, links)
        report["shadow_subset"] = reason or "supported"
        if projection:
            traces = lineage(None, projection.query, projection.schema, dialect="duckdb")
            report["sql_projection_lineage"] = {name: sorted(node.name for node in traces[name].walk()
                                                               if isinstance(node.expression, exp.Table)) for name in names}
    except SqlglotError:
        report["status"] = "failed"
        problems.append(problem("structure", "plan", "projection_binding_failed"))
        return report, None
    return report, projection


def execute_shadow(session, projection, *, include_edges=False):
    snapshots = tuple(session.snapshots[name] for name in projection.sources)
    if sum(len(item.records) for item in snapshots) > MAX_ROWS:
        raise ValueError("shadow_row_limit")
    config = {"enable_external_access": "false", "autoinstall_known_extensions": "false",
              "autoload_known_extensions": "false", "threads": "1", "memory_limit": "256MB"}
    with closing(duckdb.connect(":memory:", config=config)) as connection:
        for (table, columns), snapshot in zip(projection.schema.items(), snapshots, strict=True):
            fields = [name for name in columns if name != ROW_REF]
            definitions = ", ".join(f"{exp.to_identifier(name, quoted=True).sql()} {kind}" for name, kind in columns.items())
            connection.execute(f"CREATE TABLE {table} ({definitions})")
            slots = ", ".join("?" for _ in columns)
            # Always use explicitly typed row values. DuckDB performs the transformations and the join.
            rows = []
            for row in snapshot.records:
                values = [record_value(row, snapshot.fields[field]) for field in fields]
                if any(value is not None and not typed(value, snapshot.fields[field].type) for field, value in zip(fields, values, strict=True)):
                    raise ValueError("shadow_input_type_mismatch")
                rows.append([row["ref"], *values])
            if rows:
                connection.executemany(f"INSERT INTO {table} VALUES ({slots})", rows)
        query = projection.query.limit(len(snapshots[0].records) + 1)
        rows = connection.execute(query.sql(dialect="duckdb")).fetchall()
        pairs = {}
        if include_edges:
            for edge in projection.edges:
                left, right = (projection.aliases[item.source] for item in (edge.link.left, edge.link.right))
                query = (exp.select(exp.column(ROW_REF, left, quoted=True), exp.column(ROW_REF, right, quoted=True))
                         .from_(left).join(right, on=edge.predicate.copy())
                         .limit(len(session.snapshots[edge.link.left.source].records) + 1))
                pairs[edge.key] = connection.execute(query.sql(dialect="duckdb")).fetchall()
        return rows, pairs


def shadow_rows(session, projection):
    return execute_shadow(session, projection)[0]


def compare_shadow(session, projection):
    left = projection.sources[0]
    if sum(len(session.snapshots[source].records) for source in projection.sources) > MAX_ROWS:
        return {"status": "not_run", "reason": "shadow_row_limit"}
    try:
        actual, pairs = execute_shadow(session, projection, include_edges=True)
        converters = [compile_mapping(document(item), document(target)) for item, target in
                      zip(projection.bindings, projection.targets, strict=True)]
        expected = {}
        for positions in session.align(left, projection.links):
            if any(source not in positions for source in projection.sources):
                continue
            refs = tuple(session.snapshots[source].records[positions[source]]["ref"] for source in projection.sources)
            expected[refs] = tuple(convert(list(session.aligned_values(item, positions))) for convert, item in
                                   zip(converters, projection.bindings, strict=True))
    except (duckdb.Error, ValueError) as error:
        return {"status": "failed", "reason": "shadow_projection_error", "error_type": type(error).__name__}
    width = len(projection.sources)
    by_pair = {tuple(row[:width]): row[width:] for row in actual}
    differences = {target: sum(by_pair[pair][index] != expected[pair][index] for pair in by_pair.keys() & expected.keys())
                   for index, target in enumerate(projection.outputs)}
    primary_index = width + projection.outputs.index(projection.primary)
    keys = [row[primary_index] for row in actual]
    unique = None not in keys and len(set(keys)) == len(keys)
    same_pairs = by_pair.keys() == expected.keys() and len(by_pair) == len(actual)
    edges = {}
    for edge in projection.edges:
        link = edge.link
        lhs, rhs = (session.snapshots[item.source] for item in (link.left, link.right))
        wanted = [(lhs.records[index]["ref"], rhs.records[target]["ref"]) for index, target in
                  enumerate(session.relationships.outcome(link).targets) if target is not None]
        observed = pairs[edge.key]
        cardinality = len({a for a, _ in observed}) == len(observed)
        if edge.cardinality == "one_to_one":
            cardinality = cardinality and len({b for _, b in observed}) == len(observed)
        edges[edge.key] = {"source": link.left.source, "lookup": link.right.source, "pairs": len(observed),
                           "declared_cardinality": edge.cardinality, "cardinality_matches": cardinality,
                           "same_pairs": sorted(observed) == sorted(wanted), "row_pair_sha256": digest(sorted(observed))}
    passed = (bool(actual) and unique and len(actual) == len(expected) and same_pairs and not any(differences.values())
              and all(edge["same_pairs"] and edge["cardinality_matches"] for edge in edges.values()))
    return {"status": "matched" if passed else "mismatch", "shadow_rows": len(actual), "native_rows": len(expected),
            "root_rows": len(session.snapshots[left].records), "primary_key_unique": unique, "association_pairs_match": same_pairs,
            "missing_pairs": len(expected.keys() - by_pair.keys()), "extra_pairs": len(by_pair.keys() - expected.keys()),
            "output_fields": list(projection.outputs), "different_cells_by_field": differences, "edges": edges,
            "projection_sha256": digest(sorted(digest(list(row)) for row in actual))}
