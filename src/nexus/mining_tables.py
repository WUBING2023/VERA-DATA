"""Analyze frozen Parquet deliveries with full-population counts and bounded display results."""

from math import ceil, isfinite
from pathlib import Path

import polars as pl

from .mining import CATEGORICAL, MAX_SCATTER_POINTS, NUMERIC, MiningError, MiningRequest, date_key, require_field, trend_points


MAX_TREND_POINTS = 730


def collect(frame: pl.LazyFrame) -> pl.DataFrame:
    return frame.collect(engine="streaming")


def numeric(name: str | None, fields: dict) -> pl.Expr:
    if name is None:
        return pl.lit(1.0)
    if fields[name] == "integer":
        return pl.col(name)
    value = pl.col(name).cast(pl.Float64, strict=False)
    return pl.when(value.is_finite()).then(value)


def category(name: str, fields: dict) -> pl.Expr:
    value = pl.col(name)
    return pl.when(value.str.strip_chars() != "").then(value) if fields[name] == "text" else value


def trend(frame, fields, spec):
    require_field(fields, spec.date_field, {"text"})
    require_field(fields, spec.value_field, NUMERIC)
    days = frame.select(pl.col(spec.date_field).map_elements(date_key, return_dtype=pl.String).alias("day"),
                        numeric(spec.value_field, fields).cast(pl.Float64).alias("metric")).drop_nulls()
    rollup = days.group_by("day").agg(pl.col("metric").sum().alias("value"), pl.len().alias("records")).sort("day")
    daily = (row for batch in rollup.collect_batches(chunk_size=512, engine="streaming") for row in batch.iter_rows())
    return trend_points(daily, spec, display_limit=MAX_TREND_POINTS)


def concentration(frame, fields, spec):
    require_field(fields, spec.group_field, CATEGORICAL)
    require_field(fields, spec.value_field, NUMERIC)
    rows = frame.select(category(spec.group_field, fields).alias("group"),
                        numeric(spec.value_field, fields).cast(pl.Float64).alias("metric")).drop_nulls()
    totals = rows.group_by("group").agg(pl.col("metric").sum().alias("value"), pl.len().alias("records"),
                                       pl.col("metric").min().alias("minimum"))
    statistics = collect(totals.select(pl.len().alias("groups"), pl.col("records").sum().alias("observations"),
                                       pl.col("value").sum().alias("total"),
                                       pl.col("minimum").min().alias("minimum"))).row(0, named=True)
    if statistics["minimum"] is not None and statistics["minimum"] < 0:
        raise MiningError("集中度要求每笔指标为非负值。可改用记录数。")
    overall = statistics["total"]
    if not isfinite(overall) or overall <= 0:
        raise MiningError("所有分组的指标合计为零、缺失或超出表示范围。")
    shares = totals.with_columns((pl.col("value") / overall).alias("share"))
    hhi = collect(shares.select(pl.col("share").pow(2).sum())).item()
    top = shares.sort(["value", "group"], descending=[True, False]).head(spec.limit)
    displayed = collect(top.with_columns(pl.col("share").cum_sum().clip(0.0, 1.0).alias("cumulative_share")))
    return {"observations": statistics["observations"], "groups": statistics["groups"], "total": overall, "hhi": hhi,
            "top_three_share": displayed.head(3)["share"].sum(), "groups_omitted": statistics["groups"] - displayed.height,
            "entries": displayed.drop("minimum").to_dicts()}


def correlation(frame, fields, spec):
    require_field(fields, spec.x_field, NUMERIC)
    require_field(fields, spec.y_field, NUMERIC)
    if spec.x_field == spec.y_field:
        raise MiningError("请选择两个不同的数值字段。")
    pairs = frame.select(numeric(spec.x_field, fields).alias("x"), numeric(spec.y_field, fields).alias("y")).drop_nulls()
    totals = collect(pairs.select(pl.len().alias("records"), pl.col("x").n_unique().alias("x_unique"),
                                 pl.col("y").n_unique().alias("y_unique"))).row(0, named=True)
    count = totals["records"]
    if count < 3:
        raise MiningError("至少需要三条同时具有两个数值的记录。")
    defined = min(totals["x_unique"], totals["y_unique"]) > 1
    rho = collect(pairs.select(pl.corr(pl.col("x").rank("average"), pl.col("y").rank("average"))
                               .clip(-1.0, 1.0))).item() if defined else None
    points = collect(pairs.gather_every(ceil(count / MAX_SCATTER_POINTS))).to_dicts()
    return {"observations": count, "spearman_rho": rho, "status": "defined" if defined else "constant_field",
            "plot_observations": len(points), "points": points}


def association(frame, fields, spec):
    require_field(fields, spec.left_field, CATEGORICAL)
    require_field(fields, spec.right_field, CATEGORICAL)
    if spec.left_field == spec.right_field:
        raise MiningError("请选择两个不同的分类字段。")
    values = frame.select(category(spec.left_field, fields).alias("left"),
                          category(spec.right_field, fields).alias("right")).drop_nulls()
    pairs = values.group_by("left", "right").len(name="records")
    total, distinct = collect(pairs.select(pl.col("records").sum(), pl.len())).row(0)
    if not total:
        raise MiningError("两个分类字段没有共同有效的记录。")
    measured = pairs.with_columns(
        (pl.col("records") / total).alias("support"),
        (pl.col("records") / pl.col("records").sum().over("left")).alias("confidence"),
    ).with_columns((pl.col("confidence") / (pl.col("records").sum().over("right") / total)).alias("lift"))
    rules = measured.filter(pl.col("support") >= spec.min_support, pl.col("confidence") >= spec.min_confidence,
                            pl.col("lift") >= spec.min_lift)
    count = collect(rules.select(pl.len())).item()
    shown = collect(rules.sort(["lift", "records", "left", "right"], descending=[True, True, False, False]).head(spec.limit))
    return {"observations": total, "observed_pairs": distinct, "rules_matching_thresholds": count, "rules": shown.to_dicts()}


METHODS = {"trend": trend, "concentration": concentration, "correlation": correlation, "association": association}


def analyze_table(path: Path, bundle: dict, request: MiningRequest) -> dict:
    frame = pl.scan_parquet(path, glob=False, low_memory=True)
    fields = {item["id"]: item["type"] for item in bundle["dictionary"]["fields"]}
    result = METHODS[request.method](frame, fields, request)
    total = bundle["quality"]["accepted"]
    return {**result, "input_rows": total, "excluded_rows": total - result["observations"]}
