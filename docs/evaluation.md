# What the reported scores measure

[Home](../README.md) · [English technical report](../Report/VERA-DATA-Research-20261223.pdf) · [中文技术报告](../Report/VERA-DATA-Research-20261223-zh.pdf) · [Run the checks](reproduction.md)

**23 December research revision.** See the [public reference guide](standings.md) for the full DAB and BIRD score context, [original release report](../Report/VERA-DATA-v0.10.0.pdf) and [report CSV](report-results.csv). The table below preserves the 22 December experiments, including one-call DAB and the older paired BIRD database. For BIRD, the frozen raw-generation experiment, the original shared value processing and the final selector answer three different questions.

In the LakeBench study an analyst saw 711 additional relevant tables across 31,710 recommendation slots. On BIRD the baseline answered 55 more questions correctly. On ELT-Bench the extra 11 passing tables did not increase the number of complete pipelines. What counts as an improvement depends on the unit of work.

## Recalculate the comparisons

From the source root with Python 3.11 or later, no model or package installation is needed for these two commands.

```bash
python -m vera_data scores
python -m vera_data scores --json
```

The [calculation](../vera_data/scores.py) checks the digest, coverage and denominators in [the input file](../vera_data/evidence.json) before displaying results. Scores use full precision until display. Percentage differences are percentage points. Pearson correlations use their own scale. Read `separate_conditions` in the JSON for the higher-budget runs and four additional studies.

<picture>
  <source media="(max-width: 760px)" srcset="figures/benchmarks-mobile-en.svg">
  <img src="figures/benchmarks-en.svg" alt="Revised report with public context for the tuned DataAgentBench run and BIRD Dev.">
</picture>

### Earlier experiments and request controls

| Task and population | Metric | Nexus | Reference | Difference | Reference conditions |
|---|---|---:|---:|---:|---|
| [MaDI-Bench](https://arxiv.org/abs/2606.30371v2), 20 tasks | Strict fusion | 84.38% | 79.15% | +5.23 | Author P4 tables, rescored |
| [AutoDCWorkflow](https://aclanthology.org/2025.findings-emnlp.410/), 142 requests | Answer F1 | 77.14% | 62.56% | +14.58 | Paper, Table 7, Gemma 2 27B |
| [KGI-Bench](https://github.com/ScaDS/KGI-Bench/tree/5d094603ee18331161c5e05770ccb7047420285a), three cumulative RDF batches | Final fact F1 | 93.92% | 90.18% | +3.75 | RDF_llm port on DeepSeek Flash |
| [LakeBench](https://github.com/BIT-DataLab/LakeBench), OpenData Join | Precision@10 | 44.22% | 41.97% | +2.24 | Enhanced DeepJoin port |
| [DataAgentBench](https://github.com/ucbepic/DataAgentBench/tree/f13e270845c63525a52a0d35536fb0cda93cdb00), 54 questions × 5 | Stratified Pass@1 | 84.16% | 65.99% | +18.17 | Phoenix query-tool port, one request each |
| [BIRD Dev 1106](https://huggingface.co/datasets/birdsql/bird_sql_dev_20251106/tree/3c11fb193e5439b338e23677fa0aae11e8b85db9), 1,534 questions | Execution accuracy | 62.78% | 66.36% | −3.59 | Two-template CHESS port |
| [ELT-Bench++ v5](https://github.com/uiuc-kang-lab/ELT-Bench/blob/dd8139a30c34fa0fb654bfa1474d0a21f2e1d7d2/REPRODUCE.md), 202 tables | Tables passed | 41.09% | 35.64% | +5.45 | Resumed OpenHands SDK port |
| [DataPrep-Bench](https://github.com/OpenDCAI/Data-Preparation-Bench/blob/877a2a021ad2e96191f6698006f12037b6b2e167/Experiment.md), nine comparisons | Mean Pearson r | .7963 | .7906 | +.0057 | Internal DAS control using local features |

These studies use different research builds. The table makes no claim about official ranks, a single frozen release winning all the tasks, or performance on unseen organizations. A port reimplements the stated parts of a method. Its result applies to that implementation. Development used public tasks and evaluation feedback. The study reports known training, reuse and model differences below. Some receipts identify a service alias only. Independent comparisons by exact provider model revision are consequently limited.

## Scoring decisions

### Finding, cleaning and merging records

- **MaDI.** The four counts per method are correct values, evaluated cells, covered reference entities and total reference entities. Multiply the first ratio by the second for each task. Average 20 task scores equally. The pooled counts of 13,183 vs 12,329 correct values across 15,548 positions answer a different question. We rescored [the released P4 outputs](https://github.com/wbsg-uni-mannheim/MaDI-Bench/tree/062058d09c8abd97026e6d4e9908b433753f58d3/results/claude%20code/scores). The pipeline reused upstream mappings, candidates, normalized files and reconstructed matches where available. Validation and previous test feedback informed development. With a shared selector applied to the published grouping, the advantage falls to 22 values or 0.15 points. See report p. 8.
- **AutoDCWorkflow.** Average the answer F1 of all 142 tasks on 96 tables, including 24 zeros. Each stored triple also contains a column ratio and workflow F1. The reference is a published number. The final local program uses deterministic OpenRefine operations informed by public feedback. It saves a net 7,693 correct cells outside the target columns, compared with a broader editing pass with the same answer score. The earlier DeepSeek Flash comparison in Figure 12 of the report uses a separate first attempt, 63.99% vs 42.42%, including missing artifacts. See pp. 7 and 13.
- **KGI.** On [MovieKG 1.2.0](https://zenodo.org/records/20591150), compute `2TP / (2TP + FP + FN)` from the cumulative facts after each update. The table uses only the final RDF state. Both methods made three DeepSeek Flash requests. A separate deterministic RDF route scored 94.10%. A text-only route scored 16.12%. These routes cannot be combined into one system score. See p. 9.
- **LakeBench.** Rank distinct candidate tables per query column. Exclude the source table. Keep all 3,171 columns, including the 68 with no eligible positive. Divide the respective hits, 14,021 and 13,310, by 31,710. The Nexus ranker used 53,160 author-supplied training pairs. Both sides use a header filter and verifier. The port uses WebTable MPNet and a projection in place of unavailable original weights. Removing the US region reduces the gain to 0.74 points. See pp. 6 and 13.

### Answering questions, building tables and choosing data

- **DataAgentBench.** Each attempt counts separately. Average binary outcomes over five attempts per question, average questions in each dataset, then average the 12 datasets equally. One success in five contributes 0.2. The grouped counts are sufficient because every question has five attempts. Both arms use the official hints and one DeepSeek Flash call per attempt. Nexus passes 211 attempts and the Phoenix tool port 179. These totals alone cannot recover the stratified score. Consult the [submission rubric](https://github.com/ucbepic/DataAgentBench/blob/main/SUBMISSION_RUBRIC.md) separately. See pp. 11 and 21.
- **BIRD.** For each of 11 databases the counts are neither, Nexus only, port only and both. Sum the relevant successes and divide by all questions, including failures. The two-candidate Nexus and two-template [CHESS](https://github.com/ShayanTalaei/CHESS/tree/3d6e835f858d26885d21d4bc0215aeecf855efbe) port used 3,068 requests each. They answered 963 and 1,018 questions correctly. The 68.71% figure in the paper uses stored candidates in a separate replay. The port omits parts of the original system. See p. 11.
- **ELT.** The primary score counts 83 vs 72 tables passing the second-stage judge. Nexus failed grading on 105 and produced no table on 14. A pipeline passes only if every required table passes. Both methods completed 22/100. This is a local implementation using an SDK control and the benchmark checks. See pp. 10 and 12 for changes in the check and the run.
- **DataPrep.** Compare predictions with existing downstream outcomes. Give equal weight to three models in each of medicine, science and math, then to the three domains. The nine correlations summarize 8, 9 and 10 sources respectively. The comparator uses local features. This release contains the correlations, without the underlying training runs. Leaving out science reduces the advantage to roughly 0.00014. See pp. 12–13.

### A change in inference budget

The higher-budget DAB results below form separate experiments. The later systems use registered sources, domain parsers and up to four calls per attempt on the same public questions. The two checks on the right probe a change in wording and a different set of business questions. Neither supplies a new set of 54 databases.

| Historical build | Calls | Attempts passed | Stratified Pass@1 | One paraphrase per question | Fixed business checks |
|---|---:|---:|---:|---:|---:|
| Code review build | 520 | 267/270 | 98.33% | 53/54 | 76/76 |
| Later local build | 518 | 270/270 | 100% | 54/54 | 74/76 |

An earlier question-dependent program is excluded from the general comparison. No local result here constitutes a submission. On unrelated synthetic workspaces, the ordinary path passed 20/38 first attempts across builds. The report also describes 30/36 completions with scripted business clarifications. Those exercises have different tasks and denominators. They cannot measure an improvement caused by a person. See pp. 14–15 and 21.

## Reporting and submissions

The [original CSV](benchmark-results.csv) pairs each earlier result with its reference, population, conditions and [operation](engine.md#eight-operations). It covers the eight main comparisons in the [v0.10.0 report](../Report/VERA-DATA-v0.10.0.pdf). The version identifies the report. Experiments span multiple research builds. Differences are calculated before rounding, in percentage points for percentages and in correlation units for Pearson r.

When citing a row, keep the scope and budget with the score. For example, “On ELT-Bench++ v5, Nexus passed 83 of 202 tables (41.09%) under the local judge. Both systems completed 22 of 100 pipelines.” Reporting only the table rate would hide the pipeline outcome.

| Studies | What the public evidence supports |
|---|---|
| [LakeBench](https://github.com/BIT-DataLab/LakeBench), [AutoDCWorkflow](https://github.com/LanLi2017/LLM4DC), [MaDI](https://github.com/wbsg-uni-mannheim/MaDI-Bench), [KGI](https://github.com/ScaDS/KGI-Bench), [DataPrep](https://github.com/OpenDCAI/Data-Preparation-Bench), [ELT](https://github.com/uiuc-kang-lab/ELT-Bench) | Cite the six scoped research results above. As of 22 December 2026 we could not confirm a public score-only submission route in these project READMEs. A local evaluator can require files even when a paper reports one number. Check with the respective maintainers before claiming a listing. |
| [DataAgentBench](https://github.com/ucbepic/DataAgentBench#readme) | The project excludes benchmark-tuned submissions. Check eligibility and the [artifact requirements](https://github.com/ucbepic/DataAgentBench/blob/main/SUBMISSION_RUBRIC.md) for the exact run. The tuned historical run below is excluded. |
| [BIRD](https://bird-bench.github.io/) | Both local numbers are for Dev. Follow the organizers’ [Test instructions](https://docs.google.com/document/d/1Rs6d_pcs2vfqW4Ymub7Wb1XtBNlrc-WfH3T7U1ktuBo/edit?usp=sharing) for a separate evaluation on hidden data. |

For a reproducible citation, record the revision of this repository and the study reference. Keep raw model messages, credentials and third-party records out of public reports. An official rank requires a link to the organizer's entry.

## Before using a historical result

**DataAgentBench.** The 98.33% code review run used official hints and benchmark tuning. It passed 267 of 270 attempts. All three empty answers remain in the denominator. One dataset scored 80% and the other eleven scored 100%, giving 98.33% when each dataset has equal weight. Treat this as a local result. [DataAgentBench currently excludes benchmark-tuned submissions](https://github.com/ucbepic/DataAgentBench#readme). The one-request comparison above has a different budget.

**BIRD.** The 68.71% result comes from a local readback of 1,534 exported Dev predictions. The selected SQL was identical across three checks. One reference timed out on readback, so we use 1,054 passes instead of the initial 1,055. The [Dev reader](../src/nexus/bench/query.py) expects a fixed question roster and database catalog. The [offline selector](../src/nexus/bench/bird_candidates.py) also requires four previously generated candidate pools and prior research modules. A [hidden Test run](https://bird-bench.github.io/) needs an independent runner that accepts unfamiliar questions and databases and produces new predictions without those pools.

## Other studies

| Study | Nexus outcome | Evidence and limitation |
|---|---|---|
| [Spider 2.0 DBT](https://spider2-sql.github.io/) | 16/59 paired | SignalPilot project scanner port 12/59. Nine more cases lacked a paired result. Counting those as failures gives 16/68 |
| [data-eng-bench](https://github.com/Snowflake-Labs/data-eng-bench) | 3/15, one attempt | 15 of 103 tasks. [Jitto Build](https://github.com/Snowflake-Labs/data-eng-bench/pull/10) and [data-agent](https://github.com/Snowflake-Labs/data-eng-bench/pull/20) report 32/45 and 29/45 on the overlapping slice with three attempts. Different budgets and models |
| [TPC-DI](https://www.tpc.org/tpc_documents_current_versions/pdf/tpc-di_v1.1.0.pdf) | 128/130 local checks | [DuckRun](https://github.com/djouallah/tpcdi) port 129/130. Scale factor 5. No official throughput measurement |
| [DataGovBench](https://arxiv.org/abs/2512.04416v2) | Unscored | We lacked the matching tasks, reference outputs and evaluator for 100 operator and 50 DAG tasks. The paper reports DataGovAgent with GPT-5 at 55.47 and 54.91 ATS |

## Which results can I run?

The public release provides the [ordinary tools](../src/nexus/harness), [specialist adapters](../src/nexus/bench), arithmetic above, tested examples and the report. A local run of `python -m nexus.bench list` describes the specialist entry points. Rebuilding a historical benchmark requires the relevant version, appropriate access to its inputs and evaluator, and sometimes additional model services, derived indexes, third-party runners or historical research files. We do not redistribute private traces, study-specific environments, or access-controlled materials. The score command runs no agent and does not recreate model outputs. The [TLC exercise](taxi.md) and [offline visit example](quickstart.md) run the engine on actual inputs and check its outputs independently.
