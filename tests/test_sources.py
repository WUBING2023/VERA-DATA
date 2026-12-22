from pathlib import Path

import polars as pl

from nexus.contracts import Source
from nexus.sources import profile, read_source


def native(id: str, connector: str, file: Path):
    return read_source(Source(id=id, connector=connector, location=str(file)))


def test_delimited_sources_keep_leading_zeros(tmp_path):
    comma = tmp_path / "records.csv"
    comma.write_text("site,code\n0001,C01\n0002,C02\n", encoding="utf-8")
    tab = tmp_path / "records.tsv"
    tab.write_text("site\tcode\n0001\tC01\n0002\tC02\n", encoding="utf-8")
    for connector, file in (("csv", comma), ("tsv", tab)):
        snapshot = native("source", connector, file)
        assert snapshot.records[0]["data"]["site"] == "0001"
        assert snapshot.fields["site"].semantic is None
        assert profile(snapshot)["fields"]["site"]["distinct"] == 2


def test_nested_ndjson_and_typed_parquet(tmp_path):
    lines = tmp_path / "observations.jsonl"
    lines.write_text('{"stage":{"status":"shipped"},"ok":true}\n{"stage":{"status":"pending"},"count":3}\n',
                     encoding="utf-8")
    snapshot = native("events", "ndjson", lines)
    assert snapshot.fields["stage__status"].path == ("stage", "status")
    assert snapshot.fields["ok"].type == "boolean"
    assert snapshot.fields["count"].type == "integer"
    assert profile(snapshot)["fields"]["count"]["missing_or_wrong_type"] == 1
    file = tmp_path / "units.parquet"
    pl.DataFrame({"id": ["C01", "C02"], "ratio": [0.5, 0.6]}).write_parquet(file)
    assert native("units", "parquet", file).fields["ratio"].type == "number"
