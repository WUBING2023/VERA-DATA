# Public reference scores and matched experiments

[Home](../README.md) · [English paper](../Report/VERA-DATA-Research-20261223.pdf) · [中文论文](../Report/VERA-DATA-Research-20261223-zh.pdf) · [Eight report rows](report-results.csv) · [Earlier contrasts](benchmark-results.csv)

**Checked on 23 December 2026. Neither VERA-DATA result has an official rank.** One can inspect a published number, regrade shared answers, or port a method to another model. Only the first gives the public record. Regrading does not regenerate an agent and a partial port cannot establish the performance of the complete system.

| Scope | VERA-DATA | Strong public value | Published scores above / tied / below | Position if inserted |
|---|---:|---:|---:|---:|
| [DAB](https://ucbepic.github.io/DataAgentBench/) expanded Overall, 75 entries | 98.33 | DataGallery + semantic layer, Qwen3.8-Max 99.17 | 1 / 0 / 74 | 2/76 |
| [BIRD](https://bird-bench.github.io/) Overall EX, 11 cells explicitly marked Dev 20251106 | 68.71 | RS 72.69 | 5 / 0 / 6 | 6/12 |

A position adds one local run to the listed configurations. It equals one plus the number of strictly higher displayed scores. Equal values tie. The differences of 0.84 and 3.98 percentage points use the displayed values. No model budget, task feedback or differences in search were controlled in this table. No local result was sent to an organizer to prepare this revision.

## DataAgentBench

The [54-question release](https://github.com/ucbepic/DataAgentBench/tree/f13e270845c63525a52a0d35536fb0cda93cdb00) covers twelve datasets, with different numbers of questions. The primary archive used `deepseek-flash`, temperature zero, JSON responses, reasoning disabled, 2,400 maximum output tokens, official hints and earlier public-task feedback. There were at most four model requests per trial. Each question has five trials. Count each empty response as zero, average the five trials, then the questions within a dataset, then the twelve dataset means. The recorded result is `(11 + 12/15) / 12 = 98.33%`. Pooling 267/270 gives 98.89%. Taking any success across five attempts gives 54/54. Neither is stratified Pass@1.

The [official data](https://github.com/ucbepic/DataAgentBench/blob/01567f48bfcefa108e0596b3de50bccfc6ad6d26/docs/data/leaderboards.json) are dated 22 December. The [default display](https://github.com/ucbepic/DataAgentBench/blob/01567f48bfcefa108e0596b3de50bccfc6ad6d26/docs/app.js) excludes 29 tuned entries. Its 46 general entries are led by [AiWork.DataAgent + GPT-6.3 Astra](https://github.com/ucbepic/DataAgentBench/pull/178) at 91.01. Our tuned run cannot take that position. The [current policy](https://github.com/ucbepic/DataAgentBench/blob/01567f48bfcefa108e0596b3de50bccfc6ad6d26/README.md) excludes new benchmark-tuned submissions.

| Archived configuration | Passes | Stratified Pass@1 | Status at snapshot |
|---|---:|---:|---|
| [DataGallery + semantic layer, Qwen3.8-Max](https://github.com/ucbepic/DataAgentBench/pull/122) | 268 | 99.17 | Listed, tuned |
| VERA-DATA reviewed (R19.34) | 267 | 98.33 | Local, tuned |
| [Phoenix-CLI v9, Claude Opus 5.5](https://github.com/ucbepic/DataAgentBench/pull/134) | 264 | 97.50 | Listed, tuned |
| [Scout v2, GLM-5.2](https://github.com/ucbepic/DataAgentBench/pull/128) | 262 | 96.67 | Listed, tuned |
| [DUO, DeepSeek V4.1 Flash](https://github.com/ucbepic/DataAgentBench/pull/132) | — | 92.30 | Listed, tuned. Published value only |
| [PromptQL, Claude Fable 5.2](https://github.com/ucbepic/DataAgentBench/pull/146) | 240 | 88.99 | Listed, general |
| [PromptQL, GPT-6.2 Astra](https://github.com/ucbepic/DataAgentBench/pull/146) | 231 | 86.52 | Listed, general |
| [DUO v2](https://github.com/ucbepic/DataAgentBench/pull/139) | 261 | 96.25 | Unlisted at snapshot |
| [DUO v3](https://github.com/ucbepic/DataAgentBench/pull/142) | 269 | 99.58 | Unlisted, extra classification evidence |
| [DataSwarm, GLM-5.3](https://github.com/ucbepic/DataAgentBench/pull/145) | 269 | 99.58 | Unlisted at snapshot |

For eight external configurations, 2,160 archived verdicts used the same per-question validator fingerprints as our 270. [Dataset counts](../Report/paper/paired.json) are sufficient to recompute the macro means. They do not establish the same model version, inference effort, tools or data access.

**What changed an answer?** The [reviewed traces](../Report/paper/decision-flows.json) have 252 correct first queries, 15 rejected queries corrected once and three initial abstentions. Of the 520 recorded decisions, 282 proposed SQL, 235 kept an existing query and three abstained. The retrospective first-query score of 91.30% counts every unselected initial action as zero. It is not an independently run one-call ablation. The true separately executed one-call control gave 84.16 for VERA-DATA and 65.99 for a Phoenix query-tools port. The full Phoenix entry above was not the control.

The later 518-call local build reached 270/270, but passed 74/76 separate business checks versus 76/76 for the reviewed version. We chose the latter after viewing these results. Wording changes came from a development diagnostic. The paper reports both runs separately.

**How much does one dataset matter?** On ten datasets the reviewed build and DataGallery tie. All three local misses are on PATENTS (15 trials), while the two DataGallery misses are on AG News (20 trials). Each local miss costs 100/(12×15) points. Each AG News miss costs 100/(12×20). The exact difference is −5/6 points, rounding to −0.83. Subtracting displayed percentages gives −0.84. Dropping PATENTS changes the gap to +0.91 and dropping AG News changes it to −1.82. The primary scores use all twelve datasets.

## BIRD-SQL

The [Dev release](https://huggingface.co/datasets/birdsql/bird_sql_dev_20251106/tree/3c11fb193e5439b338e23677fa0aae11e8b85db9) covers 1,534 questions in eleven SQLite databases. Our local judge compares the sets of returned tuples under a shared 30-second query-pair limit. Repetition and ordering do not affect that judge. Initial, reverse and exported SQL replay yielded 1,055, 1,054 and 1,054 successes. A reference timed out. The latter value gives 68.71% EX, including the timeout as a failure. The selector reused four pools, and development used public feedback.

In the first Overall EX table in the [pinned official page](https://github.com/bird-bench/bird-bench.github.io/blob/cf3940c20efda096cef48ad8887f118b81ac3a29/index.html), count only Dev cells whose tooltip says “Evaluated on BIRD Dev 20251106”. Keep the two RS entries distinct by their Test scores. If only the better RS is retained, the numerical position changes to 5/11.

| Public entry | Dev EX | Public entry | Dev EX |
|---|---:|---|---:|
| RS (Test 76.08) | 72.69 | flash-sqlite 2B | 67.49 |
| wmyaccept-SQL | 72.43 | Claude 4.5 Sonnet | 67.34 |
| RS (Test 75.41) | 72.23 | Qwen3-Coder-480B-A35B | 66.17 |
| flash-sqlite-4b | 71.41 | GLM-4.7 | 63.82 |
| Claude Opus 4.6 | 68.77 | DeepSeek-R1 | 61.67 |
| **VERA-DATA (local)** | **68.71** | Kimi-K2-Thinking | 60.63 |

There are 134 numeric Dev values when including other versions and the annotated Dev24 cell. Of those, 61 are higher. SRJ-SQL has 84.09 without a version badge. The overall table orders entrants by hidden **Test**, led among machines by Tencent SiriusAI-SQL (83.62), AskData (83.40) and GrainSQL (82.95). We have no Test score. A mixed-version or cross-split rank would be misleading.

| Generation method | Full frozen judge | Six byte-identical generation databases |
|---|---:|---:|
| AskData port | 1,007/1,534 (65.65) | 578/834 (69.30) |
| Two CHESS templates | 1,003/1,534 (65.38) | 566/834 (67.87) |
| VERA-DATA two candidates | 951/1,534 (61.99) | 553/834 (66.31) |
| SchemaGate port | 897/1,534 (58.47) | 509/834 (61.03) |

The original VERA-DATA and CHESS pair each used 3,068 requests. The earlier database and shared normalization yielded 963/1,534 (62.78) and 1,018/1,534 (66.36). Normalization on the frozen judge yields 969 and 1,024. The four ports have different budgets and incomplete upstream mechanisms. The 68.71 result is a selection study and should not be inserted as a fifth independent generator.

### Sensitivity of direct generation

The original VERA-DATA generator trailed the AskData port on eight databases, tied on two and led on one. Its deficit ranges from 3.04 to 4.20 percentage points across the eleven single omissions. The two systems passed 870 questions in common, with 137 correct only for AskData, 81 only for VERA-DATA and 446 neither. The input mix affects the size of this deficit but no single database accounts for its direction.

![Differences by single omission for DAB and BIRD](../Report/paper/fig/sensitivity.svg)

The diamonds use the raw counts and the bars span the eleven or twelve possible omissions. These are not confidence intervals. In the [recalculated output](../Report/paper/recalculate.py), `sensitivity` includes the omitted-group values for each scored configuration. A separate [role experiment](role-context.md) uses the football source without benchmark questions and does not enter EX.

## Check the snapshot

From the accompanying repository root, Python 3.11+ suffices for the first four commands. They never contact an external service.

```bash
python -m vera_data standings
python -m vera_data standings --json
python Report/paper/recalculate.py --json
python Report/paper/paired_tables.py --check
```

For an independent extraction of both public lists, install `beautifulsoup4`, save the two original byte streams below and pass their locations. Commit identifiers, row keys, method names and SHA-256 digests are in [standings.json](../vera_data/standings.json). Different bytes fail closed. Run against a new snapshot only after reviewing group definitions, versions and display rules.

```bash
curl -fL -o leaderboards.json https://raw.githubusercontent.com/ucbepic/DataAgentBench/01567f48bfcefa108e0596b3de50bccfc6ad6d26/docs/data/leaderboards.json
curl -fL -o bird.html https://raw.githubusercontent.com/bird-bench/bird-bench.github.io/cf3940c20efda096cef48ad8887f118b81ac3a29/index.html
python tools/verify_boards.py --dab leaderboards.json --bird bird.html
```

The [research methods](evaluation.md), [figure generator](../Report/paper/figures.py) and [release study](../Report/VERA-DATA-v0.10.0.pdf) preserve the original, separate contrasts. API keys, detailed agent traces, answer strings, SQL pools and restricted files are excluded from the public tree.
