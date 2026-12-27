"""Check the effect of a role swap in a local, authorized pair projection."""
from __future__ import annotations

from collections import Counter
import csv
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
import re

MAX_PAIRS = 250_000


def configure(sub):
    p = sub.add_parser("roles", help="Measure role reversals on a local CSV without returning row values.")
    p.add_argument("csv", type=Path, help="UTF-8 CSV. Use a permitted local projection.")
    p.add_argument("--left", required=True, help="First role column")
    p.add_argument("--right", required=True, help="Second role column")
    p.add_argument("--count", help="Optional non-negative frequency column. Default: one observation per row.")
    p.add_argument("--by", action="append", default=[], metavar="FIELD",
                   help="Also retain this authorized context when comparing. Repeat for several columns.")
    p.add_argument("--json", action="store_true")


def audit(path: Path, left: str, right: str, count: str | None = None, *, by=()):
    """Hash exactly the bytes consumed by the parser, retain identifiers as text.

    Bounded by the number of distinct observed (context, pair) cells. Inputs above this
    limit should be scoped or aggregated by the authorized holder first.
    """
    from nexus.algorithms.role_impact import compare_role_contexts, measure_role_swap
    if not path.is_file():
        raise ValueError("Expected a regular CSV file.")
    fields = [left, right] if count is None else [left, right, count]
    if isinstance(by, str):
        raise ValueError("Supply one context column per --by argument.")
    fields.extend(by)
    if not all(isinstance(v, str) and v.strip() for v in fields) or len(set(fields)) != len(fields):
        raise ValueError("Choose different non-empty columns for the roles, frequency and contexts.")
    digest = sha256()
    matrix = Counter()

    def lines(stream):
        for line_no, raw in enumerate(stream):
            digest.update(raw)
            yield raw.decode("utf-8-sig" if line_no == 0 else "utf-8")

    rows = 0
    with path.open("rb") as stream:
        reader = csv.reader(lines(stream), strict=True)
        header = next(reader, [])
        if not header or len(set(header)) != len(header) or not set(fields) <= set(header):
            raise ValueError("Missing columns or duplicate headers. Check the projection.")
        ix, iy = header.index(left), header.index(right)
        weight = header.index(count) if count is not None else None
        context_indices = [header.index(v) for v in by]
        for rows, row in enumerate(reader, 1):
            if len(row) != len(header):
                raise ValueError(f"Unexpected width at record {rows}.")
            if not row[ix].strip() or not row[iy].strip():
                raise ValueError(f"Missing role at record {rows}. Assign an explicit category or resolve it.")
            if weight is not None and not re.fullmatch("[0-9]{1,32}", row[weight]):
                raise ValueError(f"Expected a nonnegative integer of up to 32 digits at record {rows}.")
            freq = int(row[weight]) if weight is not None else 1
            context = tuple(row[i] for i in context_indices)
            if any(not key.strip() for key in context):
                raise ValueError(f"Missing context at record {rows}. Supply explicit categories.")
            if freq:
                pair = row[ix], row[iy]
                matrix[(context, *pair) if by else pair] += freq
                if len(matrix) > MAX_PAIRS:
                    raise ValueError("Too many distinct pairs for the local check. Use a coarser approved grouping.")
    conditional = {}
    if by:
        grouped = compare_role_contexts(matrix)
        outcome = grouped.pooled
        pairs = len({(a, b) for _, a, b in matrix})
        conditional["context"] = dict(
            dimensions=len(context_indices), groups=grouped.contexts, nonempty_cells=len(matrix),
            counts=asdict(grouped.conditioned),
            fractions=dict(zip(("row_change", "joint_tv", "marginal_tv"), grouped.conditioned.fractions())))
    else:
        outcome = measure_role_swap(matrix)
        pairs = len(matrix)
    return dict(source_sha256=digest.hexdigest(), records=rows, nonempty_pairs=pairs, **conditional,
                counts=asdict(outcome), fractions=dict(zip(("row_change", "joint_tv", "marginal_tv"),
                                                          outcome.fractions())),
                model_calls=0, published=False, certified=False)


def run(options):
    try:
        return audit(options.csv, options.left, options.right, options.count, by=options.by)
    except (UnicodeError, csv.Error, OSError) as exc:
        raise ValueError("Cannot read this projection as UTF-8 CSV. Check format and read access.") from exc


def show(result):
    c = result["counts"]
    print(f'{c["n"]:,} observations | {c["rows_changed"]:,} would change under reversal')
    r = result["fractions"]
    print(f'Row change {r["row_change"]:.2%} | joint TV {r["joint_tv"]:.2%} | marginal TV {r["marginal_tv"]:.2%}')
    if "context" in result:
        u = result["context"]
        print(f'With {u["groups"]:,} contexts | joint TV {u["fractions"]["joint_tv"]:.2%} | '
              f'marginal TV {u["fractions"]["marginal_tv"]:.2%}')
    print("Descriptive check only. No role certified, no data published.")
    print("Source SHA-256:", result["source_sha256"])
