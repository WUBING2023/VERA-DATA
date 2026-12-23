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
