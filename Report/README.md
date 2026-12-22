# VERA-DATA research report

**Data Governance and Verifiable Dataset Construction**<br>
Bin Wu · VERA AI · 22 December 2026

[English PDF](VERA-DATA-v0.10.0.pdf) · [中文 PDF](VERA-DATA-v0.10.0-zh.pdf) · [Source](tex) · [Scoring units and code](../docs/evaluation.md)

| Pages | Question |
|---|---|
| 1–5 | A candidate join covers every inspection. How can it still identify the wrong factory? |
| 6–9 | What changes when we rank sources, restrict cleaning, choose a value and update a graph? |
| 10–13 | Which comparisons change with price, the task mix or the definition of success? |
| 14–16 | Can a confirmed definition survive a new batch? What breaks when the sources are unfamiliar? |
| 17–19 | Which four studies have limited coverage, and what are the remaining limitations? |
| 20–21 | Which operations are available to users? How do request budgets and scoring rules affect interpretation? |

The two editions share the English figure set, numerical comparisons and references. The technical report covers multiple research versions. The downloads for this release supply code for the product, arithmetic for eight study contrasts and two independently checked workflows. The paper is a project technical report. It has no claim of peer review.

## Build both editions

Use a full TeX Live installation with XeLaTeX, TikZ, `xeCJK`, `unicode-math`, Fandol, Fira Sans, TeX Gyre Pagella and Inconsolata. [common.tex](tex/common.tex) lists the font files and LaTeX packages. The sources require no shell escape or external plotting tool. At the root of a clean source checkout, create a new directory and compile each edition twice. Output is kept separate from the published PDFs.

```bash
cd Report/tex
mkdir preview
xelatex -no-shell-escape -halt-on-error -interaction=nonstopmode -output-directory=preview paper-en.tex
xelatex -no-shell-escape -halt-on-error -interaction=nonstopmode -output-directory=preview paper-en.tex
xelatex -no-shell-escape -halt-on-error -interaction=nonstopmode -output-directory=preview paper-zh.tex
xelatex -no-shell-escape -halt-on-error -interaction=nonstopmode -output-directory=preview paper-zh.tex
```

Check `preview/paper-en.pdf` and `preview/paper-zh.pdf`. Each published edition contains 21 A4 pages. Tool versions, font metrics and PDF metadata can affect build output. Compare the release hashes with downloaded files only. The report's vector figures live in [tex/fig](tex/fig). The responsive README drawings have their own [generator](../tools/figures.py).
