from collections import Counter, defaultdict
from importlib.metadata import version
from math import isfinite

from .contracts import Link, Snapshot
from .relationships import RelationshipResult
from .sources import series_for


MIN_ANCHORS = 30
MAX_BLOCK_COMPARISONS = 1_000_000
MIN_PROBABILITY = 0.99
COMPETITOR_PROBABILITY = 0.5
MIN_WEIGHT_LEAD = 1.0
RANDOM_SEED = 2718


def text_fields(snapshot: Snapshot, columns: list[str]) -> list[list[str | None]]:
    return [[str(value).strip() or None if value is not None else None for value in series_for(snapshot, name)]
            for name in columns]


def blocking_columns(left: list[list], right: list[list]) -> tuple[list[str], int]:
    estimates = []
    for index, (left_values, right_values) in enumerate(zip(left, right, strict=True)):
        counts_l, counts_r = Counter(left_values), Counter(right_values)
        size = sum(counts_l[value] * counts_r[value] for value in counts_l if value is not None)
        if size:
            estimates.append((size, f"f{index}"))
    names, total = [], 0
    for size, name in sorted(estimates):
        if total + size <= MAX_BLOCK_COMPARISONS:
            names.append(name)
            total += size
    return names, total


def comparisons(library, link: Link):
    result = []
    for index, field in enumerate(link.supplement):
        column = f"f{index}"
        if field.comparator == "name":
            result.append(library.NameComparison(column).configure(term_frequency_adjustments=True))
        elif field.comparator == "edit":
            result.append(library.DamerauLevenshteinAtThresholds(column, [1, 2]))
        elif field.comparator == "date_yyyymmdd":
            result.append(library.DateOfBirthComparison(column, input_is_string=True, datetime_format="%Y%m%d",
                                                        invalid_dates_as_null=True))
        else:
            result.append(library.ExactMatch(column).configure(term_frequency_adjustments=True))
    return result


def candidates(link: Link, left: list[list], right: list[list], blocking: list[str], anchor_count: int):
    import duckdb
    import pyarrow as pa
    from splink import DuckDBAPI, Linker, SettingsCreator, block_on
    from splink import comparison_library

    def table(fields):
        return pa.table({"position": pa.array(range(len(fields[0]))),
                         **{f"f{i}": pa.array(values, type=pa.string()) for i, values in enumerate(fields)}})

    settings = SettingsCreator(link_type="link_only", unique_id_column_name="position",
                               comparisons=comparisons(comparison_library, link),
                               blocking_rules_to_generate_predictions=[block_on(column) for column in blocking],
                               probability_two_random_records_match=min(0.5, anchor_count / (len(left[0]) * len(right[0]))),
                               retain_matching_columns=False)
    with duckdb.connect(config={"threads": 1}) as connection:
        db = DuckDBAPI(connection)
        inputs = [db.register(table(fields), dataset_display_name=side) for side, fields in (("a", left), ("b", right))]
        linker = Linker(inputs, settings, log_level=None)
        linker.training.estimate_u_using_random_sampling(max_pairs=1e6, seed=RANDOM_SEED)
        for column in blocking[:2]:
            linker.training.estimate_parameters_using_expectation_maximisation(
                block_on(column), estimate_without_term_frequencies=True)
        predicted = linker.inference.predict(threshold_match_probability=COMPETITOR_PROBABILITY)
        return predicted.as_record_list()


def corroborated(left: list[list], right: list[list], a: int, b: int) -> bool:
    observed = [(x[a], y[b]) for x, y in zip(left, right, strict=True) if x[a] is not None and y[b] is not None]
    return len(observed) >= 2 and any(x == y for x, y in observed)


def supplement(left: Snapshot, right: Snapshot, link: Link, base: RelationshipResult, *,
               legacy_reserved_candidates: bool = False) -> RelationshipResult:
    occupied = [position for position in base.targets if position is not None]
    evidence = {"state": "insufficient_exact_anchors", "exact_matches": len(occupied), "added_matches": 0}
    base.probabilistic = evidence
    if len(occupied) < MIN_ANCHORS or len(set(occupied)) != len(occupied) or all(i is not None for i in base.targets):
        return base
    try:
        import duckdb
        from splink.internals.exceptions import SplinkException
    except ImportError:
        evidence["state"] = "splink_unavailable"
        return base

    fields_l = text_fields(left, [field.left for field in link.supplement])
    fields_r = text_fields(right, [field.right for field in link.supplement])
    blocking, budget = blocking_columns(fields_l, fields_r)
    if len(blocking) < 2:
        evidence["state"] = "insufficient_blocking_evidence"
        return base
    try:
        scored = candidates(link, fields_l, fields_r, blocking, len(occupied))
    except (duckdb.Error, ImportError, SplinkException, ValueError):
        evidence["state"] = "splink_failed"
        return base

    reserved = set(occupied)
    by_left, by_right = defaultdict(list), defaultdict(list)
    for item in scored:
        a, b = int(item["position_l"]), int(item["position_r"])
        if base.targets[a] is None and (not legacy_reserved_candidates or b not in reserved):
            # Rounded probabilities and stable row positions keep the decision reproducible across replays.
            probability = round(float(item["match_probability"]), 10)
            weight = round(float(item["match_weight"]), 6)
            if not isfinite(probability) or not isfinite(weight):
                continue
            by_left[a].append((weight, b, probability))
            by_right[b].append((weight, a))

    for a, options in sorted(by_left.items()):
        ranked = sorted(options, reverse=True)
        weight, b, probability = ranked[0]
        reverse = sorted(by_right[b], reverse=True)
        # The anchored target is still a competitor. Skipping it can promote the wrong runner-up.
        if b in reserved:
            base.exceptions[a] = "conflicting_probabilistic_candidates"
            continue
        weak = probability < MIN_PROBABILITY or not corroborated(fields_l, fields_r, a, b)
        if weak:
            base.exceptions[a] = "probabilistic_below_threshold"
            continue
        if (reverse[0][1] != a or (len(ranked) > 1 and weight - ranked[1][0] < MIN_WEIGHT_LEAD)
                or (len(reverse) > 1 and weight - reverse[1][0] < MIN_WEIGHT_LEAD)):
            base.exceptions[a] = "conflicting_probabilistic_candidates"
            continue
        base.targets[a] = b
        base.scores[a] = {"method": "splink", "probability": probability}
    evidence.update(state="measured", engine=f"splink-{version('splink')}", added_matches=len(base.scores),
                    blocking_fields=[link.supplement[int(name[1:])].model_dump(mode="json") for name in blocking],
                    candidate_budget=budget, residual_candidates=sum(map(len, by_left.values())),
                    threshold=MIN_PROBABILITY, seed=RANDOM_SEED)
    return base
