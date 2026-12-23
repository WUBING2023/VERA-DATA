"""Compare rendered Table 1 and its reference identities with the checked results."""
from argparse import ArgumentParser
import csv
from decimal import Decimal
from io import StringIO
from pathlib import Path
import re
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from website.export import report_csv

REFERENCE = {
    "DataAgentBench": "DataGallery + SL", "BIRD": "RS", "MaDI-Bench": "Claude Code P4",
    "AutoDCWorkflow": "Gemma 2 27B", "KGI-Bench": "RDF_llm", "LakeBench": "DeepJoin",
    "ELT-Bench": "OpenHands SDK", "DataPrep-Bench": "DAS",
}


def check_table(text, records):
    lines = [" ".join(x.split()) for x in text.splitlines()]
    order = []
    for record in records:
        name = record["benchmark"]
        label = {"BIRD": "BIRD-SQL", "ELT-Bench": "ELT-Bench++"}.get(name, name)
        correct = [Decimal(record[k]) for k in ("nexus", "comparator")]
        matches = []
        for i, line in enumerate(lines):
            if not line.startswith(label+" "):
                continue
            values = [Decimal(x) for x in re.findall(r"[0-9]*\.[0-9]+", line)]
            if values == correct and REFERENCE[name] in line:
                matches.append(i)
        if len(matches) != 1:
            raise ValueError(f"Check the PDF table for {name}: expected one row {correct} / {REFERENCE[name]}")
        order.extend(matches)
    if len(order) != 8 or order != sorted(order) or order[-1]-order[0] > 16:
        raise ValueError("The comparison rows are incomplete or out of order")


def run(rebuilt):
    tool = shutil.which("pdftotext")
    if not tool:
        raise SystemExit("Install pdftotext to verify the rendered documents.")
    source = report_csv()
    if source != (ROOT/"docs/report-results.csv").read_text(encoding="utf-8"):
        raise ValueError("Stale research CSV")
    rows = list(csv.DictReader(StringIO(source)))
    for lang, suffix in (("en",""), ("zh","-zh")):
        file = HERE/"build"/("paper-"+lang+".pdf") if rebuilt else (
            HERE.parent/("VERA-DATA-Research-20261223"+suffix+".pdf"))
        text = subprocess.check_output([tool, "-layout", "-enc", "UTF-8", str(file), "-"]).decode("utf-8")
        check_table(text, rows)
        for key in ("R19.34", "R47", "25,979", "31.58", "7,693", "1,054", "8,893,872"):
            if key not in text:
                raise ValueError(f"Missing rendered evidence {key} in {lang}")
        pages = [x for x in text.split("\f") if "examples.icu_stays" in x]
        if len(pages) != 1:
            raise ValueError("The hospital application must occupy one identifiable page")
        from recalculate import icu, read
        d = icu(read(ROOT/"docs/icu-stays.json"))
        values = [f"{d[k]:,}" for k in ("eligible", "stays_with_record", "pooled_stays",
                  "without_exit_stays", "lab_rows", "in_window_rows", "checked_cells")]
        values.extend(f"{n:,}" for n in d["excluded_rows"].values())
        values.extend(f"{v:.2f}%" for v in d["percent"])
        if not all(s in pages[0] for s in values):
            raise ValueError(f"Missing unit-stay counts or percentages in {lang}")
        print(lang, "8 studies, 16 values, 8 references and eICU application verified from the PDF")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--rebuilt", action="store_true", help="check the build directory")
    run(parser.parse_args().rebuilt)
