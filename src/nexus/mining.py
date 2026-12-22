"""Deterministic analysis of authorized dataset versions."""

from collections import Counter, defaultdict, deque
from datetime import date, datetime
from math import ceil, fsum, isfinite, sqrt
from statistics import median
from typing import Annotated, Literal

from pydantic import Field

from .contracts import Contract, Name


NUMERIC = {"integer", "number", "decimal"}
CATEGORICAL = {"text", "boolean"}
MODIFIED_Z_FACTOR = 0.6744897501960817
MAX_SCATTER_POINTS = 240


class MiningError(ValueError):
    pass


class MiningInput(Contract):
    purpose_ref: Name


class TrendInput(MiningInput):
    method: Literal["trend"]
    date_field: Name
    value_field: Name | None = None
    window: int = Field(default=7, ge=5, le=60)
    threshold: float = Field(default=3.5, gt=0, le=10)


class ConcentrationInput(MiningInput):
    method: Literal["concentration"]
    group_field: Name
    value_field: Name | None = None
    limit: int = Field(default=12, ge=3, le=50)


class CorrelationInput(MiningInput):
    method: Literal["correlation"]
    x_field: Name
    y_field: Name


class AssociationInput(MiningInput):
    method: Literal["association"]
    left_field: Name
    right_field: Name
    min_support: float = Field(default=0.05, gt=0, le=1)
    min_confidence: float = Field(default=0.5, gt=0, le=1)
    min_lift: float = Field(default=1.01, ge=1, le=25)
    limit: int = Field(default=15, ge=1, le=50)


MiningRequest = Annotated[TrendInput | ConcentrationInput | CorrelationInput | AssociationInput,
                          Field(discriminator="method")]


def require_field(fields: dict, name: str | None, allowed: set[str]) -> None:
    if name is not None and fields.get(name) not in allowed:
        raise MiningError(f"交付字典中的字段 {name} 不符合该方法所需类型。")


def number(row: dict, name: str | None) -> float | None:
    if name is None:
        return 1.0
    value = row.get(name)
    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
        return None
    try:
        numeric = float(value)
    except ValueError:
        return None
    return numeric if isfinite(numeric) else None


def date_key(value) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return (date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value).date()).isoformat()
    except ValueError:
        return None


def trend(rows: list[dict], fields: dict, spec: TrendInput) -> dict:
    require_field(fields, spec.date_field, {"text"})
    require_field(fields, spec.value_field, NUMERIC)
    bins = defaultdict(list)
    for row in rows:
        key, value = date_key(row.get(spec.date_field)), number(row, spec.value_field)
        if key is not None and value is not None:
            bins[key].append(value)
    return trend_points(((key, fsum(bins[key]), len(bins[key])) for key in sorted(bins)), spec)


def trend_points(daily, spec: TrendInput, *, display_limit: int | None = None) -> dict:
    points = deque(maxlen=display_limit)
    history = deque(maxlen=spec.window)
    counts = Counter()
    observations = days = 0
    for key, value, count in daily:
        if not isfinite(value):
            raise MiningError("日累计值超出可表示范围。")
        point = {"day": key, "value": value, "records": count, "median": None, "mad": None,
                 "score": None, "status": "insufficient_history"}
        if len(history) == spec.window:
            center = median(history)
            spread = median(abs(value - center) for value in history)
            point.update(median=center, mad=spread, status="zero_variability")
            if spread > 0:
                score = MODIFIED_Z_FACTOR * (value - center) / spread
                if not isfinite(score):
                    raise MiningError("异常分数超出可表示范围。")
                point.update(score=score, status="unusual" if abs(score) >= spec.threshold else "typical")
        points.append(point)
        history.append(value)
        counts[point["status"]] += 1
        observations += count
        days += 1
    if not days:
        raise MiningError("没有可按日期汇总的记录。请选含 ISO 日期的字段。")
    return {"observations": observations, "calendar_days_observed": days,
            "assessed_days": counts["typical"] + counts["unusual"], "unusual_days": counts["unusual"],
            "insufficient_history_days": counts["insufficient_history"], "zero_variability_days": counts["zero_variability"],
            "points": list(points), **({"points_omitted": days - len(points)} if display_limit is not None else {})}


def category(row: dict, name: str):
    value = row.get(name)
    return value if isinstance(value, bool) or isinstance(value, str) and value.strip() else None


def concentration(rows: list[dict], fields: dict, spec: ConcentrationInput) -> dict:
    require_field(fields, spec.group_field, CATEGORICAL)
    require_field(fields, spec.value_field, NUMERIC)
    bins = defaultdict(list)
    for row in rows:
        label, value = category(row, spec.group_field), number(row, spec.value_field)
        if label is not None and value is not None:
            if value < 0:
                raise MiningError("集中度要求每笔指标为非负值。可改用记录数。")
            bins[label].append(value)
    totals = {key: fsum(values) for key, values in bins.items()}
    total = fsum(totals.values())
    if total <= 0:
        raise MiningError("所有分组的指标合计为零或缺失，无法计算占比。")
    ordered = sorted(totals, key=lambda key: (-totals[key], str(key)))
    fractions = [totals[key] / total for key in ordered]
    entries = []
    cumulative = 0.0
    for key, share in zip(ordered[:spec.limit], fractions[:spec.limit], strict=True):
        cumulative = min(1.0, cumulative + share)
        entries.append({"group": key, "value": totals[key], "records": len(bins[key]), "share": share,
                        "cumulative_share": cumulative})
    return {"observations": sum(map(len, bins.values())), "groups": len(ordered), "total": total,
            "hhi": fsum(fraction**2 for fraction in fractions), "top_three_share": fsum(fractions[:3]),
            "groups_omitted": len(ordered) - len(entries), "entries": entries}


def ranks(values: list[float]) -> list[float]:
    counts = Counter(values)
    rank = {}
    first = 1
    for value, count in sorted(counts.items()):
        rank[value] = first + (count - 1) / 2
        first += count
    return [rank[value] for value in values]


def correlation(rows: list[dict], fields: dict, spec: CorrelationInput) -> dict:
    require_field(fields, spec.x_field, NUMERIC)
    require_field(fields, spec.y_field, NUMERIC)
    if spec.x_field == spec.y_field:
        raise MiningError("请选择两个不同的数值字段。")
    pairs = [pair for row in rows if None not in (pair := (number(row, spec.x_field), number(row, spec.y_field)))]
    if len(pairs) < 3:
        raise MiningError("至少需要三条同时具有两个数值的记录。")
    x, y = zip(*pairs, strict=True)
    left, right = ranks(x), ranks(y)
    center = (len(pairs) + 1) / 2
    a = [v - center for v in left]
    b = [v - center for v in right]
    denom = sqrt(fsum(v**2 for v in a) * fsum(v**2 for v in b))
    value = fsum(v * w for v, w in zip(a, b, strict=True)) / denom if denom else None
    if value is not None:
        value = min(1.0, max(-1.0, value))
    plotted = pairs[::max(1, ceil(len(pairs) / MAX_SCATTER_POINTS))]
    return {"observations": len(pairs), "spearman_rho": value, "status": "defined" if denom else "constant_field",
            "plot_observations": len(plotted), "points": [{"x": a, "y": b} for a, b in plotted]}


def association(rows: list[dict], fields: dict, spec: AssociationInput) -> dict:
    require_field(fields, spec.left_field, CATEGORICAL)
    require_field(fields, spec.right_field, CATEGORICAL)
    if spec.left_field == spec.right_field:
        raise MiningError("请选择两个不同的分类字段。")
    pairs = Counter(pair for row in rows if None not in
                    (pair := (category(row, spec.left_field), category(row, spec.right_field))))
    total = sum(pairs.values())
    if total == 0:
        raise MiningError("两个分类字段没有共同有效的记录。")
    left = Counter()
    right = Counter()
    for (a, b), count in pairs.items():
        left[a] += count
        right[b] += count
    rules = []
    for (a, b), count in pairs.items():
        support, confidence = count / total, count / left[a]
        lift = confidence / (right[b] / total)
        if support >= spec.min_support and confidence >= spec.min_confidence and lift >= spec.min_lift:
            rules.append({"left": a, "right": b, "records": count, "support": support,
                          "confidence": confidence, "lift": lift})
    rules.sort(key=lambda rule: (-rule["lift"], -rule["records"], str(rule["left"]), str(rule["right"])))
    return {"observations": total, "observed_pairs": len(pairs), "rules_matching_thresholds": len(rules),
            "rules": rules[:spec.limit]}


METHODS = {"trend": trend, "concentration": concentration, "correlation": correlation, "association": association}


def analyze(bundle: dict, spec: MiningRequest) -> dict:
    rows = bundle["data"]
    fields = {field["id"]: field["type"] for field in bundle["dictionary"]["fields"]}
    try:
        result = METHODS[spec.method](rows, fields, spec)
    except OverflowError as error:
        raise MiningError("数值范围超出当前分析的计算能力。") from error
    # A non-finite score can occur if a valid finite measurement is far outside a tiny baseline.
    if spec.method == "trend" and any(point["score"] is not None and not isfinite(point["score"])
                                      for point in result["points"]):
        raise MiningError("异常分数超出可表示范围。")
    return {**result, "input_rows": len(rows), "excluded_rows": len(rows) - result["observations"]}
