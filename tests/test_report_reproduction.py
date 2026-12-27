"""Regression checks for traceability of the public report and role-swap CLI."""
import csv
from hashlib import sha256
import json
import re
from pathlib import Path
import subprocess
import sys

import pytest

from nexus.algorithms.role_impact import RoleImpact
from vera_data import roles, standings
from vera_data.__main__ import main

ROOT = Path(__file__).resolve().parents[1]
PAPER = ROOT/"Report/paper"


def test_offline_paper_recalculation(tmp_path):
    output = subprocess.check_output(
        [sys.executable, "-I", "-B", str(PAPER/"recalculate.py"), "--json"], cwd=tmp_path)
    d = json.loads(output)
    assert d["dab"]["trials_regraded"] == 2160
    assert d["trajectories"]["first_pct"] == pytest.approx(91.2991452991453)
    assert d["trajectories"]["first_selected"] == 252
    assert d["trajectories"]["routes"]["revised_then_kept"] == 15
    assert d["trajectories"]["bird_initial_judge"]["other_dev"]["base"]["changed"] == 0
    assert d["dab"]["removed_net"] == 29
    assert d["dab"]["remaining_delta_pp"] == pytest.approx(2.368742368742369)
    assert [(r["pr"], r["passed"]) for r in d["dab"]["regraded"]] == [
        (122, 268), (134, 264), (128, 262), (139, 261), (142, 269), (145, 269), (146, 240), (146, 231)]
    assert d["bird"]["full"]["ask_only"] - d["bird"]["full"]["nexus_only"] == 56
    shared = d["bird"]["byte_identical"]
    assert shared["n"] == 834 and shared["databases"] == 6
    assert shared["systems"]["askdata"][0] - shared["systems"]["nexus"][0] == 25
    assert d["bird"]["chess_two_database_gain"] == 34
    assert d["auto"]["net_exact_cells"] == 7693 and d["auto"]["original_correct_outside_targets"] == 75497
    assert d["madi"]["wins"] == 17 and d["madi"]["extra_cells_fixed_selector"] == 22
    assert d["madi"]["sign_fraction"] == .125
    assert d["kgi"]["fact_grid"]["higher"] == 27 and d["kgi"]["entity_grid"]["higher"] == 23
    assert [d["elt"]["single"], d["elt"]["multiple"]] == [[12, 16], [10, 6]]
    assert d["first_attempts"] == [20, 38] and d["fixed_plans"] == 4821725
    sg = d["sensitivity"]
    assert len(sg["dab"]) == 8 and len(sg["bird"]) == 3
    gallery = sg["dab"]["DataGallery + semantic layer"]
    assert gallery["full"] == pytest.approx(-5/6)
    assert gallery["leave_out"]["agnews"] == pytest.approx(-20/11)
    assert gallery["leave_out"]["PATENTS"] == pytest.approx(10/11)
    assert len(gallery["leave_out"]) == 12 and gallery["wins"] == gallery["losses"] == 1
    assert sg["bird"]["AskData"]["upper"] == pytest.approx(-100*41/(1534-186))
    assert sg["bird"]["AskData"]["lower"] == pytest.approx(-100*59/(1534-129))
    assert d["soccer"]["goal_cells"] == [1425, 1481]
    assert d["soccer"]["excess_pp"]["marginal"] == pytest.approx(31.577562796438)
    assert d["soccer"]["fixed_size_null_pct"]["joint"] == pytest.approx(97.273492474566)
    assert d["input_rows"] == 5972150 and d["scripted_positive"] == 30
    subprocess.run([sys.executable, "-B", str(PAPER/"paired_tables.py"), "--check"],
                   cwd=tmp_path, check=True)


def test_mixed_versions_never_change_local_position():
    bird = standings.run()["BIRD"]
    mixed = bird["mixed_dev_sensitivity"]
    assert (mixed["n"], mixed["higher"], mixed["maximum_public_pct"]) == (134, 61, 84.09)
    assert "position_if_inserted" not in mixed and bird["position_if_inserted"] == 6
    assert "official_rank" not in mixed and bird["official_rank"] is None
    public = standings.load()["public"]
    assert public["dab"]["cited"]["14"]["pr"] == public["dab"]["cited"]["21"]["pr"] == 146
    assert "Fable" in public["dab"]["cited"]["14"]["agent"]
    assert "Astra" in public["dab"]["cited"]["21"]["agent"]
    assert public["bird"]["cited"]["28"] == public["bird"]["cited"]["38"] == "RS Anonymous"
    assert public["bird"]["test_top"][0] == [3, "SiriusAI-SQL", 8362]


def test_unrecognized_dev_cohort_change_is_rejected():
    from vera_data import scores
    data = standings.load()
    data["public"]["bird"]["mixed_version_dev"].pop()
    with pytest.raises(ValueError, match="mixed Dev coverage"):
        standings.compute(data, scores.load())


def test_cli_pairs_match_installable_example(capsys):
    data = ROOT/"examples/tlc-borough-pairs.csv"
    args = ["roles", str(data), "--left", "pickup", "--right", "dropoff", "--count", "trips"]
    main([*args, "--json"])
    out = json.loads(capsys.readouterr().out)
    delivery = json.loads((ROOT/"docs/taxi-result.json").read_bytes())
    assert out["counts"] == delivery["role_impact"]["borough"]
    assert out["source_sha256"] == sha256(data.read_bytes()).hexdigest()
    assert out["model_calls"] == 0 and not out["certified"] and not out["published"]
    main(args)
    assert "381,159" in capsys.readouterr().out


def test_role_cli_preserves_id_strings_and_does_not_print_payload(tmp_path, capsys):
    csv_file = tmp_path/"pairs.csv"
    csv_file.write_bytes('\ufeff原,现,extra\r\n01,1,neverprint\r\n"隐私,字符",01,a\r\n1,"隐私,字符",b\r\n'.encode())
    main(["roles", str(csv_file), "--left", "原", "--right", "现", "--json"])
    raw = capsys.readouterr().out
    out = json.loads(raw)
    assert "neverprint" not in raw and "隐私" not in str(out)
    assert out["fractions"] == {"row_change": 1, "joint_tv": 1, "marginal_tv": 0}
    assert out["source_sha256"] == sha256(csv_file.read_bytes()).hexdigest()


@pytest.mark.parametrize("body", ["x,x,n\n1,2,3", "x,y,n\na,,2", "x,y,n\nA,B,-1", "x,y,n\nA,B,0",
                                  "x,y,n\nA,B,1.3", "x,y,n\nA,B", "x,y,n\nA,B,1,secret",
                                  "x,y,n\nA,B,99999999999999999999999999999999999999"])
def test_role_cli_rejects_bad_projections(tmp_path, body):
    f = tmp_path/"input.csv"
    f.write_text(body, encoding="utf-8")
    with pytest.raises(ValueError):
        roles.audit(f, "x", "y", "n")


def test_no_partial_sample_on_distinct_pair_limit(tmp_path, monkeypatch):
    f = tmp_path/"input.csv"
    f.write_text("x,y\na,b\nc,d\n", encoding="utf-8")
    monkeypatch.setattr(roles, "MAX_PAIRS", 1)
    with pytest.raises(ValueError, match="distinct"):
        roles.audit(f, "x", "y")
    with pytest.raises(ValueError):
        roles.audit(f, "x", "x")


def test_role_impact_requires_integral_event_counts():
    for value in (True, 1.0, "1"):
        with pytest.raises(ValueError, match="integers"):
            RoleImpact(value, 0, 0, 0)


def test_site_csv_and_public_cohorts_are_from_one_revision():
    from website import export

    assert (ROOT/"website/evidence.js").read_text(encoding="utf-8") == export.snapshot()
    csv_file = ROOT/"docs/report-results.csv"
    assert csv_file.read_text(encoding="utf-8") == export.report_csv()
    with csv_file.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    data = export.build()
    assert [r["benchmark"] for r in rows] == list(export.ORDER)
    assert all(not r["official_rank"] for r in rows)
    assert [(r["position_if_inserted"], r["including_local"]) for r in rows
            if r["snapshot_url"]] == [("2", "76"), ("6", "12")]
    assert all(not r["position_if_inserted"] for r in rows[2:])
    for row in rows:
        study = data["studies"][row["benchmark"]]
        assert all(row[k] == v for k, v in study.items())


@pytest.mark.parametrize("name,shown,earlier,count", [
    ("DataAgentBench", "98.33", "84.16", 75),
    ("BIRD", "68.71", "62.78", 11),
])
def test_displayed_examples_include_every_higher_public_row(name, shown, earlier, count):
    from website import export

    data = export.build()
    assert data["studies"][name]["nexus"] == shown
    assert data["controls"][name]["nexus"] == earlier
    view = data["context"][name]
    assert sum(view[k] for k in ("higher", "equal", "lower")) == count
    examples = view["examples"]
    assert len(examples) == len({label for label, value in examples}) == 7
    assert sorted(examples, key=lambda row: -row[1]) == examples
    assert examples[view["higher"]] == ("VERA-DATA", float(shown))
    assert sum(v > float(shown) for label, v in examples) == view["higher"]
    assert examples[0][1] == float(data["studies"][name]["comparator"])


def test_paper_sources_and_landing_pages_link_to_distributed_files():
    papers = {p.name for p in (ROOT/"Report").glob("VERA-DATA-Research-*.pdf")}
    assert len(papers) == 2
    for path in ("README.md", "README.zh-CN.md", "Report/README.md",
                 "Report/paper/README.md", "website/index.html", "docs/standings.md", "docs/role-context.md"):
        page = ROOT/path
        body = page.read_text(encoding="utf-8")
        for link in re.findall(r'(?:href="|src="|\]\()([^"\s()#]+)', body):
            if ":" in link or link.startswith("//"):
                continue
            target = (page.parent/link).resolve()
            assert target.is_relative_to(ROOT) and target.exists(), (path, link)
        if path in ("Report/README.md", "website/index.html"):
            assert all(name in body for name in papers)


def test_typeset_audit_binds_each_pair_to_its_label():
    from Report.paper.check_pdfs import check_table, REFERENCE
    from website.export import report_csv
    rows = list(csv.DictReader(report_csv().splitlines()))
    lines = []
    for row in rows:
        name = row["benchmark"]
        title = {"BIRD": "BIRD-SQL", "ELT-Bench": "ELT-Bench++"}.get(name, name)
        lines.append(f'{title} {row["nexus"]} {REFERENCE[name]} {row["comparator"]}')
    text = "\n".join(lines)
    check_table(text, rows)
    for bad in (text.replace("RS 72.69", "CHESS 72.69"), text.replace("99.17", "97.50"),
                text.replace("68.71 RS 72.69", "72.69 RS 68.71"), text+f"\n{lines[0]}"):
        with pytest.raises(ValueError):
            check_table(bad, rows)
