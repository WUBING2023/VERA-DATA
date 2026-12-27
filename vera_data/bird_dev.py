"""Public, aggregate-only arithmetic for the 2026-12-27 BIRD Dev 1106 follow-up.

The report's eight fixed comparisons remain in evidence.json. No question,
reference query, prediction, model reply or per-question verdict is included.
"""

# Each row gives database, N, same-batch R47 correct, then three groups of
# (correct, corrected vs R47, regressed vs R47), in the order of ROUTES.
ROUTES = ("generation_replay", "nine_draft_review", "historical_review")
ROWS = (
    ("california_schools", 89, 35, 37, 6, 4, 36, 4, 3, 40, 6, 1),
    ("card_games", 191, 135, 128, 7, 14, 131, 6, 10, 139, 5, 1),
    ("codebase_community", 186, 144, 149, 10, 5, 149, 10, 5, 154, 12, 2),
    ("debit_card_specializing", 64, 47, 53, 10, 4, 55, 11, 3, 55, 9, 1),
    ("european_football_2", 129, 97, 99, 7, 5, 99, 7, 5, 104, 9, 2),
    ("financial", 106, 30, 33, 6, 3, 33, 6, 3, 34, 6, 2),
    ("formula_1", 174, 112, 119, 14, 7, 121, 13, 4, 122, 13, 3),
    ("student_club", 158, 137, 141, 7, 3, 142, 7, 2, 143, 6, 0),
    ("superhero", 129, 117, 118, 1, 0, 118, 1, 0, 117, 1, 1),
    ("thrombosis_prediction", 163, 98, 101, 11, 8, 105, 11, 4, 109, 13, 2),
    ("toxicology", 145, 103, 90, 3, 16, 100, 5, 8, 105, 6, 4),
)
# Different nonempty, different empty, prediction timeout, reference timeout, missing.
FAILURES = ((439, 21, 3, 3, 0), (418, 21, 3, 3, 0), (396, 10, 1, 4, 1))
FAILURE_NAMES = (
    "different_nonempty",
    "different_empty",
    "prediction_timeout",
    "reference_timeout",
    "missing",
)


def summarize(roster, rows=ROWS):
    """Check denominators and paired outcomes before calculating question-weighted EX."""
    if len(roster) != 11 or len(rows) != 11 or sum(roster.values()) != 1534:
        raise ValueError("Expected the complete BIRD Dev 1106 roster")
    seen = set()
    for db, n, baseline, *data in rows:
        if db in seen or db not in roster or roster[db] != n:
            raise ValueError("Missing, repeated or misaligned BIRD database")
        seen.add(db)
        if (
            len(data) != 3 * len(ROUTES)
            or not 0 <= baseline <= n
            or any(type(x) is not int or x < 0 for x in (n, baseline, *data))
        ):
            raise ValueError("Invalid BIRD counts")
        for i in range(0, len(data), 3):
            correct, gains, losses = data[i : i + 3]
            if (
                gains > n - baseline
                or losses > baseline
                or baseline + gains - losses != correct
            ):
                raise ValueError("Inconsistent paired BIRD outcomes")
    total = sum(roster.values())
    base = sum(row[2] for row in rows)
    result = {
        "split": "BIRD Dev 1106",
        "date": "2026-12-27",
        "scope": "Local replay on a reused development set. No hidden Test score or rank.",
        "questions": total,
        "databases": len(seen),
        "same_batch_r47": {"correct": base, "ex_pct": 100 * base / total},
        "official": False,
        "new_model_calls_during_replay": 0,
        "routes": {},
    }
    for offset, (name, failed) in enumerate(zip(ROUTES, FAILURES, strict=True)):
        correct, gains, losses = (
            sum(row[3 + offset * 3 + j] for row in rows) for j in range(3)
        )
        if correct + sum(failed) != total:
            raise ValueError("Incomplete BIRD failure accounting")
        result["routes"][name] = {
            "correct": correct,
            "ex_pct": 100 * correct / total,
            "gains": gains,
            "losses": losses,
            "net": gains - losses,
            "difference_pp": 100 * (gains - losses) / total,
            "failures": dict(zip(FAILURE_NAMES, failed, strict=True)),
            "uses_dev_fitted_selector": name == "historical_review",
        }
    return result


def show(result):
    print("\nBIRD Dev 1106 | local follow-up | no hidden Test score or rank")
    n = result["questions"]
    baseline = result["same_batch_r47"]
    print(
        f"  R47, same batch           {baseline['correct']}/{n}  {baseline['ex_pct']:.2f}%"
    )
    for name, row in result["routes"].items():
        label = name.replace("_", " ")
        note = (
            "  (Dev-fitted upstream selector)"
            if row["uses_dev_fitted_selector"]
            else ""
        )
        print(
            f"  {label:<25} {row['correct']}/{n}  {row['ex_pct']:.2f}%"
            f"  {row['difference_pp']:+.2f} pp{note}"
        )
    print("Reused replies or candidates. See docs/bird-dev1106.md for conditions.")
