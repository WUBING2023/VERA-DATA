"""Verify the two pinned public cohorts without downloading or grading answers.

Usage: python tools/verify_boards.py --dab leaderboards.json --bird index.html
Only this optional extraction step needs beautifulsoup4. The distributed
standings command works offline with the Python standard library.
"""
from argparse import ArgumentParser
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "vera_data" / "standings.json"
DAB_COMMIT = "01567f48bfcefa108e0596b3de50bccfc6ad6d26"
BIRD_COMMIT = "cf3940c20efda096cef48ad8887f118b81ac3a29"
SOURCES = {
    "dab": {
        "url": f"https://raw.githubusercontent.com/ucbepic/DataAgentBench/{DAB_COMMIT}/docs/data/leaderboards.json",
        "sha256": "5244e286e950607811843f358d90ec1774bc9920c6b9098a80c5626809185baa",
    },
    "bird": {
        "url": f"https://raw.githubusercontent.com/bird-bench/bird-bench.github.io/{BIRD_COMMIT}/index.html",
        "sha256": "177f286a1bbabb815c809c7001c012b839a4559aaf5b6d5de655cb783a6e1f3d",
    },
}


def points(number, factor):
    exact = Decimal(str(number)) * factor
    if not 0 <= exact <= 10000 or int(exact) != exact:
        raise ValueError(f"Unexpected precision or score: {number!r}")
    return int(exact)


def extract_dab(text):
    data = json.loads(text, parse_float=Decimal)
    rows, cited = [], {}
    for ix, r in enumerate(data["overallLeaderboard"], 1):
        group = r["promptGroup"]
        if group not in ("general-purpose", "benchmark-informed") or r["rank"] != ix:
            raise ValueError("Unrecognised method or display order")
        rows.append([ix, points(r["passAt1"], 10000), group == "benchmark-informed"])
        if ix in {1, 2, 3, 9, 11, 14, 21}:
            cited[str(ix)] = dict(agent=r["agent"], pr=int(r["prUrl"].rsplit("/", 1)[-1]))
    return {"updated": data["updatedAt"], "cited": cited, "fields": ["row", "pass_at_1_bp", "benchmark_informed"], "rows": rows}


def extract_bird(text):
    from bs4 import BeautifulSoup

    page = BeautifulSoup(text, "html.parser")
    # The overall table precedes other tables with reused IDs. In particular
    # neither Mini-Dev nor the single-model table belongs in this cohort.
    group = page.find("table", id="ex-table")
    rows, cited, all_dev, test_top = [], {}, [], []
    for ix, tr in enumerate(group.find_all("tr"), 1):
        c = tr.find_all("td")
        if len(c) != 7:
            continue
        name = " ".join(c[1].stripped_strings)
        # Count every numeric Dev entry once for a separate sensitivity check,
        # including one entry explicitly marked Dev24. No mixed-version rank.
        dev_text = " ".join(c[5].stripped_strings)
        if dev_text not in ("", "-", "--"):
            match = re.fullmatch(r"(?:New Dev )?(\d+\.\d+)(?: Dev24, not held out)?", dev_text)
            if match is None:
                raise ValueError(f"Review score format for Dev row {ix}")
            all_dev.append([ix, points(match[1], 100)])
        if ix in {3, 4, 5}:
            test_top.append([ix, name.split()[0], points(c[6].get_text(strip=True), 100)])
        tag = c[5].select_one(".new-dev-badge")
        if tag is None or tag.get("data-tooltip") != "Evaluated on BIRD Dev 20251106":
            continue
        # Retain row numbers and Test scores to identify otherwise anonymous
        # entries. The latter are never used to compare a local Dev result.
        numeric = [points(re.fullmatch(r"(?:New Dev )?(\d+\.\d+)", " ".join(v.stripped_strings))[1], 100)
                   for v in c[5:7]]
        rows.append([ix, *numeric])
        cited[str(ix)] = name
    if max(all_dev, key=lambda v: v[1]) != [16, 8409]:
        raise ValueError("Review unversioned Dev leader")
    leader = group.find_all("tr")[15].find_all("td")[1]
    cited["16"] = " ".join(leader.stripped_strings)
    return {"dev": "20251106", "cited": cited, "mixed_version_dev": all_dev, "test_top": test_top,
            "fields": ["html_row", "dev_ex_bp", "test_ex_bp"], "rows": rows}


def extract(dab, bird):
    results = {}
    for name, p, parse in (("dab", dab, extract_dab), ("bird", bird, extract_bird)):
        raw = Path(p).read_bytes()
        if sha256(raw).hexdigest() != SOURCES[name]["sha256"]:
            raise ValueError(f"{name}: expected pinned file, check raw URL and line endings")
        results[name] = {**SOURCES[name], **parse(raw.decode("utf-8"))}
    return results


def main():
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("--dab", required=True)
    cli.add_argument("--bird", required=True)
    opts = cli.parse_args()
    actual = extract(opts.dab, opts.bird)
    if actual != json.loads(BOARD.read_text(encoding="utf-8"))["public"]:
        raise SystemExit("Public records do not agree with the distributed snapshot")
    for name, board in actual.items():
        print(name, len(board["rows"]), "records verified", board["sha256"])


if __name__ == "__main__":
    main()
