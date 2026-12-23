"""Local checks for a usable, bilingual source release."""
from html import unescape
from pathlib import Path
import re
from urllib.parse import unquote
import pytest

from tools.check_downloads import manifest


ROOT = Path(__file__).resolve().parents[1]


def test_markdown_links_and_section_targets():
    files = [*ROOT.glob("*.md"), *(ROOT/"docs").rglob("*.md"), ROOT/"Report/README.md"]
    for file in files:
        body = file.read_text(encoding="utf-8-sig")
        links = re.findall(r'(?:href|src|srcset)="([^"]+)"|\]\(([^)]+)\)', body)
        for pair in links:
            ref = unquote(unescape("".join(pair)))
            if ref.startswith("https://"):
                continue
            name, _, anchor = ref.partition("#")
            target = (file.parent/name).resolve() if name else file
            assert target.is_relative_to(ROOT) and target.exists(), (file, ref)
            at = ROOT
            for part in target.relative_to(ROOT).parts:
                assert part in {p.name for p in at.iterdir()}, (file, ref, part)
                at = at/part
            if anchor:
                headings = [re.sub(r"[^\w -]", "", t.lstrip("# ").lower()).replace(" ", "-")
                            for t in target.read_text(encoding="utf-8-sig").splitlines()
                            if t.startswith("#")]
                assert anchor in headings, (file, ref)


@pytest.mark.parametrize("bad", ["../file", r"root\file", "C:archive", "/file", "..", ".", "a b"])
def test_unsafe_manifest_entry_is_rejected(bad):
    with pytest.raises(ValueError):
        manifest(b"0"*64 + b"  " + bad.encode())


def test_checksum_list_has_one_digest_per_asset():
    line = b"1"*64 + b"  product-0.10.0.zip\n"
    assert manifest(line) == {"product-0.10.0.zip": "1"*64}
    with pytest.raises(ValueError):
        manifest(line+line)


def test_public_csv_matches_reported_comparisons():
    import csv
    from vera_data import scores

    with (ROOT / "docs/benchmark-results.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    comparisons = scores.run()["comparisons"]
    assert sorted(row["benchmark"] for row in rows) == sorted(comparisons)
    for row in rows:
        result = comparisons[row["benchmark"]]
        for key in ("metric", "unit", "reference"):
            assert row[key] == result[key]
        decimals = 4 if result["unit"] == "r" else 2
        for key in ("nexus", "comparator", "difference"):
            assert row[key] == f"{result[key]:.{decimals}f}"
        assert (ROOT / "src/nexus/bench" / (row["operation"] + ".py")).is_file()
