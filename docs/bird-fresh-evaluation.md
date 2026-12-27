# BIRD generation from an unlabeled release

Use `python -m nexus.bench.bird_fresh` for a new set of questions. The program generates SQL in the supplied order and writes a private local artifact. It does not submit to a leaderboard. The `nexus.bench run query --case r47` through `r53` research cases use precomputed portfolios and have a different input contract. A historical portfolio score cannot be reported as the performance of this generator on hidden databases.

## 1. Mount the inputs

Use a read-only snapshot that the operator is allowed to inspect in its entirety. Put each database at `db-root/<db_id>/<db_id>.sqlite`. Single-file SQLite databases with ordinary tables are supported. Finish any transactions before freezing the source. Views and virtual tables are rejected. For a restricted user, prepare a separate policy-filtered snapshot and reapprove the new manifest.

The UTF-8 input is an ordered JSON list. Give each question a unique increasing integer ID or omit IDs to use positions. Only `question_id`, `db_id`, `question`, `evidence` and `difficulty` are accepted. The last two are optional. Never place labels, reference SQL, correctness feedback or precomputed predictions in the generator's input directory. Keep scoring in a separate process and directory.

```json
[
  {"question_id": 0, "db_id": "inventory", "question": "How many different items were received?", "evidence": "An item can be scanned more than once."}
]
```

Optional inputs affect the approved run.

- `--catalog dictionary.json` accepts a map by database ID. Each value may contain `notes` and `glossary`, lists of `[table, column, description]` triples drawn from approved metadata. Every named field must exist.
- `--train-masks PATH` accepts only the exact pinned lexical and projection-shape index derived from the disjoint public BIRD Train corpus. Check competition rules before enabling it. The index and any benchmark data must be obtained separately. The generator neither trains on an evaluation database nor modifies model weights.
- `--report-plans` permits one extra decomposed query for long tasks. It is locally validated before use.
- `--review-empty` permits one additional request for a zero, empty or all-null result. It may include the initial SQL and bounded predicate-existence flags. A nonempty output is not proof of the intended semantics.
- `--resolve-splits` permits one independent reasoning request if only one complete vote supports the selected result and no earlier rule applied. It includes the public database identifier, full physical schema, question and evidence. No candidate texts or result rows are given to this request. A complete result may corroborate a different existing candidate or nominate a new result. This choice is experimental and can regress. It is disabled by default. Its output allowance is 8,192 tokens including reasoning.

The research runs using a dictionary **and** Train masks are distinct from a run omitting those inputs. Pin their fingerprints and environment before comparing scores. The local verification environment used Python 3.12.4, SQLGlot 30.32.0, httpx 0.29.0 and SQLite 3.45.3 with math functions.

## 2. Inspect the offline manifest

Run the following without any credential. This reads approved local data to prepare the manifest. It makes no model calls.

```sh
python -m nexus.bench.bird_fresh --questions questions.json --db-root db-root --resolve-splits --review-empty
```

Check the endpoint, model alias, hashes, database counts, flags and maximum request count. Reuse the exact options across invocations. Approve only public or explicitly exportable questions, schemas, notes, optional prior SQL and structural signals. A pattern filter can reject obvious risks but cannot determine the owner's permission. The local engine compares sets of ordered columns. Do not apply these benchmark semantics to production queries that require row order or multiplicity.

## 3. Make an explicitly authorized run

Only after route, export and budget approval, supply a dedicated official DeepSeek credential through `DEEPSEEK_API_KEY` in the evaluator's environment. Never put it in a command, archive or git history. The endpoint is fixed to `https://api.deepseek.com/chat/completions` with no redirects, relay or ambient proxy. The model requested is `deepseek-flash`. Alias resolution can change, so record the actual returned model and provider billing log separately.

Example for **one** question, replacing `APPROVED_DIGEST` with the dry-run digest and selecting fresh private paths. The numbers limit calls and tokens, not currency. Impose a monetary cap on the account too.

```sh
python -m nexus.bench.bird_fresh --questions questions.json --db-root db-root --resolve-splits --review-empty --approve APPROVED_DIGEST --max-calls 5 --max-tokens 180000 --out trial01 --journal trial01.private
```

By default two drafts are requested and a third is requested only without a complete consensus. Local checks evaluate allowed SELECTs using a read-only SQLite connection. Short timeouts, incomplete reads, rejected prompts, and malformed drafts can affect which steps fire. A failed provider call stops the run and is never silently retried. An empty answer stays in the predictions when no solution is available.

## 4. Resume after a stop

A journal is optional. Keep the journal and every output directory outside the repository in a secure local directory. The file contains model answers in clear text. It omits raw prompts, credentials and provider reasoning text. It has a local exclusive lock and a chained authentication tag derived from the original API credential and exact manifest. An altered entry, a changed credential, changed input or changed run code prevents reuse. Do not copy, truncate, roll back, share or merge journals. The file alone cannot detect deletion of an entire valid suffix. The provider's usage ledger is authoritative.

To resume, repeat the approved command with the same credential, options and digest. Replace `--journal trial01.private` with `--resume-journal trial01.private` and select a new `--out trial01-resumed`. Limits are cumulative. The program replays matching receipts for the same task, stage and request body. A changed body stops the run. Timing-dependent choices can cause unused prior stages. Their billed usage still counts. A finalized trial cannot be resumed as a new run.

If an attempt was reserved but no response was recorded, inspect the provider ledger. The optional `--accept-missing` during an approved resume permanently marks the unresolved attempt missing, charges its full token reserve against the local allowance and uses an empty answer at that stage. It does not call the provider again for that stage. Report any such losses.

## 5. Score independently

Verify `run.json`, the manifest, ordered `predict.json` and `trace.jsonl`. The trace contains per-stage usage, hashes, observations and decision rules. The optional journal section shows cumulative usage including reservations, newly started calls and reused receipts. A completed generation run proves coverage of the roster, not query correctness or permission to release data.

Keep every question in the denominator. Evaluate the untouched predictions against the matching release's official EX evaluator in a different environment. A local development result cannot establish a hidden Test rank. Record the exact timeout, SQLite version, data revision and comparator. See the [BIRD project](https://bird-bench.github.io/) and the [November 2025 development split](https://huggingface.co/datasets/birdsql/bird_sql_dev_20251106).

Offline synthetic tests exercise consensus, read-only constraints, drift, hidden-field rejection, omitted API replies, corrupted journals and interrupted generation.

```sh
python -m pytest -q tests/test_bird_fresh.py tests/test_bird_reasoning.py tests/test_bird_journal.py
```
