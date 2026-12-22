"""Registration and tool selection with no predefined task graph."""
from dataclasses import replace

import pytest

from nexus.harness.__main__ import example, grants
from nexus.harness.agent import registry
from nexus.harness.methods import default_methods
from nexus.harness.workspace import Workspace


CATALOG = {m.name: m for m in default_methods()}


def test_all_track_adapters_are_available_without_a_goal_menu():
    assert {m.origin for m in CATALOG.values()} >= {
        "LakeBench", "MaDI-Bench", "KGI-Bench", "DataGovBench", "AutoDCWorkflow", "DataPrep",
        "DataAgentBench", "BIRD", "Spider 2.0", "ELT", "data-eng-bench", "TPC-DI",
    }


def test_plugin_method_registration_requires_no_router():
    reader = replace(CATALOG["profile_table"], name="inspect", origin="extension")
    ws = Workspace({"orders": example()[0]}, grants()["scope"], {}, 1, [reader])
    tools = {t.name: t for t in registry(ws)}
    assert set(tools) == {"inspect", "finish", "review"}
    tools["inspect"].invoke({"inputs": ["orders"]})
    tools["finish"].invoke({"inputs": ["out1"]})
    assert ws.terminal.value["site"]["distinct"] == 2


@pytest.mark.parametrize("name", ["review", "finish", "not allowed", "profile_table"])
def test_shadowing_control_tools_and_duplicate_registration_denied(name):
    reader = CATALOG["profile_table"]
    with pytest.raises(ValueError):
        Workspace({"orders": example()[0]}, grants()["scope"], {}, 2,
                  [reader, replace(reader, name=name)])
