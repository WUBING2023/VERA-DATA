"""Conservative corroboration by independent producers of read-only queries.

A producer with n valid outputs contributes exactly one unit, distributed
across its execution groups. Neither a second spelling of an expression nor
a new draft from that producer can constitute a separate majority.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from fractions import Fraction
from functools import lru_cache
from itertools import chain

from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

from .plans import bindings


@dataclass(frozen=True)
class GenerationViews:
    """One generator, three slots in order. Empty strings mean missing proposals."""

    owner: str
    typed: str
    schema: str
    resolver: str


def _signature(sql, meta):
    """A weak structural descriptor, never an equivalence test or a SQL executor."""
    root = parse_one(sql, read="sqlite")
    if not isinstance(root, exp.Select):
        return None
    connected = bindings(root, meta)

    def fields(nodes):
        return frozenset(
            tuple(q.casefold() for q in connected.get(id(c), ("", c.name)))
            for node in nodes
            for c in node.find_all(exp.Column)
        )

    def operators(node):
        types = (
            exp.Cast,
            exp.AggFunc,
            exp.Distinct,
            exp.DPipe,
            exp.Case,
            exp.Div,
            exp.Mul,
            exp.Add,
            exp.Sub,
            exp.Round,
        )
        return frozenset(t.key for t in node.walk() if isinstance(t, types))

    answers = [c.unalias() for c in root.expressions]
    filters = list(
        chain(
            root.find_all(exp.Where), root.find_all(exp.Having), root.find_all(exp.If)
        )
    )
    limit = root.args.get("limit")
    return (
        tuple(fields([v]) for v in answers),
        tuple(operators(v) for v in answers),
        frozenset(t.name.casefold() for t in root.find_all(exp.Table)),
        fields(filters),
        fields(root.find_all(exp.Join)),
        frozenset(
            c.key
            for a in filters
            for c in a.walk()
            if isinstance(c, (exp.Predicate, exp.Or, exp.Not))
        ),
        frozenset(
            str(c.this).casefold().strip("%")
            for a in filters
            for c in a.find_all(exp.Literal)
        ),
        fields(root.find_all(exp.Group)),
        fields(root.find_all(exp.Order)),
        str(limit.expression) if limit else None,
    )


def corroborate(proposal, original, candidates, readings, meta):
    """Break a disputed original decision. Keep all prior repairs and unresolved ties."""
    home = readings[original].group
    if (
        not home
        or proposal.sql != original
        or proposal.action == "preserve_verified_transform"
        or not any(c.sql == original for c in candidates)
        or not any(
            readings[c.sql].group and readings[c.sql].group != home for c in candidates
        )
    ):
        return proposal

    @lru_cache(None)
    def signature(sql):
        try:
            return _signature(sql, meta)
        except (
            TypeError,
            AttributeError,
            SqlglotError,
            KeyError,
            IndexError,
            RecursionError,
            ValueError,
            OverflowError,
        ):
            return None

    per_owner = defaultdict(Counter)
    forms = defaultdict(set)
    plans = defaultdict(list)
    for c in candidates:
        group = readings[c.sql].group
        if not group:
            continue
        structure = signature(c.sql)
        if not structure:
            continue
        forms[group].add(structure)
        plans[group].append(c)
        per_owner[c.owner][group] += 1
    if home not in plans or len(plans) < 2:
        return proposal

    mass, majority, support = Counter(), Counter(), Counter()
    for votes in per_owner.values():
        total = sum(votes.values())
        for group, frequency in votes.items():
            mass[group] += Fraction(frequency, total)
            support[group] += 1
            if frequency * 2 > total:
                majority[group] += 1

    winners = [
        group
        for group in plans
        if len(forms[group]) >= len(forms[home])
        and mass[group] - mass[home] >= Fraction(1, 2)
        and support[group] > support[home]
        and majority[group] > majority[home]
        and support[group] >= 2
    ]
    # More than one contradictory leader is insufficient for an override.
    if len(winners) != 1:
        return proposal
    group = winners[0]
    best = min(plans[group], key=lambda c: (len(c.sql), c.sql, c.slot))
    return replace(
        proposal,
        sql=best.sql,
        action="family_corroboration",
        source=best.slot,
        direct_votes=support[group],
        view_votes=sum(c.stage != "direct" for c in plans[group]),
        competing_results=len(plans) - 1,
    )
