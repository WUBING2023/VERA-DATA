"""Public summary checks use only aggregate counts. They never run the private solver."""

import json
from pathlib import Path

import pytest

from vera_data import bird_dev, scores
from vera_data.__main__ import main


def roster():
    return {db: sum(row) for db, row in scores.load()["comparisons"]["BIRD"].items()}


def test_preserve_control_and_expose_distinct_replays(capsys):
    main(["scores", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["comparisons"]["BIRD"]["detail"]["correct"] == [963, 1018]
    study = data["separate_conditions"]["bird_dev1106_review"]
    assert study["official"] is False and study["new_model_calls_during_replay"] == 0
    assert (study["questions"], study["databases"]) == (1534, 11)
    assert study["same_batch_r47"]["correct"] == 1055
    assert set(study["routes"]) == set(bird_dev.ROUTES)
    for name, expected in zip(
        bird_dev.ROUTES,
        [
            (1068, 82, 69, 69.62, False),
            (1089, 81, 47, 70.99, False),
            (1122, 86, 19, 73.14, True),
        ],
        strict=True,
    ):
        row = study["routes"][name]
        assert (
            row["correct"],
            row["gains"],
            row["losses"],
            round(row["ex_pct"], 2),
            row["uses_dev_fitted_selector"],
        ) == expected
        assert row["correct"] + sum(row["failures"].values()) == 1534
        assert row["net"] == row["gains"] - row["losses"]
    highest = study["routes"]["historical_review"]
    assert round(highest["difference_pp"], 2) == 4.37
    assert highest["failures"]["missing"] == 1
    main(["scores"])
    output = capsys.readouterr().out
    for token in (
        "62.78",
        "68.77%",
        "69.62%",
        "70.99%",
        "73.14%",
        "Dev-fitted",
        "no hidden Test",
    ):
        assert token in output


def test_verify_alignment_even_when_database_order_changes():
    reference = roster()
    assert bird_dev.summarize(reference, bird_dev.ROWS[::-1]) == bird_dev.summarize(
        reference
    )
    joined = [*bird_dev.ROWS[:-1], bird_dev.ROWS[0]]
    with pytest.raises(ValueError):
        bird_dev.summarize(reference, joined)
    with pytest.raises(ValueError):
        bird_dev.summarize(reference, bird_dev.ROWS[:-1])


@pytest.mark.parametrize(
    "position,changed", [(1, 88), (2, 90), (3, 36), (4, -1), (8, 0), (11, True)]
)
def test_damaged_summary_is_not_accepted(position, changed):
    rows = [list(row) for row in bird_dev.ROWS]
    rows[0][position] = changed
    with pytest.raises(ValueError):
        bird_dev.summarize(roster(), rows)


def test_docs_and_summary_agree():
    root = Path(__file__).resolve().parents[1]
    result = bird_dev.summarize(roster())
    for member in ("README.md", "README.zh-CN.md", "docs/bird-dev1106.md"):
        doc = (root / member).read_text("utf-8")
        for row in result["routes"].values():
            assert f"{row['ex_pct']:.2f}%" in doc
    study = (root / "docs/bird-dev1106.md").read_text("utf-8").splitlines()
    for db, n, base, first, _, _, nine, _, _, history, gained, lost in bird_dev.ROWS:
        assert study.count(
            f"| {db} | {n} | {base} | {first} | {nine} | {history} | {gained} / {lost} |"
        ) == 1
