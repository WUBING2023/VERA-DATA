"""LakeBench OpenData Join two-stage retrieval over a projected catalogue.

The numerical classifiers, candidate collapse and top-20 fusion are shared.
For live columns no pre-computed OpenData MPNet vectors exist. Substitute a
local name/value similarity feature; the score is an ordering, not an ACL,
join certification or calibrated probability.
"""
from collections import Counter
from functools import lru_cache
from hashlib import blake2b, sha256
from heapq import nsmallest
from importlib.resources import files
import json
import math
from struct import pack, unpack
from unicodedata import normalize

from rapidfuzz.fuzz import ratio


@lru_cache(maxsize=1)
def trees():
    data = files(__package__).joinpath("discovery_trees.json").read_bytes()
    if sha256(data).hexdigest() != "c39ef9f32f8729bc8c4cabf1e0a140fde31d032364bc72eace9694e1982d68ed":
        raise ValueError("Unexpected discovery ranker.")
    return json.loads(data)


def predict(name, values):
    """Only data, no pickle or user-provided code execution at deployment."""
    spec = trees()[name]
    if len(values) != spec["size"] or not all(map(math.isfinite, values)):
        raise ValueError("Invalid discovery feature row.")
    row = unpack(f"{len(values)}f", pack(f"{len(values)}f", *values))
    logit = spec["bias"]
    for tree in spec["trees"]:
        node = tree[0]
        while isinstance(node, list):
            key, cut, left, right = node
            node = tree[left if row[key] <= cut else right]
        logit += node
    return 1. / (1. + math.exp(-logit))


def reweight(first, second, amount):
    alt = {key: j for j, key in enumerate(second)}
    if not 0 <= amount <= 1 or len(alt) != len(first) or set(first) != alt.keys():
        raise ValueError("Candidate lists differ.")
    score = {k: (1 - amount) / (8 + j) + amount / (8 + alt[k]) for j, k in enumerate(first)}
    return sorted(first, key=lambda k: -score[k])


def cascade(ranking, table_of, anchors, refine, amount=1.):
    best = {}
    for key in ranking:
        best.setdefault(table_of(key), key)
    prefix = list(dict.fromkeys([*best, *anchors]))[:50]
    head = [best[t] for t in prefix[:20] if t in best]
    adjusted = reweight(head, refine(head), amount)
    order = [table_of(q) for q in adjusted]
    return order + [t for t in prefix[:20] if t not in order] + prefix[20:], best


def retriever(index, query, fast_head):
    """Frozen offline encoder and descriptors; deployed data-only second pass."""
    table, heading, _ = index.meta[query]
    options = sorted((k for k in index.options[heading] if index.meta[k][0] != table),
                     key=lambda k: index.meta[k][0])
    direct = fast_head.old_only(index.ranker, index.baseline, query, options)

    def refine(choices):
        if not choices:
            return []
        if index.ranker.mode != "balanced":
            raise ValueError("This release expects the balanced checkpoint.")
        x = index.ranker.profile.batch([(query, k) for k in choices])
        return [choice for choice, _ in sorted(zip(choices, x), key=lambda p: -predict("balanced", p[1]))]

    ranked, _ = cascade(direct, lambda k: index.meta[k][0], index.anchor[query], refine, index.ratio)
    if table in ranked:
        raise ValueError("Self-match.")
    return ranked


def norm(value):
    return " ".join(normalize("NFKC", str(value)).casefold().split())


def _sig(bag):
    return nsmallest(32, (int.from_bytes(blake2b(x.encode(), digest_size=8,
                                                   person=b"lb-profile-v2").digest(), "little") for x in bag))


def _kmv(a, b):
    bound = min(s[-1] for s in (a, b) if len(s) == 32) if max(len(a), len(b)) >= 32 else 2**64
    left, right = ({x for x in s if x <= bound} for s in (a, b))
    return len(left & right) / max(1, len(left | right)), math.log1p(len(left & right))


def _profile(values):
    seq = ["" if x is None else str(x) for x in values[:1024]]
    head = Counter(filter(None, seq[:255]))
    tail = Counter(filter(None, seq[255:]))
    raw = head + tail
    clean, late, early = [Counter(filter(None, map(norm, s))) for s in (seq, seq[255:], seq[:255])]
    sample = list(clean)[:160]
    n = max(1, len(sample))
    num = sum(t.isdecimal() or (t.count(".") == 1 and t.lstrip("+-").replace(".", "").isdecimal())
              for t in sample)
    identifiers = sum(len(t) <= 42 and t.replace("-", "").replace("_", "").isalnum()
                      and any(c.isdigit() for c in t) for t in sample)
    ln = math.log1p
    summary = [ln(len(seq)), ln(len(raw)), ln(len(clean)), ln(len(late)),
               1 - sum(raw.values()) / max(1, len(seq)), num/n, identifiers/n,
               ln(sum(map(len, sample))/n), float(len(values) > 1024),
               len(early) / max(1, sum(early.values())), len(late) / max(1, sum(late.values()))]
    body = [0] * 128
    for item in set(filter(None, seq[:64])):
        index = blake2b(item.encode(), digest_size=1, person=b"Nexus").digest()[0]
        body[index & 127] += 1 if index >= 128 else -1
    return summary, [_sig(s) for s in (head, raw, clean, late)], body, len(set(filter(None, seq[:64])))


def _features(a, b, keys, term, data):
    (t, c), (u, d) = a, b
    (sa, ma, va, na), (sb, mb, vb, nb) = data[a], data[b]
    ha, hb = keys[t], keys[u]
    wa, wb = len(ha), len(hb)
    pa, pb = ha.index(c), hb.index(d)
    common, union = set(ha) & set(hb), set(ha) | set(hb)
    count = len(common)
    dot = sum(i*j for i, j in zip(va, vb))
    den = math.sqrt(sum(i*i for i in va)*sum(i*i for i in vb))
    idf = sum(term[k] for k in common) / max(1e-7, sum(term[k] for k in union))
    sketch = [v for ca, cb in zip(ma, mb) for v in _kmv(ca, cb)]
    raw = .5 * ratio(norm(c), norm(d)) / 100. + .5 * sketch[4]
    shallow = [raw, count/len(union), dot/max(1., den), idf, count/wa, count/wb, count, wa, wb,
               abs(wa-wb), na, nb, abs(na-nb), abs(pa-pb), abs(pa/wa-pb/wb), dot, term[c], float(den == 0)]
    j0, j1, j2 = [_kmv(ma[i], mb[j])[0] for i, j in ((0, 1), (2, 3), (3, 2))]
    da, db = math.expm1(sa[2]), math.expm1(sb[2])
    share = sketch[4]*(da+db)/(1+sketch[4])
    return shallow + sa + sb + [abs(sa[i]-sb[i]) for i in (0, 1, 4, 5, 6, 7, 9, 10)] + sketch + [
        j0, j1, j2, abs(j1-j2), sketch[2]-sketch[0], sketch[4]-sketch[2],
        share/max(1., da), share/max(1., db), 1.]


def discover(tables, table, column):
    """Rank tables and provide independently measured exact overlap/ambiguity."""
    query = (table, column)
    keyspace = tables[table].fields[column].namespace
    keys = {name: list(data.fields) for name, data in tables.items()}
    counts = Counter(c for cols in keys.values() for c in cols)
    term = {k: math.log((1+len(keys))/(1+n)) for k, n in counts.items()}
    options = [(t, c) for t, data in tables.items() if t != table
               for c, field in data.fields.items() if field.namespace == keyspace]
    def series(k):
        return [r["data"][k[1]] for r in tables[k[0]].records]
    def exact(k):
        return Counter(str(x) for x in series(k) if x is not None and str(x).strip())
    data = {k: _profile(series(k)[:1025]) for k in [query] + options}
    features = {k: _features(query, k, keys, term, data) for k in options}
    rough = {k: .25*x[0]+x[1]+.25*x[2]+predict("incumbent", x[:18]) for k, x in features.items()}
    left = exact(query)
    candidates = {}
    for k in options:
        right = exact(k)
        shared = left.keys() & right.keys()
        if not shared:
            continue
        candidates[k] = dict(source=k[0], column=k[1], common=len(shared), keys=len(left),
                             matches=sum(left[x]*right[x] for x in shared),
                             multiple=sum(right[x] > 1 for x in shared),
                             declared_namespace=keyspace, action="investigate")
    ranking = sorted(candidates, key=lambda k: (-rough[k], k))
    def refine(group):
        return sorted(group, key=lambda k: -predict("balanced", features[k]))
    order, best = cascade(ranking, lambda k: k[0], [], refine)
    return {"target": list(query), "candidates": [candidates[best[t]] for t in order],
            "other_columns": [candidates[k] for k in ranking if best[k[0]] != k],
            "examined": len(options), "encoder": "local_lexical+kmv",
            "ranker": "incumbent+balanced", "automatic_join": False}
