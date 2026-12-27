<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> &nbsp;|&nbsp; <a href="https://github.com/WUBING2023/VERA-DATA/releases/tag/v0.10.0">Download</a>
</p>

<p align="center">
  <img src="docs/figures/vera-data.png" width="100%" alt="VERA-DATA — Building trusted datasets">
</p>

<p align="center">
  <strong>VERA-DATA v0.10.0</strong> turns records from different systems into a dataset you can trace and check.<br>
  <strong>8 operations</strong> · Workspace · Python · MCP
</p>

<p align="center">
  <a href="Report/VERA-DATA-v0.10.0.pdf"><strong>Report</strong></a> · <a href="#quick-start">Quick&nbsp;start</a> · <a href="src/nexus">Code</a> · <a href="#benchmark-comparisons">Results</a>
</p>

<h2 align="center">How VERA-DATA works</h2>

A delivery appears in three systems. Purchasing identifies the supplier, the receiving desk records a site, and inspection refers to a shipment. Which factory should get the defect count?

**Nexus**, the engine in VERA-DATA, looks for records that can be linked, checks where the proposed links disagree and keeps the source of each decision. If the records support more than one business definition, the owner can clarify which one applies. A local result stays a preview until a separate release decision binds it to a recipient, purpose and version.

<p align="center">
  <a href="docs/figures/engine-en.svg">
    <picture>
      <source media="(max-width: 760px)" srcset="docs/figures/engine-mobile-en.svg">
      <img src="docs/figures/engine-en.svg" width="100%" alt="A request and an authorized snapshot select from eight operations. Ambiguous definitions can go to review. Checked data require approval before release. Confirmed definitions can be reused within scope.">
    </picture>
  </a>
</p>

[Eight operations and their benchmarks](docs/engine.md#eight-operations) · [Engine and operating modes](docs/engine.md) · [Routing](src/nexus/algorithms/routing.py) · [Execution](src/nexus/harness/ordinary.py) · [Approval API](src/nexus/api.py)

<h2 align="center">A correct join can still reverse a journey</h2>

New York City's yellow taxi data use the same lookup for pickup and drop-off. Swap those two fields and **every zone ID still resolves**. Yet 2,803,858 of the 2,964,624 trips in the January 2024 file would have the wrong pair of names. Even the direction of the busiest cross-borough flow would change.

<p align="center">
  <a href="docs/figures/taxi-en.svg">
    <picture>
      <source media="(max-width: 760px)" srcset="docs/figures/taxi-mobile-en.svg">
      <img src="docs/figures/taxi-en.svg" width="100%" alt="NYC TLC, January 2024. 150,203 trips went from Queens to Manhattan and 76,535 in the other direction. A role swap retains full key coverage but only 5.42% of the pairs of zone names.">
    </picture>
  </a>
</p>

We used the published field definitions, a fixed plan and four local test identities. A separate reader checked the trip number and both zone names on every row. **All 8,893,872 values agreed.** The API denied early access, self-approval, a different recipient and a different purpose. This tests execution and access control with known roles. The role swap is a counterfactual computed from those rows.

[Run the case](docs/taxi.md) · [Python example](examples/nyc_taxi.py) · [Aggregate results](docs/taxi-result.json)

## Quick start

**Windows x64** · [Download the portable zip](https://github.com/WUBING2023/VERA-DATA/releases/download/v0.10.0/VERA-DATA-0.10.0-windows-x64.zip), [verify its checksum](docs/reproduction.md#check-a-download) and extract the entire folder. In PowerShell, open the extracted `Nexus` directory and run `.\VERA-DATA.cmd demo`. Double-click `Nexus.exe` for the Chinese-language workspace. It starts with synthetic data and needs no account, API key or separate Python installation.

**Python 3.11+** · Extract the [source zip](https://github.com/WUBING2023/VERA-DATA/releases/download/v0.10.0/VERA-DATA-v0.10.0-source.zip) or clone this repository. Start a terminal in the source root. Use a fresh virtual environment for the installation.

```bash
python -m vera_data scores
python -m pip install .
python -m vera_data demo
```

The first command only uses the Python standard library. The last command creates a temporary SQLite database, CSV files and a follow-up log, then answers one question without a model. **Of 282 visits at East campus, 91 had both a lab record and a follow-up. 50 had neither.**

<p align="center">
  <a href="docs/figures/architecture-en.svg">
    <picture>
      <source media="(max-width: 760px)" srcset="docs/figures/architecture-mobile-en.svg">
      <img src="docs/figures/architecture-en.svg" width="100%" alt="Synthetic example. Two lab records and two follow-ups for visit V000016 still count as one visit. 91 visits have both, 85 have only labs, 56 have only follow-ups and 50 have neither.">
    </picture>
  </a>
</p>

A visit can have several tests and calls. Grouping each source by visit first prevents double counting. The example independently checks all seven cells and verifies that the source files are unchanged.

```bash
nexus-local open
```

[Use your own files](docs/quickstart.md) · [Connect a local agent](docs/agent.md) · [Try all eight operations](examples/operations.py) · [Python interfaces](docs/engine.md#interfaces)

## BIRD Dev 1106 update

On 1,534 public development questions, reviewing stored candidates with a selector previously fitted on other Dev databases reached **73.14%** (1,122 correct). Reviewing up to nine drafts without that selector reached **70.99%**. Replaying recorded model responses from the questions reached **69.62%**. None is a hidden Test score.

Run `python -m vera_data scores` from this checkout to check the counts. [See the three runs, their inputs and the handoff guide](docs/bird-dev1106.md). The original request-matched comparison below is unchanged.

## Benchmark comparisons

[Download the eight comparisons as CSV](docs/benchmark-results.csv) · [Study scope and submission rules](docs/evaluation.md#reporting-and-submissions)

Each column compares one research build of Nexus with its named reference. Scores come from different experiments. Some use published tables or a paper value, others use local ports. Select a benchmark in the [technical report](Report/VERA-DATA-v0.10.0.pdf) for the method, evaluation scope and counterexamples.

<p align="center">
  <a href="docs/figures/benchmarks-en.svg">
    <picture>
      <source media="(max-width: 760px)" srcset="docs/figures/benchmarks-mobile-en.svg">
      <img src="docs/figures/benchmarks-en.svg" width="100%" alt="Eight comparisons. Nexus leads the indicated reference numerically in seven columns. In BIRD, Nexus scores 62.78% versus 66.36% for a two-template CHESS port. The final column is correlation.">
    </picture>
  </a>
</p>

- **Finding and integrating data.** In LakeBench the top ten suggestions gained 711 relevant positions. In MaDI, the 5.23-point advantage over the rescored P4 tables shrank to 0.15 points when the same value selector used the authors' clusters.
- **Cleaning and updating.** Restricting edits preserved a net 7,693 additional correct values at the same cleaning answer F1. KGI's 93.92% applies to RDF. The separate text-only run reached 16.12%.
- **Answering questions.** The DataAgentBench comparison allowed one DeepSeek Flash request per attempt on each side. The CHESS port on BIRD answered 55 more questions correctly than Nexus.
- **Building and choosing data.** Eleven more ELT tables passed, but both methods completed 22 of 100 pipelines. DataPrep reports the average of nine correlations. The reference uses local features.

The offline score command recalculates the eight reported contrasts from [counts and summary statistics](vera_data/evidence.json). It does not repeat the original model runs. These are research measurements across builds, with development on public tasks. They carry no claim of official ranking or accuracy for this release on a new organization.

[All twelve studies and comparators](docs/evaluation.md) · [Recalculation code](vera_data/scores.py) · [Benchmark adapters](src/nexus/bench) · [DAB and BIRD submission limits](docs/evaluation.md#before-using-a-historical-result) · [Methods and limitations](Report/VERA-DATA-v0.10.0.pdf)

## Reproducibility

- [Install and test the package](docs/reproduction.md). The source contains the runtime, tests, independent checks, synthetic examples, figure generators and report sources. External datasets, private traces and model credentials are excluded.
- [Read the report in English](Report/VERA-DATA-v0.10.0.pdf) or [简体中文](Report/VERA-DATA-v0.10.0-zh.pdf). [Build the PDFs](Report/README.md) with XeLaTeX.
- [Release notes](CHANGELOG.md) · [SHA-256 checksums](https://github.com/WUBING2023/VERA-DATA/releases/download/v0.10.0/SHA256SUMS) · [Security](SECURITY.md)
- [Contributing](CONTRIBUTING.md) · [Report a bug](https://github.com/WUBING2023/VERA-DATA/issues)

## License and citation

Copyright © 2026 Bin Wu · VERA AI

[MIT + NO CLAUDE, v1.0](LICENSE) is a source-available license with an exclusion for Anthropic and related parties in section 2. Third-party components retain their own terms. See [NOTICE.md](NOTICE.md) and [CITATION.cff](CITATION.cff). Record the version and exact revision you ran.
