# BIRD Dev 1106 results and maintainer handoff

[中文交接](#中文交接) · [Generator](bird-fresh-evaluation.md) · [Offline review](bird-outcome-review.md) · [Public counts](../vera_data/bird_dev.py)

**27 December 2026 · Local development study · No hidden Test submission or rank.** This follow-up compares three ways to choose one SQL statement for each of 1,534 questions. Their inputs differ. The largest number depends on historical decisions that a new workload will not have.

| Inputs available to VERA-DATA | Correct | EX | Fixed / lost vs same-batch R47 |
|---|---:|---:|---:|
| R47 predictions, rescored alongside each run | 1,055 | 68.77% | — |
| Questions and replayed model replies | 1,068 | 69.62% | 82 / 69 |
| Up to nine archived drafts without the old selector | 1,089 | 70.99% | 81 / 47 |
| Historical portfolio with the old selector | **1,122** | **73.14%** | **86 / 19** |

The historical review gained 67 questions (+4.37 percentage points). Two questions separate it from the 1,120 needed for 73%. R47 originally scored 1,054 (68.71%). A date-sensitive item changed verdict without a SQL change. Use 1,055 for paired gains. The [original comparison](evaluation.md) of 963 vs 1,018 correct used two requests per question. It remains separate.

## Check the arithmetic

From the root of this source checkout, use Python 3.11 or newer. The score commands use only the standard library, make no API calls and open no database. The published v0.10.0 binary predates this update.

```sh
python -m vera_data scores
python -m vera_data scores --json
```

Read `separate_conditions.bird_dev1106_review` in the JSON. The program checks each database against the historical roster, the accounting identity `baseline + fixed - lost = correct`, and that failures complete the denominator. These are aggregate checks. Re-running inference and independently grading the queries require separately authorized inputs.

| Database | N | R47 | Reply replay | Nine drafts | Historical | Historical fixed / lost |
|---|---:|---:|---:|---:|---:|---:|
| california_schools | 89 | 35 | 37 | 36 | 40 | 6 / 1 |
| card_games | 191 | 135 | 128 | 131 | 139 | 5 / 1 |
| codebase_community | 186 | 144 | 149 | 149 | 154 | 12 / 2 |
| debit_card_specializing | 64 | 47 | 53 | 55 | 55 | 9 / 1 |
| european_football_2 | 129 | 97 | 99 | 99 | 104 | 9 / 2 |
| financial | 106 | 30 | 33 | 33 | 34 | 6 / 2 |
| formula_1 | 174 | 112 | 119 | 121 | 122 | 13 / 3 |
| student_club | 158 | 137 | 141 | 142 | 143 | 6 / 0 |
| superhero | 129 | 117 | 118 | 118 | 117 | 1 / 1 |
| thrombosis_prediction | 163 | 98 | 101 | 105 | 109 | 13 / 2 |
| toxicology | 145 | 103 | 90 | 100 | 105 | 6 / 4 |

The historical route improved ten databases and tied one. Accuracy on the 231 challenging questions was 99/231 (42.86%). In the nine-draft route, 119 of the 445 failures had a passing alternative among the eligible drafts. The other 326 had no passing draft in that pool. This is a post-scoring diagnostic, never a signal supplied to the solver.

## What each run used

- **Reply replay.** The generator reconstructed the requests from the questions, evidence, schema, approved descriptions and a separate Train-derived index. It reused recorded responses for matching requests and executed SQL locally. The replay had 3,860 events, including 12 truncated and one unverified. Available usage was 3,528,360 input and 784,070 output tokens. The archived research route reported `deepseek-flash` through a relay. It does not establish identity with any current provider snapshot.
- **Nine drafts.** The reviewer had 11,242 eligible draft positions. The existing policy protected 1,139 starting choices and allowed comparison for 395. The last review changed 43 choices, fixing 15 and losing 9. Five database files had changed since some of the drafts were generated. The drafts were executed on the frozen study databases. This route excludes the R47 decision, but it still uses past drafts and a repeatedly studied Dev split.
- **Historical review.** There were 20,679 eligible draft positions. An earlier selector used judgments on 600 Dev questions, leaving the target database out of each fit. The remaining 934 questions were also used during development. The final reviewer was fitted separately on [GradeSQL training candidates](https://huggingface.co/datasets/sisinflab-ai/GradeSQL-training-dataset-bird-unbalanced/tree/6bdf99a9543cc86fb082013845df88e64ae739a1) and [BIRD Train](https://huggingface.co/datasets/birdsql/bird23-train-filtered/tree/4068469807b255fcfc0816bdd520946fe460d256). The last step alone took the preceding 1,112 to 1,122 (16 fixes, six losses).
- **Budget.** All three recorded replays used zero new calls. Acquiring the original responses incurred costs. The stored portfolios differ in size and provenance. They do not provide a matched-budget comparison with live API inference.

The [Dev question revision](https://huggingface.co/datasets/birdsql/bird_sql_dev_20251106/tree/3c11fb193e5439b338e23677fa0aae11e8b85db9) and the SQLite files are separate dependencies. The local scoring process ran the [EX core](https://github.com/AlibabaResearch/DAMO-ConvAI/blob/faf754671f5b850e1b4d1ff870db37a6a2480df6/bird/llm/src/evaluation.py) through a read-only wrapper with a shared 30-second deadline per prediction/reference pair. It compares complete sets of rows, ignoring row order and duplicate rows. Column order matters. Each question has weight one. Missing outputs and timeouts count as failures. This is not a general test of business semantics.

| Failure | Reply replay | Nine drafts | Historical |
|---|---:|---:|---:|
| Different nonempty result | 439 | 418 | 396 |
| Different empty result | 21 | 21 | 10 |
| Prediction timeout | 3 | 3 | 1 |
| Reference timeout | 3 | 3 | 4 |
| Missing prediction | 0 | 0 | 1 |

Repeating the two review scores in reverse execution order preserved all 1,534 verdicts in each case. The runs used Python 3.12.4, SQLite 3.45.3 and SQLGlot 30.32.0. These SHA-256 digests identify private, frozen prediction exports for authorized maintainers. No answer files are distributed here.

| Route | SHA-256 of local prediction export |
|---|---|
| Reply replay | `60be6eaa415408fb1a2231f7b90645d33828d07eead83673a7cdcd4c31b9547f` |
| Nine drafts | `018def02dac51ee3c52b0950128fd6cb187454e506414f927c04540535fa3fef` |
| Historical review | `ed89a000c3b1e5dd4199cc2fd14fe35af7ed0ae56100969d797511748079cb9d` |

## Integrating with the standalone runner

[PR #6 at 2952148](https://github.com/WUBING2023/VERA-DATA/pull/6) reports **944/1,534 (61.54%)** for fresh API inference on the full SQLite release. That result belongs to its standalone runner. It is not one of the replays above. Do not infer a gain by subtracting its score from 73.14%.

1. Keep the standalone solver archive and evaluator separate. Its inputs, sample policy and candidate budget must stay fixed for a controlled comparison. Check each database hash before comparing. Keep every failure in the denominator.
2. Start with [generation](../src/nexus/bench/bird_fresh.py) for new questions. The [offline review adapter](../src/nexus/bench/bird_rank.py) accepts only ungraded proposals bound to those questions and the snapshot. The [reviewer](../src/nexus/algorithms/sql_ranking.py) compares complete result sets, counts support by reply and by distinct SQL, and changes an eligible choice only when both agree above the margin. One final prediction per question from a standalone run cannot substitute for the missing raw drafts.
3. Use the [synthetic tests](../tests/test_bird_ranking.py) before enabling any new calls. The optional numerical reviewer needs the separately held, hash-bound weights listed in [review setup](bird-outcome-review.md). The package includes neither those weights nor Dev responses, question records, SQL exports, reference answers or credentials. Never include development verdicts or the historical selector in a hidden-Test solver.
4. For a new paid experiment, use an approved official endpoint and a limited credential supplied out of band. Confirm the track for a learned local reviewer separately. The existing Type 3 description covered API generation and local SQLite checks. No new configuration has been accepted or submitted here.

```sh
python -m pytest -q tests/test_bird_dev_scores.py tests/test_bird_fresh.py tests/test_bird_ranking.py
```

Avoid expanding solely on the rule-selection subset. Five metadata views and three reordered drafts gained eight on 121 selection questions but lost seven on 210 confirmation questions (147 to 140). Replacing the nine-draft pool with a larger historical pool under fixed protections tied 392/534, with four fixes and four losses.

**Checking the standalone ZIP.** With the eight files from PR #6 at `2952148`, all nine internal checksums passed. The Windows build produced SHA-256 `eeb0c17881bf49ffdca97189f0a6eef4fe32aa274c984730436a05c23e090210`. Changing only the ZIP creator field from Windows to Unix in memory reproduced the author's `5d0776c9b6f7b359a27e4ae91068225da3acb775e887a39e7651d3b668238476`. This accounts for ten differing bytes in the directory entries. The two shared Nexus helpers are unchanged. Check the inner manifest as well as the archive hash before treating this as a code difference.

## 中文交接

**从 [PR #6](https://github.com/WUBING2023/VERA-DATA/pull/6) 的独立生成器接手新题实验。** 它在完整数据库上通过 API 新生成，开发集结果为 944/1,534（61.54%）。请保留这份基线和独立评分程序。本次 PR 增加了候选复核、生成工具和可复算的历史成绩，未改动该独立提交包。

- 运行 `python -m vera_data scores` 即可在本地核对分数。命令只用公开汇总数据，不调用模型。原始请求次数相同的八项对照继续保留。
- **69.62%** 从问题开始，按匹配的请求回放已有回复。**70.99%** 使用最多九路历史草稿，未使用 R47 的决策。**73.14%** 沿用曾在其他开发库上拟合的选择器，较同批重算的 R47 净增 67 题。三项都没有官方隐藏测试排名。
- 要验证移植是否有效，先冻结相同题集、数据库指纹、请求额度和未判分草稿。让原选择器与新复核器分别生成预测，封存后才能评分。每题最终一条 SQL 不够重建完整候选。请勿把 Dev 旧答案或逐题反馈交给生成器。
- 优先排查金融库和学校库。九路方案的 445 道错题中，326 道在可用候选里没有正确方案。需要改进候选生成和字段检索。其余 119 道存在正确备选，适合检验选择与保护规则。两类问题分开统计。
- 本仓不附原始回复、评分明细、数据库或排序器权重。私有归档以本页的摘要核对。若采用额外训练的本地排序器参赛，需要另向主办方确认分组。
- 已核对 #6 的独立包。Windows 和 Unix 构建的 ZIP 有 10 个字节的系统标识差异。包内 9 个文件的校验均通过，仅统一标识后即可得到原作者记录的整包摘要。
