"""Synthetic boundary checks. The public eICU files are never needed for unit tests."""
import csv
import gzip
import json
from pathlib import Path

import pytest

from Report.paper.recalculate import icu
from examples import icu_stays as study

pa = study.pa
ROOT = Path(__file__).resolve().parents[1]


def small_case(folder):
    # A second stay in the same admission has only post-exit rows.
    # A third has no labs, a fourth has no usable duration.
    stays = [(1, 10, 1800), (2, 10, 300), (3, 11, 130), (4, 12, 0)]
    labs = [(11, 1, -1), (12, 1, 0), (13, 1, 1439), (14, 1, 1440),
            (15, 2, 300), (16, 2, 310), (17, 4, 0)]
    for name, rows in [("stays", stays), ("labs", labs)]:
        filename, columns = study.PROJECTIONS[name]
        with gzip.open(folder/filename, "wt", newline="", encoding="utf8") as stream:
            writer = csv.writer(stream)
            writer.writerow([*columns, "unused"])
            writer.writerows([*r, "must_not_appear"] for r in rows)
    roster = pa.table(dict(zip(study.PROJECTIONS["stays"][1], zip(*stays))))
    received = pa.table(dict(zip([t[0] for t in study.TARGETS], zip(
        *((lab, unit, t, *stays[unit-1][1:]) for lab, unit, t in labs)))))
    return received, roster


def test_stay_is_not_admission_and_endpoints_are_half_open(tmp_path):
    rows, roster = small_case(tmp_path)
    d = study.verify(tmp_path, rows, roster)
    assert [d["stays"], d["eligible"], d["stays_without_lab"]] == [4, 3, 1]
    assert [d["in_window_rows"], d["stays_with_record"]] == [2, 1]
    assert [d["pooled_stays"], d["without_exit_stays"], d["common_excess"]] == [2, 2, 1]
    assert d["excluded_rows"] == dict(zero_duration=1, before_entry=1, after_day=1,
                                      after_exit_within_day=2)
    assert "must_not_appear" not in json.dumps(d)
    with pytest.raises(RuntimeError, match="unmodified"):
        study.run(tmp_path)


def test_stay_check_fails_if_name_or_key_is_changed(tmp_path):
    rows, roster = small_case(tmp_path)
    with pytest.raises(RuntimeError, match="projection"):
        study.verify(tmp_path, rows.rename_columns(["x"]+rows.column_names[1:]), roster)
    with pytest.raises(RuntimeError, match="altered"):
        study.verify(tmp_path, rows.set_column(1, "unit_stay", pa.array([1]*rows.num_rows)), roster)
    with pytest.raises(RuntimeError, match="Duplicate"):
        study.verify(tmp_path, pa.concat_tables([rows, rows.slice(0, 1)]), roster)


def test_published_unit_stay_counts():
    d = json.loads((ROOT/"docs/icu-stays.json").read_bytes())
    verified = icu(d)
    assert [round(v, 2) for v in verified["percent"]] == [91.07, 93.42, 95.10]
    assert [round(v, 2) for v in verified["overcounts_pp"]] == [2.35, 4.03]
    assert [verified["zero_duration"], verified["no_record"]] == [12, 224]
    assert verified["inputs"] == study.EXPECTED
    with pytest.raises(ValueError):
        icu(dict(d, common_excess=60))
    with pytest.raises(ValueError):
        icu(dict(d, pooled_stays=2384))
