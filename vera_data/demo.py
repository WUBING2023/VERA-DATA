"""Run the ordinary local route on generated records and audit its answer."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import csv
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

QUESTION = "东院区的门诊登记中，检验记录和随访登记两者都有、两者都没有的各有多少？"


def _fingerprints(folder):
    return {f.name: sha256(f.read_bytes()).hexdigest() for f in folder.iterdir() if f.is_file()}


def reference(folder: Path):
    """An independent visit-key count. No use of the planner or its proposed joins."""
    with (folder / "院区目录.csv").open(encoding="utf-8-sig", newline="") as stream:
        sites = [r["campus_key"] for r in csv.DictReader(stream) if r["site_name"] == "东院区"]
    if len(sites) != 1:
        raise ValueError("East campus is ambiguous or missing")
    uri = (folder / "门诊业务.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        visits = {r[0] for r in db.execute("SELECT visit_id FROM visits WHERE site_code=?", sites)}
    with (folder / "检验记录.csv").open(encoding="utf-8-sig", newline="") as stream:
        labs = Counter(r["ref"] for r in csv.DictReader(stream) if r["ref"] in visits)
    with (folder / "随访登记.ndjson").open(encoding="utf8") as stream:
        follow = Counter(k for k in (json.loads(line)["encounter"] for line in stream) if k in visits)
    return dict(documents=len(visits), with_first=len(labs), with_second=len(follow),
                with_both=len(labs.keys() & follow.keys()), with_neither=len(visits - labs.keys() - follow.keys()),
                first_rows=labs.total(), second_rows=follow.total())


def run():
    from nexus.studio.catalog import open_local
    from nexus.studio.example import create
    from nexus.studio.session import Session

    with TemporaryDirectory(prefix="vera-example-") as workspace:
        folder = Path(workspace) / "synthetic"
        spec = create(folder)
        before = _fingerprints(folder)
        session = Session(open_local(spec, preview=1, title="门诊运营"))
        snapshot = session.info()["snapshot"]
        result = session.ask(QUESTION, snapshot)
        if result["status"] != "candidate" or result["total_rows"] != 1:
            raise RuntimeError("No single verified result was returned")
        actual = dict(zip(result["columns"], map(int, result["rows"][0]), strict=True))
        if (actual != reference(folder) or result["snapshot"] != snapshot
                or set(result["inputs"]) != {"campuses", "visits", "labs", "followups"}
                or result["source_writes"] or result["model_calls"] or result["published"]
                or result["truncated"] or _fingerprints(folder) != before):
            raise RuntimeError("Source, scope or output check failed")
        return dict(synthetic=True, question=QUESTION, answer=actual,
                    all_cells_match=True, sources_unchanged=True, **{
                        k: result[k] for k in ("inputs", "status", "snapshot", "verification",
                                               "engine", "model_calls", "source_writes", "published")})


def show(data):
    a = data["answer"]
    print("Synthetic records | East campus | one count per visit")
    print(f"{a['documents']} visits: {a['with_both']} with both a lab record and a follow-up, "
          f"{a['with_neither']} with neither.")
    print(f"{a['with_first'] - a['with_both']} lab only, {a['with_second'] - a['with_both']} follow-up only.")
    print(f"{a['first_rows']} lab rows and {a['second_rows']} follow-up rows checked.")
    print("Independent check: 7/7 cells match. No model calls, source changes or publication.")
