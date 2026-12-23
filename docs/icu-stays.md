# Lab records by unit stay · 入科首日检验归属

[中文报告 · 第 9 页](../Report/VERA-DATA-Research-20261223-zh.pdf#page=9) · [English paper · p. 10](../Report/VERA-DATA-Research-20261223.pdf#page=10) · [Source](../examples/icu_stays.py) · [Aggregate receipt](icu-stays.json) · [Figure 7](../Report/paper/fig/icu-stays.svg)

在 2,508 次可评价的入住中，2,284 次在入科后 24 小时内、且出科前有采样记录，占 91.07%。这是公开样本在指定口径下的记录覆盖率，不能用来评价医疗质量。按整次住院共享记录会多计 101 次，忽略提前出科会多计 59 次。这两项对照有 30 次重叠。左图为口径示意，右图为实测汇总。该实验与原规模验证使用同一批检验记录，不增加基准数量或已处理数据规模。

## Reproduce

Obtain the two unmodified public files [patient.csv.gz](https://physionet.org/files/eicu-crd-demo/2.0.1/patient.csv.gz) and [lab.csv.gz](https://physionet.org/files/eicu-crd-demo/2.0.1/lab.csv.gz) in one directory under the [PhysioNet release terms](https://physionet.org/content/eicu-crd-demo/2.0.1/). The script checks the [published compressed-file hashes](https://physionet.org/files/eicu-crd-demo/2.0.1/SHA256SUMS.txt) before processing and again before returning. The sample is not bundled. Use only the specified release. Run from the source root in a fresh Python 3.11+ environment. Replace DIR with the directory holding the two files.

```bash
python -m pip install ".[taxi]"
python -m examples.icu_stays DIR
```

The existing `taxi` extra supplies PyArrow for the public-file examples. An offline arithmetic check from the included counts requires only the Python standard library.

```bash
python Report/paper/recalculate.py
```

## Contract

One observation is **one unit stay**. The [patient table](https://eicu.mit.edu/eicutables/patient/) identifies the stay by `patientunitstayid` and the encompassing hospital admission by `patienthealthsystemstayid`. The [lab table](https://eicu.mit.edu/eicutables/lab/) records collection time in `labresultoffset` minutes from entry to that unit. Result revision time is not used. For this research question, draws qualify when `0 <= labresultoffset < min(1440, unitdischargeoffset)` and the stay identifier agrees. This is a study definition, not a clinical standard.

- Keep 2,508 stays with a positive recorded duration, representing 2,174 admissions. Set aside the 12 zero-duration stays for review. Retain 69 eligible stays without any laboratory rows.
- Of 434,660 laboratory rows, set aside 307 associated with zero-duration stays. Among the remainder, 97,368 precede unit entry, 238,224 are at or after 24 hours and 3,831 are at or beyond exit but before 24 hours. The remaining 94,930 qualify. Several rows can describe the same stay.
- All three rules start from the same roster. Mark a stay once if it has any qualifying row. The admission control shares a flag across eligible stays in the same admission after applying the correct window to each stay. The time control uses the correct stay but drops the exit cutoff.

| Rule | Flagged / eligible | Share | Extra flags |
|---|---:|---:|---:|
| Stay and exit cutoff | 2,284 / 2,508 | 91.07% | 0 |
| Ignore early exit | 2,343 / 2,508 | 93.42% | 59 |
| Share across the admission | 2,385 / 2,508 | 95.10% | 101 |

## Evidence boundary

The ordinary Nexus API joins five projected identifiers and offsets under a fixed plan. It uses four temporary test identities and an in-process client. Only the joined projection is approved. An authorized local reader computes stay counts with DuckDB and no external file access. A separate Python CSV reader reconstructs all lab assignments and all three counts for each eligible stay. The script checks all 2,173,300 joined cells, the lineage row count, both file digests and frozen replay. No names, test values or diagnoses are in the output projection. The temporary projection and local API state are removed when the run ends. Only aggregate JSON is emitted.

The fixed contract does not test autonomous clinical reasoning or a hospital deployment. There are no model calls. Missing lab records may reflect how data were extracted. They do not establish that a test was omitted.

## Attribution

Contains information from [eICU Collaborative Research Database Demo v2.0.1](https://doi.org/10.13026/4mxk-na84), A. Johnson, T. Pollard, O. Badawi and J. Raffa, PhysioNet, 2021, available under the [Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/). See also [Pollard et al., Scientific Data, 2018](https://doi.org/10.1038/sdata.2018.178) and [Pollard et al., Nature Health, 2026](https://doi.org/10.1038/s44360-026-00096-z). The exclusions, time window, alternative aggregations and validation are VERA-DATA analyses.
