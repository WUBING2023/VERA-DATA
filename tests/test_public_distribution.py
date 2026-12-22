"""Release surface. Additional installed-package checks are in docs/reproduction.md."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tomllib
import xml.etree.ElementTree as ET

import pytest

import nexus
from nexus.studio import mcp as studio_mcp
import vera_data
from vera_data import demo, scores

ROOT = Path(__file__).resolve().parents[1]


def test_metadata_and_license_agree():
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    release = json.loads((ROOT / "product-release.json").read_text(encoding="utf-8"))
    assert vera_data.__version__ == nexus.__version__ == meta["version"] == release["product"]["version"]
    assert meta["license"] == release["product"]["license"] == "LicenseRef-MITNC-1.0"
    assert "Copyright (c) 2026 Bin Wu" in (ROOT / "LICENSE").read_text(encoding="utf8")
    assert release["github"]["repository"] == "VERA-DATA"


def test_published_scores_have_audit_units():
    data = scores.run()
    expected = {
        "LakeBench": (44.22, 41.97), "MaDI-Bench": (84.38, 79.15),
        "AutoDCWorkflow": (77.14, 62.56), "KGI-Bench": (93.92, 90.18),
        "BIRD": (62.78, 66.36), "DataAgentBench": (84.16, 65.99),
        "DataPrep-Bench": (.7963, .7906), "ELT-Bench": (41.09, 35.64),
    }
    rows = data["comparisons"]
    assert rows.keys() == expected.keys()
    for name, pair in expected.items():
        decimals = 4 if name == "DataPrep-Bench" else 2
        assert tuple(round(rows[name][k], decimals) for k in ("nexus", "comparator")) == pair
    assert data["separate_conditions"]["datagovbench"]["nexus"] is None
    assert rows["ELT-Bench"]["detail"]["complete_pipelines"] == [22, 22]
    assert rows["DataAgentBench"]["detail"]["passes"] == [211, 179]
    assert rows["MaDI-Bench"]["nexus"] != pytest.approx(100 * 13183 / 15548)
    assert rows["DataAgentBench"]["nexus"] != pytest.approx(100 * 211 / 270)


@pytest.mark.parametrize("key", ["MaDI-Bench","DataAgentBench","BIRD","ELT-Bench","LakeBench"])
def test_an_omitted_unit_cannot_raise_the_score(key):
    data = scores.load()
    data["comparisons"][key].popitem()
    with pytest.raises(ValueError, match="Inconsistent"):
        scores.compute(data)


def test_rdf_graph_agrees_on_the_total_reference():
    data = scores.load()
    data["comparisons"]["KGI-Bench"]["Nexus"][-1][-1] -= 1
    with pytest.raises(ValueError, match="reference graph"):
        scores.compute(data)


def test_demo_checks_the_source_data():
    data = demo.run()
    assert data["all_cells_match"] and data["sources_unchanged"]
    assert data["source_writes"] == data["model_calls"] == 0
    assert data["published"] is False
    published = json.loads((ROOT/"docs/visit-result.json").read_text(encoding="utf-8-sig"))
    assert data["answer"] == published["east"]


def test_swapping_answers_is_detected(monkeypatch):
    real = demo.reference

    def corrupt(folder):
        x = real(folder)
        x["with_both"], x["with_neither"] = x["with_neither"], x["with_both"]
        return x

    monkeypatch.setattr(demo,"reference",corrupt)
    with pytest.raises(RuntimeError, match="check failed"):
        demo.run()


def test_taxi_aggregation_and_refusal_receipt():
    case = json.loads((ROOT/"docs/taxi-result.json").read_text(encoding="utf-8-sig"))
    assert sum(map(sum, case["by_pickup_then_dropoff"])) == case["trips"] == 2_964_624
    assert case["lineage_rows"] == case["distinct_output_ids"] == case["trips"]
    assert case["checked_cells"] == case["trips"]*3
    assert case["swapped_names_would_change"] == 2_803_858 and case["mismatched_trips"] == 0
    assert len(case["denied"]) == 4 and set(case["denied"].values()) == {403}
    assert case["plan"] == "fixed" and case["replay_matches"]


def test_windows_stdio_loads_optional_numpy_before_pipe_workers(monkeypatch):
    loaded = []
    monkeypatch.setattr(sys,"platform","win32")
    monkeypatch.setattr(studio_mcp.importlib,"import_module",loaded.append)
    monkeypatch.setattr(studio_mcp.importlib.util,"find_spec",lambda name: None)
    studio_mcp._prime_numeric_runtime()
    assert not loaded
    monkeypatch.setattr(studio_mcp.importlib.util,"find_spec",lambda name: name)
    studio_mcp._prime_numeric_runtime()
    assert loaded == ["numpy"]


def test_copied_echarts_has_license_and_unchanged_bytes():
    folder = Path(nexus.__file__).resolve().parent/"web/vendor"
    meta = json.loads((folder/"echarts-origin.json").read_text(encoding="utf-8"))
    for name, digest in meta["files"].items():
        assert sha256((folder/name).read_bytes()).hexdigest() == digest


@pytest.mark.parametrize("diagram", ["architecture", "benchmarks", "taxi", "engine"])
def test_each_diagram_has_a_mobile_layout(diagram):
    for version in ("-en", "-mobile-en"):
        name = f"docs/figures/{diagram}{version}.svg"
        node = ET.parse(ROOT/name).getroot()
        assert len(node.findall(".//{*}text")) >= 10
        assert not node.findall(".//{*}script")
        w, h = (int(node.get(k)) for k in ("width","height"))
        assert (w < h) == ("mobile" in version)
        for page in ("README.md", "README.zh-CN.md"):
            assert name in (ROOT / page).read_text(encoding="utf8")
