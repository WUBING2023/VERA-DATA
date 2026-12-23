"""Verify reported aggregates without hidden labels, raw answers, private traces or API calls.

This is an arithmetic audit. It does not reproduce model inference. Input labels
describe historical experiments, except for the new role interventions on NYC TLC and soccer matches.
"""
from __future__ import annotations

from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
from itertools import product
import json
from fractions import Fraction
from math import comb, isclose
from pathlib import Path
from statistics import fmean as mean
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from vera_data import scores, standings

PINS = {
    "icu-stays.json": "762e4f591d6d6f8618a9fa4f3f170b2b30ba722286aa3732abd69313b0c5626c",
    "fixture-roles.json": "b69e335684eda91c9f0b116389e40115972410bd5bb5ce58ed298e85b141ccd6",
    "decision-flows.json": "6e1eca393fcb61b8026d68c3382b614d2855911c4288df68f20f836b689d4478",
    "paired.json": "5b1024ffa25bf004f270068664894e99edd46c5ff329baec702dbb47fdaf1cef",
    "supplement.json": "f03e2496d17de4591bf9aa428bec68ac9c03311ed1d4268dad0a44a2a8d03012",
    "role-impact.json": "7aed8470d66a9a3fc505f178a8bd752d5c39b932f73c42254f62b6747c8d6902",
}


def require(ok, why):
    if not ok:
        raise ValueError("Recheck: " + why)


def read(p):
    raw = p.read_bytes().replace(b"\r\n", b"\n")
    require(sha256(raw).hexdigest() == PINS[p.name], p.name + " digest")
    return json.loads(raw)


def dab(regraded, evidence, supp, local):
    controls = evidence["comparisons"]["DataAgentBench"]
    submitted = {122: 1, 134: 2, 128: 3, 139: None, 142: None, 145: None}
    published = standings.load()["public"]["dab"]
    variants = []
    for arm in regraded:
        counts = arm["by_dataset"]
        key = arm["number"]
        require(counts.keys() == controls.keys() and all(
            n == controls[k][0] and 0 <= v <= n for k, (n, v) in counts.items()), "DAB coverage")
        value = 100 * mean(v/n for n, v in counts.values())
        if key == 146:  # Two configurations in one PR. Resolve the model before checking the score.
            row = {"PromptQL Claude Fable 5.2": 14, "PromptQL GPT-6.2 Astra": 21}[arm["method"]]
        else:
            row = submitted[key]
        if row:
            require(round(value * 100) == published["rows"][row - 1][1], "DAB public score")
            entry = published["cited"][str(row)]
            require(entry["pr"] == key and arm["method"].replace("PromptQL ", "PromptQL + ")
                    in entry["agent"], "DAB submission and model identity")
        variants.append(dict(system=arm["method"], pr=key, listed_row=row,
                             passed=sum(v for _, v in counts.values()), macro_pct=value,
                             failures={k: n-v for k, (n, v) in counts.items() if n != v}))
    require(len(variants) == len({a["system"] for a in variants}) == 8, "eight external configurations")
    require(len({a["input_sha256"] for a in regraded}) == 8, "duplicate external input")
    split = supp["split"]
    require(sum(split.values()) == 270 and
            sum(row[1] for row in controls.values()) == split["nexus_only"] + split["both_pass"]
            and sum(row[2] for row in controls.values()) == split["phoenix_only"] + split["both_pass"],
            "DAB one-call overlap")
    stock = {"stockmarket", "stockindex", "DEPS_DEV_V1"}
    diffs = {name: (x-y)/n for name, (n, x, y) in controls.items()}
    removed_net = sum(controls[k][1] - controls[k][2] for k in stock)
    reviewed = supp["build_usage"]["reviewed"]["totals"]
    requests = standings.load()["local"]["dab"]["requests_per_trial"]
    require(sum(int(k)*v for k, v in requests.items()) == reviewed["calls"] == local["requests"]
            and sum(requests.values()) == local["trials"] and reviewed["correct"] == local["passed"],
            "DAB requests")
    return dict(regraded=variants, trials_regraded=len(variants)*270, reviewed=local,
                single_request_delta_pp=100*mean(diffs.values()), removed_net=removed_net,
                remaining_delta_pp=100*mean(d for k, d in diffs.items() if k not in stock),
                follow_up=supp["follow_up"], separate_business_checks=supp["validation"])


def bird(paired, controls, local):
    keys = ["n", "identical_n", "nexus", "chess", "askdata", "schemagate",
            "both_ask_nexus", "only_ask", "only_nexus", "neither_ask_nexus"]
    dbs = paired["by_db"]
    require(paired["fields"] == keys and dbs.keys() == local["by_database"].keys(), "BIRD columns")
    for db, v in dbs.items():
        n, same, core, chess, ask, gate, both, only_a, only_n, neither = v
        require(all(type(z) is int and 0 <= z <= n for z in v) and same in (0, n)
                and n == local["by_database"][db][1] == both + only_a + only_n + neither
                and core == both + only_n and ask == both + only_a, "BIRD pair " + db)

    def totals(scope):
        counts = {k: sum(col) for k, col in zip(keys, zip(*scope))}
        out = {key: [counts[key], 100*counts[key]/counts["n"]] for key in keys[2:6]}
        return dict(n=counts["n"], databases=len(scope), systems=out,
                    ask_only=counts["only_ask"], nexus_only=counts["only_nexus"])

    full = totals(list(dbs.values()))
    shared = totals([row for row in dbs.values() if row[1]])
    raw = paired["rechecks"]
    require([raw[k+"_shared_historical"]["legacy_db_official_ex"] for k in ("nexus", "chess")]
            == controls["detail"]["correct"], "BIRD historical shared check")
    require(all(raw[k]["official_ex"] == full["systems"][k][0] for k in ("nexus", "chess")),
            "BIRD raw fixed judge")
    recomputed = {k: {db: [v, 100*v/full["n"]] for db, v in cells.items()} for k, cells in raw.items()}
    weak = sum(dbs[k][3] - dbs[k][2] for k in ("formula_1", "thrombosis_prediction"))
    return dict(full=full, byte_identical=shared, rechecks=recomputed,
                chess_two_database_gain=weak, reused_candidates=local)


def madi(data, supplemental):
    def strict(r):
        hits, graded, found, total = r
        return (hits/graded) * (found/total)  # attribute coverage is one in the archived pair
    original = supplemental["author_strict"]
    base = {k for k in data if k.endswith("/base")}
    require(len(base) == 5 and original["P1"].keys() == base and
            all(original[k].keys() == data.keys() for k in ("P2", "P3", "P4")), "MaDI panels")
    require(all(isclose(strict(r[2]), original["P4"][k], abs_tol=1e-12) for k, r in data.items()),
            "MaDI released P4 disagrees with the evaluator count")
    series = {**original, "VERA-DATA": {k: strict(v[1]) for k, v in data.items()}}
    task_diff = {k: 100*(strict(a)-strict(b)) for k, (_, a, b) in data.items()}
    domains = sorted({k.split("/")[0] for k in data})
    gaps = {d: mean(v for k, v in task_diff.items() if k.startswith(d+"/")) for d in domains}
    # One sign per domain, not per task. Descriptive sensitivity to few domains.
    perm = [abs(mean(a*b for a, b in zip(bits, gaps.values()))) for bits in product((-1, 1), repeat=len(gaps))]
    matched = supplemental["fixed_selector"]["published_clusters"]
    return dict(five_base={k: 100*mean(v[t] for t in sorted(base)) for k, v in series.items()},
                all_twenty={k: 100*mean(v.values()) for k, v in series.items() if len(v) == 20},
                task_gap_pp=task_diff, domains_pp=gaps, wins=sum(v > 0 for v in task_diff.values()),
                sign_fraction=mean(val >= abs(mean(gaps.values()))-1e-12 for val in perm),
                extra_cells_fixed_selector=sum(x[1][0] for x in data.values()) - matched["correct"],
                initial=supplemental["initial"], fixed_selector=supplemental["fixed_selector"])


def auto(data, supplemental):
    answers = [row for topic in data["by_topic"].values() for row in topic]
    scopes = supplemental["scope"]
    original_correct = set()
    for name, row in scopes.items():
        # Preserved means byte-equivalent to the input. The original can
        # itself be wrong. Reconstruct reference agreement before editing.
        unchanged = row["non_target_preserved"]
        edits = row["non_target_reference"] - unchanged
        previous = (row["strict_matches"] - row["target_strict_matches"]
                    + row["non_target_damaged"] - row["non_target_repaired"])
        original_correct.add(previous)
        require(row == data[name] and row["target_reference"]+row["non_target_reference"] == row["reference"]
                and 0 <= previous <= row["non_target_reference"] and 0 <= unchanged
                and edits >= row["non_target_damaged"] + row["non_target_repaired"] >= 0,
                "AutoDC edit ledger " + name)
    require(len(original_correct) == 1, "different raw reference states")
    broad, limited = (scopes[k] for k in ("broad", "restricted"))
    for col, metric in enumerate(("answer_f1", "column_ratio", "workflow_f1")):
        require(isclose(mean(row[col] for row in answers), supplemental["edits"]["restricted"][1][metric]),
                "AutoDC "+metric)
    avoided = broad["non_target_damaged"] - limited["non_target_damaged"]
    fewer = broad["non_target_repaired"] - limited["non_target_repaired"]
    require(avoided - fewer == limited["strict_matches"] - broad["strict_matches"], "AutoDC net")
    return dict(requests=dict(Counter("full" if a == 1 else "partial" if a > 0 else "zero"
                                      for a, _, _ in answers)),
                avoided_damage=avoided, fewer_repairs=fewer, net_exact_cells=avoided-fewer,
                original_correct_outside_targets=original_correct.pop(),
                edits=supplemental["edits"], paper=data["paper_table_7"], initial=supplemental["initial"])


def grid(info):
    tables = {}
    for key in ("fact_grid", "entity_grid"):
        pairs = {(r[0], r[1]): r[2:4] for r in info[key]}
        require(len(info[key]) == len(pairs) == 27 and len({k for k, _ in pairs}) == 9 and
                all(i in (1, 2, 3) and 0 <= min(a, b) <= max(a, b) <= 1 for (_, i), (a, b) in pairs.items()),
                "KGI checkpoints")
        tables[key] = dict(higher=sum(a > b for a, b in pairs.values()),
                           final={k: [a*100, b*100] for (k, i), (a, b) in pairs.items() if i == 3})
    require(tables["fact_grid"]["final"].keys() == tables["entity_grid"]["final"].keys(), "KGI routes")
    return tables


def transforms(data, spec):
    def totals(test):
        return [sum(row[arm] == row[0] and test(row[0]) for row in data.values()) for arm in (1, 2)]
    require(len(data) == sum(spec["overlap_pipelines"]) == 100, "ELT pipelines")
    require(sum(r[0] for r in data.values()) == sum(spec["overlap_tables"]) == 202, "ELT target count")
    for counts, expected in [(spec["overlap_pipelines"], totals(lambda x: True)),
                             (spec["overlap_tables"], [sum(r[i] for r in data.values()) for i in (1, 2)])]:
        both, a, b, neither = counts
        require([both+a, both+b] == expected and min(counts) >= 0, "ELT marginals")
    return dict(single=totals(lambda x: x == 1), multiple=totals(lambda x: x > 1),
                one_short=sum(n - x == 1 for n, x, _ in data.values()),
                missing=202 - spec["typed_incorrect"] - sum(x for _, x, _ in data.values()),
                **spec)


def verify_roles(rows, taxi):
    require(len(rows) == 2 and all(rows[0][k] == taxi["role_impact"][k] for k in ("zone_id", "borough")),
            "two months and January service record")
    require(rows[0]["inputs"]["taxi_zone_lookup.csv"] == rows[1]["inputs"]["taxi_zone_lookup.csv"],
            "different zone dictionaries")
    out = []
    for month, rec in enumerate(rows, 1):
        require(rec["independent_sql_agrees"] and rec["zone_id"]["n"] == rec["borough"]["n"] and
                f"yellow_tripdata_2024-{month:02d}.parquet" in rec["inputs"], "TLC snapshots")
        fields = ["rows_changed", "joint_mass", "marginal_mass"]
        result = dict(n=rec["zone_id"]["n"])
        for scale in ("zone_id", "borough"):
            r = rec[scale]
            require(0 <= r["marginal_mass"] <= r["joint_mass"] <= r["rows_changed"] <= r["n"], "TV bounds")
            result[scale] = {k: 100*r[k]/r["n"] for k in fields}
        require(all(rec["zone_id"][k] >= rec["borough"][k] for k in fields), "group contraction")
        result["single_draw_upper_pct"] = {
            "id_and_zones": 50 + result["zone_id"]["rows_changed"]/2,
            "one_borough": 50 + result["borough"]["marginal_mass"]/2,
        }
        out.append(result)
    return out


def flows(records, D):
    dab = D["dab"]
    total = records["local"]["dab"]["trials_by_question"]
    reasons = Counter()
    rates = []
    require(total.keys() == dab["first"].keys(), "DAB first attempt groups")
    for key, events in dab["first"].items():
        n = sum(events.values())
        require(n == 5*len(total[key]) and n - events.get("abstained", 0) ==
                sum(t.count("1") for t in total[key]), "DAB recorded passes")
        reasons.update(events)
        rates.append(events.get("ok", 0)/n)
    r = dab["routes"]
    require(r["first_without_review"] + r["first_then_kept"] == reasons["ok"] and
            r["revised_then_kept"] + r["first_then_kept"] == dab["actions"]["keep"] and
            r["empty"] == reasons["abstained"] and sum(r.values()) == 270 and
            sum(dab["actions"].values()) == 520, "DAB action totals")
    bird = D["bird"]["initial_judge"]
    pairs = records["local"]["bird"]["original_pairs_00_01_10_11"]
    for key in ("r45", "base"):
        cells = [r[key]["pairs_00_01_10_11"] for r in bird.values()]
        require(list(map(sum, zip(*cells))) == pairs["initial."+key], "BIRD partition outcomes")
    return dict(first_pct=100*mean(rates), first_selected=reasons.pop("ok"),
                initial_other=reasons, routes=r, bird_initial_judge=bird)


def sensitivity(paired, local):
    """Delete one intact dataset at a time. These are extrema, not confidence limits."""
    def summarize(a, b, macro):
        require(a.keys() == b.keys(), "groups")
        require(all(a[k][0] == b[k][0] and a[k][0] > 0 for k in a), "sensitivity counts")

        def gap(keys):
            diffs = [(a[k][1] - b[k][1], a[k][0]) for k in keys]
            if macro:
                return 100*mean(x/n for x, n in diffs)
            return 100*sum(x for x, _ in diffs)/sum(n for _, n in diffs)

        deleted = {k: gap([j for j in a if j != k]) for k in a}
        return dict(full=gap(a), lower=min(deleted.values()), upper=max(deleted.values()),
                    leave_out=deleted, wins=sum(a[k][1] > b[k][1] for k in a),
                    losses=sum(a[k][1] < b[k][1] for k in a))

    trials = local["dab"]["trials_by_question"]
    ours = {k: [sum(map(len, q)), "".join(q).count("1")] for k, q in trials.items()}
    data = {x["method"]: summarize(ours, x["by_dataset"], True) for x in paired["dab"]}
    dbs = paired["bird"]["by_db"]

    def generator(idx):
        return {k: (v[0], v[idx]) for k, v in dbs.items()}

    bird_data = {label: summarize(generator(2), generator(idx), False)
                 for label, idx in [("AskData", 4), ("CHESS", 3), ("SchemaGate", 5)]}
    return dict(dab=data, bird=bird_data)


def fixture(data):
    """Check the published soccer control by summing absolute, two-sided imbalances."""
    n = data["matched_both"]
    groups = data["levels"]
    safe = all(
        r["n"] == r["rows_changed"] == n and 0 <= r["marginal_mass"] <= r["joint_mass"] <= n
        for r in groups.values())
    require(safe and n == 25979 and data["teams"] == 299 and data["independently_checked"]
            and data["model_calls"] == 0, "soccer audit")
    observed = {}
    for key, r in groups.items():
        observed[key] = {m: 100*r[m+"_mass"]/n for m in ("joint", "marginal")}
    expected = {}
    for key, values in data["size_control"].items():
        # For each listed directed cell use E[(A-B)+]=(E|A-B|+E[A-B])/2.
        # First sum by the total k=A+B drawn from either category. Directed
        # cells with zero positive population never contribute to this sum.
        mass = Fraction()
        for pop, draw, a, b, times in values["histogram"]:
            require(0 < draw <= pop and a > 0 and a + b <= pop and times > 0, "cell sizes")
            abs_num = sum(
                abs(2*i-k) * comb(a, i) * comb(b, k-i) * comb(pop-a-b, draw-k)
                for k in range(min(a+b, draw)+1) for i in range(k+1))
            mass += times*(Fraction(abs_num, comb(pop, draw)) + Fraction(draw*(a-b), pop))/2
        require(isclose(float(mass/n), values["expected_fraction"], abs_tol=1e-12, rel_tol=0),
                "round sizes " + key)
        expected[key] = 100*float(mass/n)
        require(sum(Fraction(times*draw*a, pop) for pop, draw, a, b, times in values["histogram"])
                == n, "control mass")
    return dict(n=n, observed_pct=observed, fixed_size_null_pct=expected,
                excess_pp={k: observed["league_season_stage"][k]-expected[k] for k in expected},
                total_home_goals=data["total_home_goals_each"],
                goal_cells=[data["home_goal_cells_changed"], data["league_team_seasons"]])


def icu(d):
    """Check counts on the same unit-stay denominator. No record data required."""
    n = d["eligible"]
    observed = d["stays_with_record"]
    a, b = d["without_exit_excess"], d["pooled_excess"]
    ex, check = d["excluded_rows"], d["audit"]
    require(n == d["independently_checked_stays"] and 0 < n <= d["stays"], "unit roster")
    require(0 < d["multi_admissions"] <= d["admissions"] <= n and
            d["admissions"] - d["multi_admissions"] == n-d["stays_in_multi"], "admissions")
    require(0 <= d["affected_admissions"] <= b <= d["stays_in_multi"] and
            0 <= d["common_excess"] <= min(a, b) and observed+a+b-d["common_excess"] <= n,
            "overlap in stay flags")
    require(observed+a == d["without_exit_stays"] and observed+b == d["pooled_stays"] and
            0 <= d["stays_without_lab"] <= n-observed, "counterfactual stay totals")
    require(sum(ex.values())+d["in_window_rows"] == d["lab_rows"] == check["lineage_rows"] and
            d["checked_cells"] == 5*d["lab_rows"] and d["in_window_rows"] >= observed,
            "lab audit")
    require(check["replay_matches"] and check["metadata_and_payload_hashes_checked"] and
            check["model_calls"] == 0 and check["state"] == "released" and
            check["denied"] == {name:403 for name in ("before_approval","requester_approval",
                                                      "other_reader","other_purpose")}, "local approvals")
    return {**d, "no_record": n-observed, "zero_duration": d["stays"]-n,
            "percent": [100*k/n for k in (observed, observed+a, observed+b)],
            "overcounts_pp": [100*a/n, 100*b/n]}


def run():
    sp = read(HERE/"supplement.json")
    paired = read(HERE/"paired.json")
    evidence = scores.load()
    records = standings.compute(standings.load(), evidence)
    benchmark = evidence["comparisons"]
    main = scores.compute(evidence)
    taxi = json.loads((ROOT/"docs/taxi-result.json").read_text(encoding="utf-8-sig"))
    roles = verify_roles(read(ROOT/"docs/role-impact.json"), taxi)
    lake = sp["lake"]["paired"]
    lake_counts = main["comparisons"]["LakeBench"]["detail"]
    require([lake[v]["hits"] for v in ("candidate", "opponent")] == lake_counts["hits"] and
            lake["gained"]-lake["lost"] == lake_counts["hits"][0]-lake_counts["hits"][1] and
            lake["hit_losses"]+lake["hit_wins"]+lake["hit_ties"] == sp["lake"]["scope"]["queries"],
            "LakeBench common query count")
    prep = benchmark["DataPrep-Bench"]
    require(prep.keys() == sp["prep"]["n_sources"].keys(), "DataPrep-Bench domains")
    scale = sp["fixed_plans"]
    require(all(r["sha_matches"] and r["correct"] == r["delivered"] and
                not (r["unexpected"] or r["missing"] or r["wrong"]) for r in scale.values()), "fixed plans")
    fresh = sp["transfer_38"]
    return dict(trajectories=flows(standings.load(), read(HERE/"decision-flows.json")),
                sensitivity=sensitivity(paired, standings.load()["local"]),
                comparisons=main["comparisons"], separate_conditions=main["separate_conditions"],
                dab=dab(paired["dab"], evidence, sp["dab"], records["DataAgentBench"]),
                bird=bird(paired["bird"], main["comparisons"]["BIRD"], records["BIRD"]),
                madi=madi(benchmark["MaDI-Bench"], sp["madi"]),
                auto=auto(benchmark["AutoDCWorkflow"], sp["auto"]),
                lake=sp["lake"], kgi=grid(sp["kgi"]), elt=transforms(benchmark["ELT-Bench"], sp["elt"]),
                prep={d: [mean(x[i] for x in rows.values()) for i in (0, 1)] for d, rows in prep.items()},
                fixed_plans=sum(row["correct"] for row in scale.values()),
                scripted_positive=sum(sp["scripted_facts"]["delivered"]),
                scripted_negative=sum(sp["scripted_facts"]["withheld"]),
                first_attempts=list(map(sum, zip(*fresh.values()))), roles=roles,
                soccer=fixture(read(ROOT/"docs/fixture-roles.json")),
                icu=icu(read(ROOT/"docs/icu-stays.json")),
                input_rows=sum(r["n"] for r in roles), historical_token_and_micro_cny=sp["budget"])


def main():
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("--json", action="store_true", help="all calculations as UTF-8 JSON")
    opt = cli.parse_args()
    result = run()
    if opt.json:
        print(json.dumps(result, indent=2, ensure_ascii=True, allow_nan=False))
        return
    standings.show(standings.run())
    print()
    scores.show(scores.run())
    print("\nIndependent arithmetic checks")
    print("DAB: archived third-party validator outcomes:", result["dab"]["trials_regraded"])
    for scope in ("full", "byte_identical"):
        r = result["bird"][scope]
        print("BIRD:", scope, r["n"], {k: v[0] for k, v in r["systems"].items()})
    print("MaDI: wins, domain sign fraction:", result["madi"]["wins"], result["madi"]["sign_fraction"])
    print("AutoDC: extra exact cells:", result["auto"]["net_exact_cells"])
    print("KGI: higher fact / entity F1:", *[v["higher"] for v in result["kgi"].values()])
    print("ELT: pipeline passes (single / multi):", result["elt"]["single"], result["elt"]["multiple"])
    d = result["icu"]
    print("eICU: unit stays with draws / eligible:", d["stays_with_record"], "/", d["eligible"],
          "| added flags ignoring exit / pooling:", d["without_exit_excess"], "/", d["pooled_excess"])
    print("Soccer: matches, excess over round-size control (pp):", result["soccer"]["n"], result["soccer"]["excess_pp"])
    print("TLC: trips in two files:", result["input_rows"], "| separate fixed-plan rows:", result["fixed_plans"])


if __name__ == "__main__":
    main()
