"""Bounded candidate discovery and missing-aware cross-source entity resolution."""

from collections import Counter, defaultdict
from dataclasses import dataclass
import heapq
from itertools import combinations
import math
import re

import numpy as np
from rapidfuzz.fuzz import ratio, token_sort_ratio

from .evidence_linkage import normalized_value


_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_CODE = re.compile(r"(?=.*[a-z])(?=.*\d)[a-z0-9]{4,28}\Z")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_FULL_NUMBER = re.compile(r"[-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?\Z", re.I)


@dataclass(frozen=True, slots=True)
class RecordSignals:
    text: str
    words: frozenset[str]
    terms: frozenset[str]
    codes: frozenset[str]
    numbers: frozenset[str]
    acronym: str
    attributes: tuple[str, ...]
    numeric: tuple[float | None, ...]

    @classmethod
    def from_row(cls, row, primary, identifiers=(), fields=()):
        raw = row.get(primary) or ""
        text = normalized_value(raw)[:280]
        parts = tuple(_WORD.findall(text))
        words = frozenset(parts)
        words_for_blocking = {f"w:{word}" for word in parts if len(word) >= 3}
        grams = {f"g:{word[index:index + 3]}" for word in parts
                 for index in range(len(word) - 2)}
        code_values = {word for word in words if _CODE.fullmatch(word)}
        for field in identifiers:
            value = row.get(field) or ""
            phrase = re.sub(r"\W+|_", "", str(value).casefold())
            code_values.update(word for word in normalized_value(value).split() if _CODE.fullmatch(word))
            if _CODE.fullmatch(phrase):
                code_values.add(phrase)
        acronym = "".join(word[0] for word in parts if len(word) >= 2)
        return cls(text, words, frozenset(words_for_blocking | grams), frozenset(code_values),
                   frozenset(_NUMBER.findall(str(raw))), acronym if 3 <= len(acronym) <= 10 else "",
                   tuple(normalized_value(row.get(field))[:280] for field in fields),
                   tuple(_numeric(row.get(field)) for field in fields))


def _numeric(value):
    text = str(value or "").strip()
    if not _FULL_NUMBER.fullmatch(text):
        return None
    number = float(text)
    return number if math.isfinite(number) else None


def candidate_blocks(left, right, *, neighbors=4, posting_limit=96, exact_limit=32):
    """Union exact/code blocks and bidirectional weighted character/token retrieval.

    Posting lists and proposals per query are capped before expensive comparisons.
    Keep repeated exact labels as competitors where they fit the bounded block.
    """
    if min(neighbors, posting_limit, exact_limit) < 1:
        raise ValueError("Candidate bounds must be positive")
    pairs = set()
    evidence = Counter()
    for reverse, (queries, indexed) in enumerate(((left, right), (right, left))):
        exact, tokens = defaultdict(list), defaultdict(list)
        for index, record in enumerate(indexed):
            keys = [("label", record.text)] if record.text else []
            keys.extend(("identifier", token) for token in record.codes)
            if record.text and " " not in record.text and len(record.text) <= 10:
                keys.append(("acronym", record.text))
            if record.acronym:
                keys.append(("acronym", record.acronym))
            for key in keys:
                matches = exact[key]
                if len(matches) <= exact_limit:
                    matches.append(index)
            for term in record.terms:
                hits = tokens[term]
                if len(hits) <= posting_limit:
                    hits.append(index)

        for position, record in enumerate(queries):
            mandatory = set()
            keys = [("label", record.text)] if record.text else []
            keys.extend(("identifier", token) for token in record.codes)
            if record.text and " " not in record.text and len(record.text) <= 10:
                keys.append(("acronym", record.text))
            if record.acronym:
                keys.append(("acronym", record.acronym))
            for key in keys:
                targets = exact.get(key, ())
                if targets and len(targets) <= exact_limit:
                    mandatory.update(targets)
                    evidence[f"{key[0]}_proposals"] += len(targets)
                elif targets:
                    evidence["overfull_exact_blocks"] += 1

            rare = []
            for term in record.terms:
                hits = tokens.get(term, ())
                if hits and len(hits) <= posting_limit:
                    unit = (3 if term.startswith("w:") else 1) / math.sqrt(len(hits))
                    rare.append((unit, term, hits))
            votes = defaultdict(float)
            for weight, _, hits in heapq.nlargest(20, rare):
                for index in hits:
                    votes[index] += weight
            short_list = heapq.nlargest(neighbors * 5, votes, key=lambda i: (votes[i], -i))

            def refine(index):
                other = indexed[index]
                text = max(ratio(record.text, other.text), token_sort_ratio(record.text, other.text)) / 100
                agreed = len(record.words & other.words) / max(len(record.words | other.words), 1)
                return (.65 * text + .22 * agreed + .13 * votes[index] / max_vote, -index)

            max_vote = max((votes[i] for i in short_list), default=1)
            fuzzy = heapq.nlargest(neighbors, short_list, key=refine)
            evidence["fuzzy_proposals"] += len(fuzzy)
            options = mandatory | set(fuzzy)
            if reverse:
                pairs.update((other, position) for other in options)
            else:
                pairs.update((position, other) for other in options)
    evidence["candidates"] = len(pairs)
    return pairs, dict(evidence)


class PairSignals:
    def __init__(self, sources):
        self.frequency = {source: Counter(item.text for item in entries if item.text)
                          for source, entries in sources.items()}
        self.word_frequency = Counter(word for entries in sources.values() for item in entries for word in item.words)

    def compare(self, source, a, target, b):
        shared = a.words & b.words
        all_words = a.words | b.words
        rare_shared = sum(self.word_frequency[word] ** (-.33) for word in shared)
        rare_all = sum(self.word_frequency[word] ** (-.33) for word in all_words)
        both = bool(a.text and b.text)
        overlaps = [
            bool(both and a.text == b.text), ratio(a.text, b.text) / 100 if both else 0.0,
            token_sort_ratio(a.text, b.text) / 100 if both else 0.0,
            len(shared) / max(1, len(all_words)), len(shared) / max(1, min(len(a.words), len(b.words))),
            rare_shared / max(.01, rare_all), not both,
            min(len(a.text), len(b.text)) / max(1, len(a.text), len(b.text)),
            len(shared), max(0, len(all_words) - len(shared)),
            bool(a.acronym and a.acronym == b.text or b.acronym and b.acronym == a.text),
            math.log1p(max(self.frequency[source][a.text], self.frequency[target][b.text])),
            len(a.codes & b.codes), bool(a.codes and b.codes and a.codes.isdisjoint(b.codes)),
            len(a.numbers & b.numbers), bool(a.numbers and b.numbers and a.numbers.isdisjoint(b.numbers)),
        ]
        for left, right, x, y in zip(a.attributes, b.attributes, a.numeric, b.numeric, strict=True):
            present = bool(left and right)
            numeric = x is not None and y is not None
            overlaps.extend((present, present and left == right,
                             ratio(left, right) / 100 if present else 0.0,
                             min(abs(x - y) / max(abs(x), abs(y), 1), 1) if numeric else -1.0))
        return overlaps


def fit_pair_ranker(vectors, targets):
    """Learn relative evidence weights without exposing source record identifiers."""
    from sklearn.ensemble import HistGradientBoostingClassifier

    values = np.asarray(vectors, dtype=np.float32)
    labels = np.asarray(targets, dtype=np.int8)
    if values.ndim != 2 or set(labels) != {0, 1}:
        raise ValueError("Pair ranker needs both labeled matches and labeled non-matches")
    return HistGradientBoostingClassifier(max_iter=125, learning_rate=.09, max_leaf_nodes=23,
        min_samples_leaf=16, l2_regularization=2, random_state=31, early_stopping=False).fit(values, labels)


def rank_candidates(signals, entries, source, target, pairs, estimator, *, batch_size=8192):
    from itertools import islice

    pairs = iter(pairs)
    while batch := list(islice(pairs, batch_size)):
        vectors = np.asarray([signals.compare(source, entries[source][i], target, entries[target][j])
                              for i, j in batch], dtype=np.float32)
        probabilities = estimator.predict_proba(vectors)[:, 1]
        for (i, j), probability in zip(batch, probabilities, strict=True):
            yield (i, j, float(probability))


class ClusterResolver:
    """Resolve optional edges while enforcing authoritative scope and source uniqueness."""

    def __init__(self, sources, scopes=None):
        self.parent = {row: row for row in sources}
        self.sources = {row: {source} for row, source in sources.items()}
        self.members = {row: [row] for row in sources}
        self.scopes = {} if scopes is None else scopes

    def root(self, row):
        while self.parent[row] != row:
            self.parent[row] = self.parent[self.parent[row]]
            row = self.parent[row]
        return row

    def resolve(self, edges, *, contradictions=None):
        rejected = Counter()
        accepted = []
        scope = dict(self.scopes)
        for score, left, right in sorted(edges, key=lambda edge: (-edge[0], edge[1], edge[2])):
            a, b = self.root(left), self.root(right)
            if a == b:
                accepted.append((score, left, right))
                continue
            if self.sources[a] & self.sources[b]:
                rejected["same_source_competition"] += 1
                continue
            aa, bb = scope.get(a, ()), scope.get(b, ())
            if len(aa) != len(bb):
                raise ValueError("Every record must share the same authoritative scope schema")
            if any(x and y and x != y for x, y in zip(aa, bb, strict=True)):
                rejected["authoritative_scope_conflict"] += 1
                continue
            if contradictions is not None and any(contradictions(x, y) for x in self.members[a]
                                                   for y in self.members[b]):
                rejected["transitive_counterevidence"] += 1
                continue
            self.parent[b] = a
            self.sources[a].update(self.sources.pop(b))
            self.members[a].extend(self.members.pop(b))
            scope[a] = tuple(x or y for x, y in zip(aa, bb, strict=True))
            scope.pop(b, None)
            accepted.append((score, left, right))
        rejected["accepted_edges"] = len(accepted)
        return self.members, accepted, dict(rejected)


def cluster_pairs(groups):
    """Emit the transitive cross-source pairs implied by delivered membership."""
    for rows in groups.values():
        yield from combinations(sorted(rows), 2)
