"""A small, deterministic answer-set representation; no literal or identity features.
The caller must keep observed rows private, local and transient.
"""

from __future__ import annotations
from collections import Counter, defaultdict
import math
import re
import numpy as np


def key(rows):
    if not rows or len(rows) > 10 or not rows[0] or len(rows[0]) > 22:
        return None
    if any(len(z) != len(rows[0]) for z in rows):
        return None
    cells = [v for row in rows for v in row]
    if not any(v is not None for v in cells):
        return None
    if any(
        type(v) not in (str, float, int, type(None))
        or isinstance(v, float)
        and not math.isfinite(v)
        or isinstance(v, str)
        and len(v) > 65536
        for v in cells
    ):
        return None
    return frozenset(tuple(row) for row in rows)


def pct(n, d):
    return n / max(1, d)


def semantics(answer, q, cues):
    rows = list(answer)
    w, n = len(rows[0]), len(rows)
    cells = [v for x in rows for v in x]
    caption = q.casefold()
    numbers = [v for v in cells if type(v) in (int, float)]
    words = [v.strip().casefold() for v in cells if isinstance(v, str)]
    dt = (
        r"^(?:\d{4}[-/]\d\d?[-/]\d\d?|\d{1,2}[-/]\d\d?[-/]\d{2,4}|\d{1,2}:\d\d)(?:\b|t)"
    )
    cols = list(zip(*rows))
    k = len(cells)
    facts = dict(
        multiple=n > 1,
        screened=n >= 10,
        width=w,
        singleton=n == w == 1,
        n=n,
        null=pct(cells.count(None), k),
        anynull=None in cells,
        has_empty=any(v == "" for v in words),
        unique=pct(len(set(cells)), k),
        no_unique_col=all(len(set(c)) < n for c in cols),
        first_unique=len(set(cols[0])) == n,
        first_null=None in cols[0],
        null_col=any(all(v is None for v in c) for c in cols),
        repeats=any(len(set(c)) == 1 for c in cols) and n > 1,
        unique_columns=pct(sum(len(set(c)) == n for c in cols), w),
        same_cols=pct(w - len(set(cols)), w),
        word=pct(len(words), k),
        num=pct(len(numbers), k),
        string_num=pct(
            sum(bool(re.fullmatch(r"[+\-]?\d+(?:\.\d+)?", t)) for t in words), k
        ),
        date=pct(sum(bool(re.match(dt, t)) for t in words), k),
        multi_character=pct(sum(len(t) > 1 for t in words), k),
        phrase=pct(sum(" " in t for t in words), k),
        wide=pct(sum(len(t) > 40 for t in words), k),
        echo_word=pct(sum(len(t) >= 3 and t in caption for t in words), k),
        echo_number=pct(sum(str(i) in caption for i in numbers if i >= 10), k),
        decimal=pct(sum(type(v) is float for v in numbers), k),
        fragment=pct(sum(v != int(v) for v in numbers), k),
        unit=pct(sum(0 < abs(v) < 1 for v in numbers), k),
        negative=pct(sum(v < 0 for v in numbers), k),
        zero=pct(sum(v == 0 for v in numbers), k),
        one=pct(sum(v == 1 for v in numbers), k),
        binary=pct(
            sum(v in (1, 0) for v in numbers)
            + sum(v in {"yes", "no", "true", "false", "y", "n"} for v in words),
            k,
        ),
        temporal=pct(sum(1700 <= v <= 2100 and v == int(v) for v in numbers), k),
        over=pct(sum(abs(v) > 100 for v in numbers), k),
        large=pct(sum(abs(v) > 10000 for v in numbers), k),
        ascending_possible=any(
            len(set(c)) > 1 and all(isinstance(v, (float, int)) for v in c)
            for c in cols
        ),
    )
    flags = dict(
        expects_one=not any(
            cues[x] for x in ("list", "multi", "multiplicity", "order")
        ),
        measure=any(
            cues[x]
            for x in ("count", "avg", "sum", "ratio", "difference", "ask_amount")
        ),
        event=any(cues[x] for x in ("ask_time", "when")),
        character=any(cues[x] for x in ("name", "ask_name", "who", "ask_person")),
        identifier=any(cues[x] for x in ("colid", "ask_ref")),
        distribution=any(cues[x] for x in ("ratio", "hint_divide", "hint_percent")),
        binary=cues["yesno"],
        count=cues["count"],
        many=cues["list"],
    )
    for f, targets in dict(
        expects_one=["multiple", "width"],
        measure=["num", "fragment", "zero", "null", "negative", "multiple"],
        character=["word", "phrase", "echo_word", "num"],
        identifier=["word", "phrase", "num", "fragment"],
        distribution=["unit", "zero", "fragment", "one", "over"],
        binary=["binary", "singleton"],
        count=["num", "zero", "fragment", "singleton"],
        event=["temporal", "date", "negative"],
        many=["multiple", "unique_columns"],
    ).items():
        for t in targets:
            facts[f + "." + t] = int(bool(flags[f])) * facts[t]
    return facts


def relation(candidate, peers):
    """Only relative coverage. The actual rows are discarded by the caller."""
    counts = Counter()

    def fields(z):
        return {v for row in z for v in row if v is not None}

    cells = fields(candidate)
    sig = len(next(iter(candidate)))
    total = sum(n for _, n in peers)
    for other, n in peers:
        rest = fields(other)
        width = len(next(iter(other)))
        counts["included"] += n * (candidate < other)
        counts["includes"] += n * (other < candidate)
        counts["equal_width"] += n * (width == sig)
        counts["narrower"] += n * (width > sig)
        counts["wider"] += n * (width < sig)
        counts["fewer"] += n * (len(candidate) < len(other))
        counts["more"] += n * (len(candidate) > len(other))
        counts["count_match"] += n * (len(candidate) == len(other))
        counts["overlap"] += n * pct(len(cells & rest), len(cells))
        counts["within_cells"] += n * (cells < rest)
        counts["includes_cells"] += n * (rest < cells)
        counts["different"] += n * (cells.isdisjoint(rest))
        counts["row_coverage"] += n * pct(len(candidate & other), len(candidate))
        counts["prefix"] += n * (width > sig and candidate == {r[:sig] for r in other})
        counts["includes_prefix"] += n * (
            width < sig and other == {r[:width] for r in candidate}
        )
        if len(candidate) == len(other) == width == sig == 1:
            a = next(iter(candidate))[0]
            b = next(iter(other))[0]
            if isinstance(a, (float, int)) and isinstance(b, (float, int)):
                counts["greater"] += n * (a > b)
                counts["nonzero"] += n * (a != 0 and b == 0)
                counts["close"] += n * math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-8)
                counts["integer"] += n * (int(a) == a and b != int(b))
    return {
        s: pct(counts[s], total)
        for s in (
            "included",
            "includes",
            "equal_width",
            "narrower",
            "wider",
            "fewer",
            "more",
            "count_match",
            "overlap",
            "within_cells",
            "includes_cells",
            "different",
            "row_coverage",
            "prefix",
            "includes_prefix",
            "greater",
            "nonzero",
            "close",
            "integer",
        )
    }


def panels(entries, question, cues, mode):
    """One feature row per observed answer. No grades in entries, no winner order as a feature."""
    if mode not in ("raw", "unique"):
        raise ValueError("Unknown sample weighting")
    groups = defaultdict(list)
    for idx, (g, v, n, sample) in enumerate(entries):
        groups[g].append((idx, v, n if mode == "raw" else 1, sample))
    if len(groups) < 2:
        return None
    answers = list(groups)
    # Keep first among maximal previews within a full-result group.
    # Slot ordering is part of the caller's manifest.
    samples = [
        max((w[3] for w in options), key=lambda a: len(a))
        for options in groups.values()
    ]
    features = []
    sizes = []
    counts = []
    a = []
    for g, items in groups.items():
        weights = np.array([x[2] for x in items], np.float64)
        A = np.array([x[1] for x in items], np.float64)
        shape = np.average(A, axis=0, weights=weights)
        features.append(shape)
        sizes.append(len(items))
        counts.append(int(weights.sum()))
        a.append(
            dict(
                mean_votes=weights.mean(),
                max_votes=max(weights),
                max_fraction=max(weights) / sum(weights),
                spread=float(np.mean(A.max(0) != A.min(0))),
            )
        )
    total = sum(counts)
    n = sum(sizes)
    M = np.asarray(features)
    m = (M * (np.asarray(counts) / total)[:, None]).sum(0)
    blocks = []
    responses = []
    freq = []
    for j, g in enumerate(answers):
        variants = counts[:j] + counts[j + 1 :]
        other = [(t, v) for idx, (t, v) in enumerate(zip(samples, counts)) if idx != j]
        f = counts[j]
        a[j].update(
            depth=total,
            diversity=len(groups),
            fraction=f / total,
            lead=(f - max(variants)) / total,
            weighted=f,
            structures=sizes[j],
            shape_support=sizes[j] / n,
            all_structures=n,
            within=f / n,
            winner=f > max(variants),
            tied=f == max(variants),
        )
        values = semantics(samples[j], question, cues)
        values.update({"vs." + k: v for k, v in relation(samples[j], other).items()})
        freq.append([a[j][k] for k in sorted(a[j])])
        blocks.append([cues[k] for k in sorted(cues)])
        responses.append([values[k] for k in sorted(values)])
    f = np.array(freq, dtype=np.float32)
    z = np.array(responses, dtype=np.float32)
    base = np.column_stack((f, M, M - m, blocks)).astype(np.float32)
    feat = np.column_stack((base, z, z - z.mean(axis=0))).astype(np.float32)
    if not np.isfinite(feat).all():
        raise ValueError("Non-finite feature")
    return answers, np.array(counts), base, feat
