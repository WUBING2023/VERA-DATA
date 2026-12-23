# VERA-DATA research report

**Semantic Verification and Traceable Delivery in Data Integration**<br>
Bin Wu · VERA AI · 23 December 2026

[English PDF](VERA-DATA-Research-20261223.pdf) · [中文 PDF](VERA-DATA-Research-20261223-zh.pdf) · [LaTeX](paper) · [Architecture](../docs/figures/engine-en.svg) · [Evidence](../docs/standings.md) · [Report CSV](../docs/report-results.csv)

The report studies which data integration errors remain detectable after aggregation. It connects a quantitative test of reversed field roles on 5,972,150 public taxi records and 25,979 matches to a unit-stay audit of 434,660 eICU lab records, eight specialist studies and a separate set of workflow checks. The two editions share tables and figures. The study is a technical report, with no claim of peer review, official leaderboard acceptance or a new benchmark submission.

| What to inspect | English pages | 中文页码 |
|---|---:|---:|
| Research question, system and role tests | 1–4 | 1–4 |
| Score definitions, public context, DAB and BIRD | 4–7 | 4–6 |
| LakeBench, AutoDCWorkflow, MaDI and KGI | 7–8 | 6–7 |
| ELT, DataPrep, workflow delivery and limitations | 8–9 | 7–8 |
| [Hospital application: assigning laboratory records to unit stays](../docs/icu-stays.md) | 10 | 9 |
| Paired results, original submissions, budgets and four incomplete studies | 11–12 | 10 |
| References | 12 | 11 |

## Verify the arithmetic

Use Python 3.11+ from the source tree accompanying this report. No model, credentials or network are used. The audit consumes per-task counts, aggregated decisions and identified prior runs. It does not reconstruct hidden answers or run third-party agents.

```bash
python -m vera_data standings
python Report/paper/recalculate.py
python Report/paper/paired_tables.py --check
python -m website.export --check
```

[Public score verification](../docs/standings.md) records the pinned external sources. [Role reversal](../docs/taxi.md) gives input hashes, a small standalone example and a full run using the public raw files. [Fixture rounds](../docs/role-context.md) gives the second source, controls and independently checked counts. [Hospital records](../docs/icu-stays.md) explains how to verify the join, compare three definitions on the same 2,508 stays and rerun from the two public eICU Demo files. [Archive notes](paper/README.md) specify which parts can be checked without private records.

## Build the PDFs

The checked-in vector plots suffice for typesetting. With a full TeX Live installation, use XeLaTeX, Libertinus, Inconsolata, Lato, Fandol and xeCJK. From the repository root run the following command. It writes only to a new build directory in the source tree and exits on an unresolved citation, missing glyph or layout overflow. The check uses Python's standard library.

```bash
python Report/paper/build.py
```

The resulting `Report/paper/build/paper-en.pdf` and `paper-zh.pdf` are rebuilds. The released PDFs above have their own hashes. Check equations, captions and values when fonts or TeX versions differ. Rebuild the SVGs with `python tools/figures.py`. To recreate the vector PDF figures too, use `python Report/paper/figures.py --pdf` in an environment with ReportLab, svglib and the Lato fonts visible through TeX.

To verify that the two final PDFs actually display the expected reference names and 16 scores, install `pdftotext` (Poppler or TeX Live) and run `python Report/paper/check_pdfs.py`. Use `--rebuilt` after typesetting. The script reads the PDF text as laid out. It catches a shifted label, a reversed comparison and a stale CSV independently of the LaTeX tables.

## Prior edition

The [22 December release paper](VERA-DATA-v0.10.0.pdf), [中文发行版](VERA-DATA-v0.10.0-zh.pdf), [source](tex) and [original comparison CSV](../docs/benchmark-results.csv) remain available. The new report identifies the highest versioned public references for DAB and BIRD and keeps those separate from the earlier request-limited ports. It adds a two-month role diagnostic, a second-source test with a group-size control, and a comparison with each dataset left out in turn. It does not change the original run records or the v0.10.0 release.
