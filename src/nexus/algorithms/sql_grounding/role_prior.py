"""Optional SQL shape conventions fitted exclusively on a pinned, separate public Train release.
The public Dev competition replay is never fed labels. This is not the fresh API entry point.
"""

from collections import Counter, defaultdict
from dataclasses import replace
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import re

from sqlglot import parse_one, exp
from sqlglot.errors import SqlglotError

from .shape_index import pattern

TRAIN_SHA = "2ee64aa593e1adc59be7d5b9ce2395372a8ee27fdd94a3fb4d2fe09f3cd34bc8"


@lru_cache(maxsize=12000)
def structure(s):
    a = parse_one(s, read="sqlite")
    if not isinstance(a, exp.Select):
        return {}
    if not a.expressions:
        return {}
    names = [e.unalias() for e in a.expressions]
    outcols = [q for q in names if isinstance(q, exp.Column)]

    def has(*fields):
        return bool(a.find(*fields))

    def out(*fields):
        return any(x.find(*fields) for x in names)

    width = len(names)

    def stem(x):
        return set(
            re.findall(r"[a-z]+", re.sub("([a-z])([A-Z])", r"\1 \2", x).casefold())
        )

    letter = set().union(*(stem(v.name) for v in outcols))
    return dict(
        one=width == 1,
        two=width == 2,
        three=width == 3,
        wide=width > 3,
        key=bool(letter & {"code", "id", "identifier", "ref", "key"}),
        label=bool(
            letter & {"name", "title", "surname", "forename", "firstname", "lastname"}
        ),
        textual=out(exp.DPipe, exp.Concat),
        time=bool(letter & {"date", "day", "month", "time", "year"}),
        calculated=any(not isinstance(e, exp.Column) for e in names),
        distinct=has(exp.Distinct),
        ucount=any(isinstance(e.this, exp.Distinct) for e in a.find_all(exp.Count)),
        count=out(exp.Count),
        grouped=bool(a.args.get("group")),
        limited=bool(a.args.get("limit")),
        ranked=bool(a.args.get("order")),
        sum=out(exp.Sum),
        average=out(exp.Avg),
        maxmin=out(exp.Min, exp.Max),
        rounded=out(exp.Round),
        ratio=out(exp.Div),
        difference=out(exp.Sub),
        left=any(v.side == "LEFT" for v in a.find_all(exp.Join)),
        conditional=has(exp.Case),
        select_again=len(list(a.find_all(exp.Select))) > 1,
        like=has(exp.Like),
        null=has(exp.Null),
        union=has(exp.Union),
    )


def texts(r):
    def mask(s):
        # SQL shape tokens and English, never full quoted values or long IDs.
        return re.sub(
            r"""('[^']*'|"[^"]*"|\d+(\.\d+)?\b)""", " entity ", s or ""
        ).lower()

    return (pattern(r["question"]), mask(r["question"]), mask(r.get("evidence")))


def signals(sql, priors):
    shape = structure(sql)
    if not shape:
        return dict()
    groups = {
        "width": "one two three wide",
        "roles": "key label time textual calculated",
        "metrics": "count sum average maxmin rounded ratio difference",
        "risk": "like null left distinct ucount",
        "control": "grouped limited ranked conditional select_again",
    }

    def agreement(keys):
        return sum(
            math.log(max(0.04, min(0.96, priors[k] if shape[k] else 1 - priors[k])))
            for k in keys
        )

    return {name: agreement(bits.split()) for name, bits in groups.items()}


def fit_roles(path, roster):
    """Use a fixed training source, no fitted object supplied by the caller."""
    p = Path(path)
    if p.is_symlink() or not p.is_file() or p.stat().st_size > 64 * 1024**2:
        raise ValueError("Missing public BIRD filtered Train JSONL")
    content = p.read_bytes()
    if hashlib.sha256(content).hexdigest() != TRAIN_SHA:
        raise ValueError("Unknown training source")
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from scipy.sparse import hstack
    import sklearn

    u = {r["qid"]: r for r in roster}
    questions = {r["question"].strip().casefold() for r in roster}
    names = {r["db"] for r in roster}
    d = []
    used = set()
    for line in content.splitlines():
        record = json.loads(line)
        if (
            record["db_id"] in names
            or record["question"].strip().casefold() in questions
        ):
            raise ValueError("Question or database overlap")
        used.add(record["db_id"])
        try:
            spec = structure(record["SQL"])
        except (SqlglotError, RecursionError, AttributeError, ValueError, TypeError):
            continue
        if spec:
            d.append((texts(record), spec))
    if len(d) != 6591 or len(used) != 69:
        raise ValueError("Unexpected training shape inventory")

    ids = sorted(u)
    X = [x[0] for x in d]
    Y = [x[1] for x in d]
    columns = list(Y[0])
    V = [texts(u[i]) for i in ids]
    train = []
    test = []
    for j, rng in enumerate(((1, 4), (1, 2), (1, 2))):
        vec = TfidfVectorizer(
            ngram_range=rng,
            min_df=4,
            max_df=0.985,
            sublinear_tf=True,
            token_pattern=r"(?u)\b\w+\b",
        )
        train.append(vec.fit_transform([x[j] for x in X]))
        test.append(vec.transform([x[j] for x in V]))
    A = hstack(train).tocsr()
    B = hstack(test).tocsr()
    # Tiny changes in the order of threaded reductions can perturb a tie-break.
    # Limit only this local training run, restoring the caller's thread pools.
    from threadpoolctl import threadpool_limits

    with threadpool_limits(limits=1):
        out, settings = _estimate(A, B, Y, ids, columns, LogisticRegression)
    return out, dict(
        train=TRAIN_SHA,
        n=len(Y),
        dbs=len(used),
        library=sklearn.__version__,
        config=settings,
        fit_threads=1,
    )


def _estimate(A, B, Y, ids, columns, classifier):
    print("training shape", A.shape, "inference", B.shape, flush=True)
    settings = dict(C=6.0, solver="liblinear", random_state=37, max_iter=250)
    out = {str(i): {} for i in ids}
    for k in columns:
        labels = [int(s[k]) for s in Y]
        assert set(labels) <= {0, 1}
        if len(set(labels)) < 2:
            print("constant", k, labels[0], flush=True)
            for i in ids:
                out[str(i)][k] = 0.5
            continue
        model = classifier(**settings).fit(A, labels)
        preds = model.predict_proba(B)[:, 1]
        for i, p in zip(ids, preds):
            out[str(i)][k] = round(float(p), 6)
    return out, settings


def prefer_role(result, base, candidates, readings, priors):
    """Only break genuine, well-supported conflicts using Train-derived output conventions.

    No reward for repeated direct samples or for treating a draft as a second system.
    A lower support count cannot displace the incumbent through a projection prior.
    """
    home = readings[result.sql].group
    if not home or result.action == "preserve_verified_transform":
        return result
    nested = {c.owner for c in candidates if c.stage != "direct"}
    owners = defaultdict(set)
    views = Counter()
    plans = defaultdict(list)
    for c in candidates:
        key = readings[c.sql].group
        if not key:
            continue
        plans[key].append(c)
        if c.stage == "direct":
            owners[key].add(c.owner)
        else:
            views[key] += 1
    if not set(plans).difference({home}):
        return result
    support = {k: 3 * len(owners[k] - nested) + views[k] for k in set(plans) | {home}}
    reference = [c.sql for c in plans[home]]
    if readings[base].group == home:
        reference.append(base)
    if not reference:
        return result
    try:
        f = signals(min(reference, key=lambda v: (len(v), v)), priors)
    except (SqlglotError, RecursionError, AttributeError, TypeError, ValueError):
        return result
    if not f:
        return result
    qualified = []
    for key, choices in plans.items():
        if key == home or support[key] < max(support[home], 3):
            continue
        pick = min(choices, key=lambda c: (len(c.sql), c.sql, c.slot))
        try:
            updated = signals(pick.sql, priors)
        except (SqlglotError, RecursionError, AttributeError, TypeError, ValueError):
            continue
        if not updated:
            continue
        delta = {k: updated[k] - f[k] for k in f}
        score = 0.7 * (0.7 * delta["width"] + 0.85 * delta["roles"] + delta["risk"])
        if score > 0.6:
            qualified.append(
                (score + max(0, 0.7 * delta["roles"]), support[key], key, pick)
            )
    if not qualified:
        return result
    _, _, key, pick = max(qualified, key=lambda x: x[:3])
    return replace(
        result,
        sql=pick.sql,
        action="shape_and_support",
        source=pick.slot,
        direct_votes=len(owners[key]),
        view_votes=views[key],
    )
