"""Reconstruct the published-score context for two *local* research runs.

Only reviewed scores get a numerical insertion. Never insert a tuned run in a
general-only cohort, rank Dev against Test, or pool the two research versions.
No calls to the model, browser, upstream graders or private archive.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from importlib.resources import files
import json
from statistics import fmean
from . import scores

DIGEST = "5cdc959b69bfa5b95cc0ec9ef0219a39591111897fc708c60b982964d4c9d7d5"
DIFFICULTIES = ("simple", "moderate", "challenging")


def require(condition, key):
    if not condition:
        raise ValueError("Invalid comparison evidence: " + key)


def load():
    body = files("vera_data").joinpath("standings.json").read_bytes().replace(b"\r\n", b"\n")
    require(sha256(body).hexdigest() == DIGEST, "standings.json checksum")
    return json.loads(body)


def position(percent, public_bp):
    """Competition position at displayed precision. Count ties explicitly."""
    local = int((Decimal(str(percent))*100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    require(0 <= local <= 10000 and len(public_bp) and
            all(type(n) is int and 0 <= n <= 10000 for n in public_bp), "percentage")
    above = sum(n > local for n in public_bp)
    tied = sum(n == local for n in public_bp)
    return dict(position_if_inserted=1+above, including_local=1+len(public_bp),
                higher=above, equal=tied, lower=len(public_bp)-above-tied,
                displayed_pct=local/100, maximum_public_pct=max(public_bp)/100,
                behind_maximum_pp=(max(public_bp)-local)/100)


def _dab(data, public, evidence):
    entries = public["rows"]
    require([r[0] for r in entries] == list(range(1, 76)) and
            all(type(r[2]) is bool for r in entries), "DAB display rows")
    public_bp = [r[1] for r in entries]
    require(public_bp == sorted(public_bp, reverse=True), "DAB display order")
    require(data["tuned"] is True and data["hints"] is True and data["submitted"] is False
            and data["run"] == "R19.34", "DAB local protocol")
    qs = data["trials_by_question"]
    target = evidence["additional"]["dab_higher_budget"]["reviewed"]
    require(qs.keys() == target["by_dataset"].keys() and len(qs) == 12, "DAB domains")
    for name, tasks in qs.items():
        require(all(isinstance(t, str) and len(t) == 5 and not set(t)-set("01") for t in tasks),
                "five DAB verdicts")
        require([len(tasks)*5, sum(t.count("1") for t in tasks)] == target["by_dataset"][name],
                "DAB cross-check " + name)
    attempts = [t for row in qs.values() for t in row]
    requests = data["requests_per_trial"]
    require(len(attempts) == 54 and all(k in ("1", "2", "3", "4") and type(v) is int and v >= 0
                                     for k, v in requests.items()) and sum(requests.values()) == 270 and
            sum(int(k)*v for k, v in requests.items()) == target["requests"], "DAB budget")
    by_round = [100*fmean(fmean(int(t[j]) for t in row) for row in qs.values()) for j in range(5)]
    passed = sum(t.count("1") for t in attempts)
    pct = 100*fmean(fmean(t.count("1")/5 for t in row) for row in qs.values())
    require(abs(pct-fmean(by_round)) < 1e-10, "DAB averaging")
    return dict(run=data["run"], score_pct=pct, stratified_by_round_pct=by_round,
                pooled_pct=100*passed/270, passed=passed, trials=270, requests=target["requests"],
                cohort="Overall, including benchmark-informed prompts",
                general_rows_exclude_local=sum(not r[2] for r in entries),
                tuned=True, hints=True, current_tuned_submissions_accepted=False,
                official_rank=None, **position(pct, public_bp))


def _bird(data, public, evidence):
    require(data["run"] == "R47" and data["split"] == "dev_20251106"
            and public["dev"] == "20251106" and public["fields"] ==
            ["html_row", "dev_ex_bp", "test_ex_bp"], "BIRD Dev version and columns")
    entries = public["rows"]
    require(len(entries) == len({v[0] for v in entries}) == 11, "BIRD badge rows")
    results = data["results"]
    require(data["columns"] == ["correct", "different_nonempty", "different_empty",
                                "prediction_timeout", "reference_timeout"], "BIRD outcomes")
    old = evidence["comparisons"]["BIRD"]
    require(results.keys() == old.keys() and len(results) == 11, "BIRD databases")
    by_diff = {key: [0]*5 for key in DIFFICULTIES}
    by_db = {}
    for db, tasks in results.items():
        for name, row in tasks.items():
            require(name in by_diff and len(row) == 5 and all(type(x) is int and x >= 0 for x in row),
                    "BIRD difficulty")
            by_diff[name] = [x+y for x, y in zip(row, by_diff[name])]
        by_db[db] = [sum(r[0] for r in tasks.values()), sum(map(sum, tasks.values()))]
        require(by_db[db][1] == sum(old[db]), "BIRD database denominator")
    require([sum(v) for v in by_diff.values()] == [860, 443, 231], "BIRD difficulty totals")
    failures = dict(zip(data["columns"], map(sum, zip(*by_diff.values()))))
    passed = failures.pop("correct")
    paired = data["original_pairs_00_01_10_11"]
    for name, row in paired.items():
        require(len(row) == 4 and all(type(x) is int and x >= 0 for x in row) and sum(row) == 1534
                and row[1]+row[3] == passed+(1 if name.startswith("initial.") else 0),
                "BIRD paired checks")
    pct = 100*passed/1534
    # All cells are included only as a sensitivity count. Explicitly do
    # not calculate a rank across unversioned and older development data.
    mixed = dict(public["mixed_version_dev"])
    require(len(mixed) == len(public["mixed_version_dev"]) == 134
            and all(mixed[ix] == value for ix, value, _ in entries), "BIRD mixed Dev coverage")
    broad = position(pct, list(mixed.values()))
    sensitivity = {key: broad[key] for key in ("higher", "lower", "equal", "maximum_public_pct")}
    sensitivity["n"] = len(mixed)
    return dict(run=data["run"], score_pct=pct, passed=passed, n=1534,
                mixed_dev_sensitivity=sensitivity, failures=failures,
                counts_by_difficulty={k: [v[0], sum(v)] for k, v in by_diff.items()}, by_database=by_db,
                identity_rule_gains={k: row[1]-row[2] for k, row in paired.items()},
                cohort="Overall EX, Dev cells explicitly marked 20251106",
                candidate_reuse=True, official_test_pct=None, official_rank=None,
                **position(pct, [r[1] for r in entries]))


def compute(data, evidence):
    require(data["schema"] == 1 and data["as_of"] == "2026-12-23", "frozen version")
    existing = scores.compute(evidence)
    dab = _dab(data["local"]["dab"], data["public"]["dab"], evidence)
    bird = _bird(data["local"]["bird"], data["public"]["bird"], evidence)
    return dict(as_of=data["as_of"], status="Numerical insertion only. Neither local result is listed.",
                DataAgentBench=dab, BIRD=bird,
                sources={k: obj["url"] for k, obj in data["public"].items()},
                separate_budget_experiments={k: existing["comparisons"][k] for k in ("DataAgentBench", "BIRD")})


def run():
    return compute(load(), scores.load())


def research_view():
    """One report row per study. Keep the older budget controls in scores."""
    result = scores.run()["comparisons"]
    check = run()
    public = load()["public"]
    require(public["dab"]["cited"]["1"]["pr"] == 122 and
            public["bird"]["cited"]["28"] == "RS Anonymous" and
            max(public["bird"]["rows"], key=lambda row: row[1])[0] == 28, "reference identity")
    for key, metric, ref in (
        ("DataAgentBench", "Stratified Pass@1", "DataGallery + semantic layer, Qwen3.8-Max"),
        ("BIRD", "EX, Dev 20251106", "RS, highest marked Dev 20251106"),
    ):
        v = check[key]
        # For unlisted runs, differences are calculated at the display
        # precision of the public results. No within-budget claim is made.
        result[key] = dict(metric=metric, unit="%", reference=ref,
                           nexus=v["displayed_pct"], comparator=v["maximum_public_pct"],
                           difference=-v["behind_maximum_pp"], detail=v)
    return result


def show(data):
    print(data["as_of"] + " | " + data["status"])
    for key in ("DataAgentBench", "BIRD"):
        d = data[key]
        print(f'{key} | {d["run"]} | {d["score_pct"]:.2f}% | {d["cohort"]}')
        print(f'  {d["higher"]} higher, {d["equal"]} tied, {d["lower"]} lower. '
              f'If inserted: {d["position_if_inserted"]}/{d["including_local"]}. Official rank: none.')
    mix = data["BIRD"]["mixed_dev_sensitivity"]
    print(f'  Mixed Dev sensitivity: {mix["higher"]} of {mix["n"]} higher. Different versions, no rank.')
    print("DAB: tuned, with hints. BIRD: reused Dev candidates, no hidden Test result.")
    print("For the separate request-budget experiments use: python -m vera_data scores")
