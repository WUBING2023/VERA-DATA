# Reviewing competing SQLite results offline

Two queries can both run while answering different questions. In a shipment table with three rows from two sites, counting rows gives three and counting distinct sites gives two. The reviewer compares answer sets, SQL structure, requested measures and evidence. The selected answer is still a proposal. A business owner must resolve genuine ambiguity, and data release remains a separate decision.

## Scope and inputs

This is an optional research adapter. For new questions, see [generation from an unlabeled release](bird-fresh-evaluation.md). This adapter consumes actual ungraded drafts. It has no inference provider, reference queries, correctness API or publishing step.

- Use Python 3.11 or newer and the project dependencies with the `bench` extra. The interface uses NumPy with pinned SQLGlot. Numeric inference reads a digest-bound JSON file. It does not deserialize Python objects.
- Supply an already approved, single-file SQLite snapshot at `db-root/<db_id>/<db_id>.sqlite`. The CLI has visibility into every ordinary table on that copy. For limited access, make a separately authorized filtered snapshot upstream. Views, virtual tables, unfinished transactions and redirected database paths are unsupported.
- Use the same question roster as the generation entry. No labels, reference SQL or per-question grading feedback are accepted. The portfolio JSON must have exactly one string key for every roster ID. Each entry contains exactly `original` (the existing SELECT), `slots` (at most 24 named raw SQL responses), `locked` (a boolean fixed by the upstream policy), and `request` (a digest). Do not duplicate one model reply under several names.
- Compute the digest with `nexus.bench.bird_rank.bind(db_id, question_record, database_sha256)`. It binds the source, frozen database, question and evidence. The dry run additionally binds the ordered input, portfolios, runtime versions, reviewer code and weights. No result labels enter this binding.
- The local research model is `answer70.json`, SHA-256 `a2dc9f4bc88c1fb3716f433291f1917eb783e499d17b8de77dc6c06695b31feb`. The wheel does not contain this research artifact. An operator must obtain the matching artifact separately before running this optional experiment. Synthetic unit tests need no such file.

## Run

```sh
python -m nexus.bench.bird_rank --questions questions.json \
  --db-root db-root --proposals portfolios.json --weights answer70.json
```

Check the scope, model, versions and snapshot hashes in the dry run. Then pass the reported digest and choose a new output directory.

```sh
python -m nexus.bench.bird_rank --questions questions.json \
  --db-root db-root --proposals portfolios.json --weights answer70.json \
  --approve "<approved_digest>" --out review-run
```

The approval binds local execution inputs only. Keep the SQL predictions private because literals may be sensitive. The trace contains IDs, hashes, reasons, counts and uncalibrated margins. The completion receipt binds the predictions and trace. Discard an interrupted run lacking that receipt. Run the scorer as a separate process **after** sealing the predictions.

## Decision and failure modes

The caller can also use `nexus.algorithms.sql_ranking.OutcomeReviewer` with an approved table catalog in a context manager. Only opt in to `semantics="set"` when duplicate rows and result order are immaterial. The order of columns still matters. The original query must pass the SELECT guard and authorized SQLite preparation even if marked protected. Preparation does not establish that evaluation will finish or that the requested entity is correct.

A read of a physical table must match the catalog. SQLite can report a column-free count over a common table expression as a read of its local name. A scoped exception for the reviewer requires an alias declared by the checked statement, no schema and an empty column, with no physical object of the same name. This option is off in the other execution paths.

When comparing, read the complete result up to fixed resource limits and group queries by the digest of the entire distinct row set. The first ten rows alone supply transient shape features. No raw observations are saved. A partial, empty, unsupported or failed comparison cannot displace a valid original. The reader allows three seconds per query by default, 20,000 rows, 22 columns and two million aggregate string character or blob length units. This local review budget is separate from the scoring timeout.

One vote per actual response and one vote per distinct SQL are evaluated separately. The same alternative must win both and beat the original by more than 0.25 under each scoring rule. This margin is an uncalibrated model signal. A blocked original yields an empty prediction and remains in the evaluation denominator. Other outcomes include protected, no comparison, no conflict, retained, incomplete and dual-margin change.

## Evidence boundary

The statistical reviewer used [GradeSQL training candidates](https://huggingface.co/datasets/sisinflab-ai/GradeSQL-training-dataset-bird-unbalanced/tree/6bdf99a9543cc86fb082013845df88e64ae739a1) aligned to [BIRD Train](https://huggingface.co/datasets/birdsql/bird23-train-filtered/tree/4068469807b255fcfc0816bdd520946fe460d256). The candidate groups were based on truncated training observations. Results with archived portfolios depend on how upstream systems generated and selected them. Some older selectors were fitted on other development databases. Do not report these experiments as fresh hidden-Test inference or as an official leaderboard result. Confirm the track for a local learned reviewer with the organizers separately.

Run `python -m pytest tests/test_bird_ranking.py` to check locally constructed examples, including duplicate support, snapshot drift, blocked reads, query preparation, full-result disagreements beyond ten rows and receipt binding. The tests use a deliberately artificial tree, independent of the research model and benchmark data.
