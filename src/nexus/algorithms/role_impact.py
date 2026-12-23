"""How observable is a reversal of two roles in an approved relation?

Input is an already scoped joint frequency table. This code never opens a
source, certifies the roles, changes a plan or grants delivery permission.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from numbers import Integral
from typing import TypeAlias

Label: TypeAlias = str | int
Pairs: TypeAlias = Mapping[tuple[Label, Label], int]


@dataclass(frozen=True)
class RoleImpact:
    """Integer numerators. Divide each by n for fractions in [0,1]."""

    n: int
    rows_changed: int
    joint_mass: int
    marginal_mass: int

    def __post_init__(self):
        if any(isinstance(v, bool) or not isinstance(v, Integral)
               for v in (self.n, self.rows_changed, self.joint_mass, self.marginal_mass)):
            raise ValueError("Role-reversal counts must be integers")
        if not (self.n > 0 and 0 <= self.marginal_mass <= self.joint_mass <= self.rows_changed <= self.n):
            raise ValueError("Inconsistent role-reversal counts")

    def fractions(self) -> tuple[float, float, float]:
        return self.rows_changed/self.n, self.joint_mass/self.n, self.marginal_mass/self.n


def _label(v):
    if isinstance(v, bool) or not isinstance(v, (str, Integral)):
        raise ValueError("Role labels must be strings or integers. Map missing values explicitly.")
    return v if isinstance(v, str) else int(v)


def measure_role_swap(counts: Pairs, *, groups: Mapping[Label, Label] | None = None) -> RoleImpact:
    """Compare (left,right) to (right,left) at three observation levels.

    If supplied, groups must be a total mapping over the observed labels, used
    on both sides. No underflow for unsigned integer counts. Unknown labels
    fail closed. Return only counts, never source values. A low impact (even
    zero) does not identify the correct role. Complexity O(non-empty cells).
    """
    matrix = Counter()
    for pair, num in counts.items():
        if not isinstance(pair, tuple) or len(pair) != 2:
            raise ValueError("Expected a pair of labels")
        if not isinstance(num, Integral) or isinstance(num, bool) or num < 0:
            raise ValueError("Counts must be non-negative integers")
        left, right = map(_label, pair)
        if not num:
            continue
        if groups is not None:
            if left not in groups or right not in groups:
                raise ValueError("Unmapped role label. Preserve or resolve every input group.")
            left, right = _label(groups[left]), _label(groups[right])
        matrix[left, right] += int(num)
    if not matrix:
        raise ValueError("At least one observed pair is required")
    balance = Counter()
    changed = joint = 0
    for (left, right), n in matrix.items():
        if left != right:
            changed += n
            joint += max(n - matrix[right, left], 0)
            balance[left] += n
            balance[right] -= n
    return RoleImpact(sum(matrix.values()), changed, joint, sum(v for v in balance.values() if v > 0))


@dataclass(frozen=True)
class ContextImpact:
    """Pooled vs context-preserving discrepancy, on the very same records."""

    pooled: RoleImpact
    conditioned: RoleImpact
    contexts: int

    def __post_init__(self):
        a, b = self.pooled, self.conditioned
        if (type(self.contexts) is not int or not 1 <= self.contexts <= a.n
                or (a.n, a.rows_changed) != (b.n, b.rows_changed)
                or a.joint_mass > b.joint_mass or a.marginal_mass > b.marginal_mass):
            raise ValueError("Incompatible role and context counts")


def compare_role_contexts(counts: Mapping[tuple[tuple[Label, ...], Label, Label], int]) -> ContextImpact:
    """Compare an ordered pair globally and jointly with a fixed context.

    Inputs are counts indexed by ((context1, ...), left, right). Never average
    context rates: sum integer numerators and retain the original denominator.
    Only counts leave the function. Context selection must be independent of
    the hypothesis, fixed on the record and authorized for this computation.
    """
    grouped = {}
    pooled = Counter()
    width = None
    for key, n in counts.items():
        if (not isinstance(key, tuple) or len(key) != 3 or not isinstance(key[0], tuple)
                or not key[0] or (width is not None and len(key[0]) != width)):
            raise ValueError("Expected contexts of equal positive width and two role labels.")
        if not isinstance(n, Integral) or isinstance(n, bool) or n < 0:
            raise ValueError("Counts must be non-negative integers")
        width = len(key[0])
        context = tuple(map(_label, key[0]))
        pair = _label(key[1]), _label(key[2])
        if n:
            if context not in grouped:
                grouped[context] = Counter()
            grouped[context][pair] += int(n)
            pooled[pair] += int(n)
    overall = measure_role_swap(pooled)
    size = changed = joint = marginal = 0
    for part in grouped.values():
        result = measure_role_swap(part)
        size += result.n
        changed += result.rows_changed
        joint += result.joint_mass
        marginal += result.marginal_mass
    return ContextImpact(overall, RoleImpact(size, changed, joint, marginal), len(grouped))
