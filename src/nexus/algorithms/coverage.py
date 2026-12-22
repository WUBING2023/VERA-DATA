"""Coverage of target examples by the closest candidate in a source."""
import math
import re
import unicodedata


def coverage(best_scores):
    scores = list(best_scores)
    if not scores or not all(math.isfinite(x) for x in scores):
        raise ValueError("Coverage requires a finite maximum per target example.")
    return math.fsum(scores) / len(scores)


def tokens(text):
    """Word and CJK bigram features for local, embedding-free comparisons."""
    pieces = set()
    text = unicodedata.normalize("NFKC", text or "").casefold()
    for chunk in re.findall(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+", text):
        if "\u3400" <= chunk[0] <= "\u9fff" and len(chunk) > 1:
            pieces.update(chunk[i:i+2] for i in range(len(chunk) - 1))
        else:
            pieces.add(chunk)
    return frozenset(pieces)


def compare_text_sources(targets, samples):
    """Bound work. No silent truncation, and no excluded empty target rows."""
    if not targets or not samples or len(targets) * len(samples) > 250_000:
        raise ValueError("Supply a bounded target and candidate sample.")
    if any(not t or len(t) > 2000 for t in targets):
        raise ValueError("Each target needs a short example.")
    queries = [tokens(t) for t in targets]
    if not all(queries):
        raise ValueError("Some targets contain no terms.")
    groups = {}
    for source, text in samples:
        if not source or not source.strip() or len(source) > 256 or len(text or "") > 2000:
            raise ValueError("Missing group or unbounded text.")
        groups.setdefault(source, []).append(tokens(text))
    ranked = []
    for group, rows in groups.items():
        scores = [max(len(q & r) / len(q | r) for r in rows) for q in queries]
        ranked.append(dict(source=group, coverage=coverage(scores), samples=len(rows),
                           targets=len(queries), hits=sum(x > 0 for x in scores)))
    return sorted(ranked, key=lambda item: (-item["coverage"], item["source"]))
