"""Recover diagram inputs from the same synthetic dataset as 'vera-data demo'."""
from collections import Counter
from contextlib import closing
import csv
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from nexus.studio.example import create
from vera_data.demo import reference, run


def measure():
    actual = run()
    with TemporaryDirectory(prefix="vera-audit-") as folder:
        home = Path(folder) / "workspace"
        create(home)
        if actual["answer"] != reference(home):
            raise RuntimeError("Two regenerations disagree")
        with closing(sqlite3.connect((home / "门诊业务.sqlite").as_uri()+"?mode=ro", uri=True)) as db:
            visits = list(db.execute("SELECT visit_id, site_code FROM visits ORDER BY visit_id"))
        with (home / "检验记录.csv").open(encoding="utf-8-sig", newline="") as stream:
            labs = Counter(r["ref"] for r in csv.DictReader(stream))
        with (home / "随访登记.ndjson").open(encoding="utf8") as stream:
            follow = Counter(json.loads(s)["encounter"] for s in stream)
        sample = [[key, labs[key], follow[key]] for key, site in visits if site == "C01"][:8]
        return dict(synthetic=True, visits=len(visits), labs=labs.total(), followups=follow.total(),
                    first_eight_east=sample, east=actual["answer"], cells_checked=len(actual["answer"]))


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
