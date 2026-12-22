from collections import defaultdict
from itertools import combinations, product
import re

from rapidfuzz import fuzz

from .contracts import FieldRef, KeyPair, Link, Snapshot
from .relationships import advanced, measure, normalized_name, relationship_id, time_value
from .sources import series_for


GROUP_LABELS = {
    "region", "site", "plant", "tenant", "branch", "district", "country", "facility", "hospital", "ward",
    "warehouse", "org", "organization", "store", "scope", "group", "postcode", "zip", "municipality",
    "区域", "地区", "院区", "厂区", "站点", "仓库", "分组", "租户", "门店", "邮编", "机构", "部门",
}
EXPIRY_LABELS = {
    "end", "end date", "end time", "ends", "until", "expiry", "expiration", "expires", "expires at",
    "valid to", "valid until", "effective to", "effective end", "validity end", "validity to",
    "结束", "结束日期", "结束时间", "有效期至", "失效时间", "到期日", "到期时间", "截止日期",
}


def words(name: str) -> str:
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    return normalized_name(name)


def spelling(left: Snapshot, right: Snapshot, a: str, b: str) -> float:
    lhs, rhs = (words(source.fields[key].path[-1]) for source, key in ((left, a), (right, b)))
    return fuzz.ratio(lhs, rhs)


def field_classes(snapshot: Snapshot) -> tuple[list[str], list[str]]:
    dates, names = [], []
    for name, field in snapshot.fields.items():
        if field.type != "text":
            continue
        values = list(dict.fromkeys(series_for(snapshot, name).drop_nulls()))[:80]
        if not values:
            continue
        if sum(bool(time_value(value)) for value in values) * 5 >= len(values) * 4:
            dates.append(name)
        elif sum(any(character.isalpha() for character in value) and len(value) >= 4 for value in values
                 ) * 5 >= len(values) * 4:
            names.append(name)
    return dates, names


def pair(a: str, b: str) -> KeyPair:
    return KeyPair(left=a, right=b)


def candidate(left: Snapshot, right: Snapshot, a: str, b: str, method="exact", pairs=(), end=None) -> Link:
    return Link(left=FieldRef(source=left.source, field=a), right=FieldRef(source=right.source, field=b),
                cardinality="many_to_one", reason="Candidate from source profiles", method=method,
                pairs=pairs, valid_to=end)


def scope_variants(link: Link, left, right) -> list[Link]:
    """Possible omitted partitions and expiry for the same anchor, to be measured on the frozen inputs."""
    if link.supplement:
        return []
    used_left = {link.left.field, *(item.left for item in link.pairs)}
    used_right = {link.right.field, link.valid_to, *(item.right for item in link.pairs)}
    groupings = []
    for name, field in left.fields.items():
        if name in used_left or field.type not in {"integer", "text"}:
            continue
        raw = words(field.path[-1])
        labels = set(raw.split()) | set(words(name).split())
        if not labels & GROUP_LABELS:
            continue
        for other, match in right.fields.items():
            if other in used_right or field.type != match.type:
                continue
            if field.namespace and match.namespace and field.namespace != match.namespace:
                continue
            if field.semantic and match.semantic and field.semantic != match.semantic:
                continue
            if name == other or raw == words(match.path[-1]):
                groupings.append(pair(name, other))
    # Prefer stable candidates. Composite scopes remain within the Link contract.
    groupings = sorted(groupings, key=lambda item: (item.left != item.right, item.left, item.right))
    available = 3 - len(link.pairs)
    subsets = [()]
    if available:
        subsets.extend((part,) for part in groupings[:3])
    combined = []
    for part in groupings[:3]:
        if len(combined) < available and all(part.left != prev.left and part.right != prev.right for prev in combined):
            combined.append(part)
    if len(combined) > 1:
        subsets.append(tuple(combined))
    endings = [link.valid_to]
    if link.method == "effective" and link.valid_to is None:
        endings.extend(name for name, field in right.fields.items() if name not in used_right and field.type == "text"
                       and ({words(name), words(field.path[-1])} & EXPIRY_LABELS))
    return [
        link.model_copy(update={"pairs": (*link.pairs, *parts), "valid_to": ending,
                                "reason": "复核冻结数据中的额外业务分组或生效截止条件。"})
        for parts in subsets for ending in endings[:4]
        if (parts or ending != link.valid_to) and all(part.right != ending for part in parts)
    ]


def search_pair(left: Snapshot, right: Snapshot, singles: list[dict], classes: dict) -> list[dict]:
    left_dates, left_names = classes[left.source]
    right_dates, right_names = classes[right.source]
    proposed = {}

    def inspect(link: Link) -> dict:
        key = relationship_id(link)
        if key not in proposed:
            proposed[key] = measure(left, right, link)
        return proposed[key]

    def collect(candidates: list[dict], limit: int) -> list[dict]:
        hits = [item for item in candidates if item["types_match"] and item["matches"]
                and not item["right_duplicate_keys"]]
        return sorted(hits, key=lambda item: (-item["matches"], -item["nonidentical_text_matches"],
                                               len(item["definition"].get("pairs", ()))))[:limit]

    exact = [(item["left"]["field"], item["right"]["field"], item["matches"], item["right_distinct"])
             for item in singles if item["types_match"] and item["namespace_matches"] is not False
             and item["matches"] >= min(3, len(left.records)) and item["right_duplicate_keys"]]
    exact.sort(key=lambda item: (item[2], spelling(left, right, item[0], item[1]), item[3]), reverse=True)
    # Both components must repeat on the right; an already unique key needs no extra equality field.
    composite = []
    for size, components in ((2, exact[:8]), (3, exact[:5])):
        for first, *rest in combinations(components, size):
            if len({item[0] for item in (first, *rest)}) != size or len({item[1] for item in (first, *rest)}) != size:
                continue
            composite.append(inspect(candidate(left, right, first[0], first[1],
                                               pairs=tuple(pair(a, b) for a, b, _, _ in rest))))

    # Exact blocking fields use repeated, non-time keys and retain groups with more than one observed value.
    group_candidates = [(a, b) for a, b, count, distinct in exact if distinct > 1
                        and count * 2 >= len(left.records) and a not in left_dates and b not in right_dates]
    block_keys = tuple(pair(a, b) for a, b in group_candidates[:3])

    def name_rank(names: tuple[str, str]) -> float:
        a, b = names
        labels = (words(source.fields[key].path[-1]).split() for source, key in ((left, a), (right, b)))
        labelled = sum(bool({"name", "title", "label", "dba", "alias"} & set(label)) for label in labels)
        return 30 * labelled + spelling(left, right, a, b)

    fuzzy = []
    for a, b in sorted(product(left_names, right_names), key=name_rank, reverse=True)[:5]:
        usable = [key for key in block_keys if key.left != a and key.right != b]
        blocks = [(), *((key,) for key in usable)]
        if len(usable) >= 2 and usable[0].left != usable[1].left and usable[0].right != usable[1].right:
            blocks.append(tuple(usable[:2]))
        fuzzy.extend(inspect(candidate(left, right, a, b, method="fuzzy", pairs=keys)) for keys in blocks)

    def end_like(name: str) -> bool:
        return bool({"end", "ends", "until", "expiration", "expiry", "expires", "closed", "to"}
                    & set(words(right.fields[name].path[-1]).split()))

    temporal = []
    ending = [name for name in right_dates if end_like(name)]
    for a, b in product(left_dates[:4], [name for name in right_dates if name not in ending][:3]):
        group_choices = [(), *((key,) for key in block_keys[:2])]
        for keys in group_choices:
            end = next((name for name in ending if all(key.right != name for key in keys)), None)
            temporal.append(inspect(candidate(left, right, a, b, method="effective", pairs=keys, end=end)))
            if end:
                temporal.append(inspect(candidate(left, right, a, b, method="effective", pairs=keys)))

    return [*collect(composite, 6), *collect(fuzzy, 5), *collect(temporal, 6)]


def discover_advanced(snapshots: dict[str, Snapshot], singles: list[dict]) -> list[dict]:
    by_source_pair = defaultdict(list)
    for item in singles:
        by_source_pair[item["left"]["source"], item["right"]["source"]].append(item)
    classes = {key: field_classes(snapshot) for key, snapshot in snapshots.items()}
    return [candidate for left, right in product(snapshots.values(), repeat=2)
            if left.source != right.source and (
                any(field.semantic is None for field in left.fields.values())
                or any(field.semantic is None for field in right.fields.values())
            )
            for candidate in search_pair(left, right, by_source_pair[left.source, right.source], classes)]


def include_proposed(snapshots: dict[str, Snapshot], evidence: list[dict], links: list[Link], resolutions=None) -> list[dict]:
    known = {item["id"] for item in evidence}
    additions = []
    for link in links:
        if not advanced(link) or link.left.source == link.right.source:
            continue
        key = relationship_id(link)
        left, right = snapshots.get(link.left.source), snapshots.get(link.right.source)
        if key not in known and left is not None and right is not None:
            additions.append(measure(left, right, link, (resolutions or {}).get(key)))
            known.add(key)
    return [*evidence, *additions] if additions else evidence
