"""Optional retrieval over masked, non-overlapping BIRD Train output roles.
The pipeline can operate without this artifact. It must never be populated from Test.
The file is data-only. No serialized Python model, training SQL or task key is loaded.
"""

import hashlib
import json
import re
from pathlib import Path
from collections import Counter

MASK_DIGEST = "27034711a959bfb65f680c84abfe5d981346abee5827f39ed713ae5d420c0311"

WORDS = set(
    """when what where which who show would those were was have has by in of throughout and than an give is are list a the all total number for name names more date dates title titles first last top amount ID id ids identifier number numbers code codes description type how many much long do does these find get per percentage percent proportion rate ratio difference average times between compared compare to group their his her its them respectively indicate if highest lowest least most smallest oldest youngest largest greatest longer earliest latest on by every each one two three four five ten both only count distinct different there during that with whose at before from has or contain includes include year years month day days within along whether provide exceed over under by exact order ranking descending ascending value values sum value value(s) email gender age rank time seconds minutes in ascending descending full surname forename first_name last_name maximum minimum""".lower().split()
)

SUBS = {
    "provide": "show",
    "give": "show",
    "return": "show",
    "display": "show",
    "list": "show",
    "find": "get",
    "many": "many",
    "number": "number",
    "greatest": "highest",
    "maximum": "highest",
    "minimum": "lowest",
    "percentage": "percent",
    "amount": "total",
    "including": "include",
    "smallest": "lowest",
    "largest": "highest",
    "identifier": "id",
    "titles": "title",
    "names": "name",
    "ids": "id",
    "times": "times",
    "respectively": "respectively",
    "yearly": "year",
    "average": "avg",
    "mean": "avg",
    "ordered": "order",
    "ordered_by": "order",
    "different": "distinct",
    "unique": "distinct",
    "various": "distinct",
    "his": "their",
    "her": "their",
}


def pattern(x):
    bits = re.findall(
        r"'[^'\n]{2,60}'|\"[^\"\n]{2,60}\"|\b[a-z][\w-]*\b|\b\d+(?:[\-.]\d+)*|[,?%]",
        x.lower(),
    )
    out = []
    for v in bits:
        rep = SUBS.get(v, v)
        label = (
            rep
            if v in WORDS or v in SUBS or v in {",", "?", "%"}
            else (
                "digit"
                if v[0].isdigit()
                else "quoted"
                if v.startswith(("'", '"'))
                else "entity"
            )
        )
        if label != "entity" or not out or out[-1] != "entity":
            out.append(label)
    return "begin " + " ".join(out) + " end"


def _similarities(questions, word, character, matrix):
    """Index once and bound the dense workspace to 64 requests.

    Each row is normalized and scored independently. Keep the same ranking and
    tie order as a single query even when the input has nonconsecutive IDs.
    """
    from scipy.sparse import hstack
    from sklearn.preprocessing import normalize

    ids = list(questions)
    inverted = matrix.T.tocsr()
    for first in range(0, len(ids), 64):
        keys = ids[first : first + 64]
        text = [pattern(questions[k]["question"]) for k in keys]
        embedded = normalize(
            hstack([word.transform(text), 0.6 * character.transform(text)])
        )
        yield from zip(keys, (embedded @ inverted).toarray(), strict=True)


def summaries(questions, path):
    import numpy as np
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.preprocessing import normalize
    from scipy.sparse import hstack

    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != MASK_DIGEST:
        raise ValueError(
            "Expected the independently fixed Train-only masked role index"
        )
    data = json.loads(raw)

    dbs_train, seq, sigs = zip(*data["rows"])
    v = TfidfVectorizer(
        analyzer="word",
        token_pattern=r"(?u)\b\w+\b",
        ngram_range=(1, 4),
        sublinear_tf=True,
    )
    w = TfidfVectorizer(analyzer="char", ngram_range=(3, 6), sublinear_tf=True)
    mat = normalize(hstack([v.fit_transform(seq), 0.6 * w.fit_transform(seq)]))
    out = {}
    for i, raw in _similarities(questions, v, w, mat):
        hits = []
        dbfreq = Counter()
        for idx in np.argsort(-raw)[:120]:
            if len(hits) == 18 or raw[idx] < 0.205:
                break
            k = dbs_train[idx]
            if dbfreq[k] >= 3:
                continue
            dbfreq[k] += 1
            hits.append((raw[idx], sigs[idx]))
        ns = len(hits)
        priors = {}
        if ns >= 6:
            for j, label in enumerate(["width", "layout", "group", "top", "rounded"]):
                tally = Counter()
                for value, sig in hits:
                    tally[sig[j]] += round(value**2, 5)
                top, cnt = tally.most_common(1)[0]
                priors[label] = [top, round(cnt / sum(tally.values()), 3)]
        out[i] = dict(prior=priors, n=ns)
    return out


def template(obj):
    p = obj["prior"]
    if not p:
        return ""
    lines = []
    if p["layout"][1] >= 0.63:
        lines.append("likely fields, ordered: " + p["layout"][0])
    elif p["width"][1] >= 0.77:
        lines.append("likely number of result columns: " + str(p["width"][0]))
    if p["group"][1] >= 0.72 and p["group"][0]:
        lines.append("usually grouped")
    if p["top"][1] >= 0.70 and p["top"][0]:
        lines.append("usually a limited ranking")
    return "; ".join(lines)
