# VERA-DATA · BIRD-SQL Overall · Type 3

This package generates a new SQL prediction for each SQLite question. It calls only the official DeepSeek chat completions endpoint. The code needs no GPU, training, gold SQL, score service, historical candidates, local relay or VERA-DATA installation.

## Setup

Run in the extracted folder, with CPython 3.12 and SQLite 3.40+ on Linux or macOS. Allow outbound HTTPS to `api.deepseek.com` only. Install dependencies before mounting private data.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip check
```

Provide a temporary, dedicated DeepSeek key through the execution host's secret manager as `DEEPSEEK_API_KEY`. Keep it outside the archive, logs and shell history. Rotate it after the evaluation. No credential is bundled.

## Hidden Test

Set `DATA` to a read-only directory containing the following inputs.

- `test.json` is an array in evaluation order. Only `db_id`, `question` and optional `evidence` are used. A missing or empty SQL field is fine.
- `test_tables.json` is the standard list of database metadata. The optional `--tables` flag supplements SQLite with matching original primary/foreign key relationships.
- `test_databases/<db_id>/<db_id>.sqlite` contains one static SQLite file per database, with no outstanding WAL changes.
- `column_meaning.json` is **not used**.

First check paths, database access and schema projection without a model or key. Use a fresh, private output directory separate from all inputs.

```sh
DATA=/path/to/test
python run.py --split test --input "$DATA/test.json" --tables "$DATA/test_tables.json" \
  --databases "$DATA/test_databases" --output ./test-run --model deepseek-flash --samples --preflight
```

Run inference with the same arguments, omitting `--preflight`.

```sh
python run.py --split test --input "$DATA/test.json" --tables "$DATA/test_tables.json" \
  --databases "$DATA/test_databases" --output ./test-run --model deepseek-flash --samples --workers 4
```

Submit `test-run/predict_test.json` to the evaluation team. The keys are decimal positions starting at zero in **input order**. Each value is the predicted query followed by a tab, `----- bird -----`, a tab and the database ID. Preserve order. If all candidates fail, the SQL portion is empty. Every question stays in the output.

## Model and data handling

The default is `deepseek-flash`, JSON output, thinking disabled, temperature zero, maximum 1,800 generated tokens per call. The API receives a fixed instruction, question, evidence, a compact schema including keys, and optionally bounded values. The reported run uses `--samples`: at most 12 non-primary-key fields, two samples per field, 48 characters per sample from the first eight rows. Omit that flag for zero sampling and use a new output directory. No raw result sets, scores, reference SQL, data files, local paths or task identifiers are passed to the model. Inference never updates model weights.

The model proposes a primary query and a check query. The runner uses the Nexus SQLGlot policy plus SQLite read-only access, an authorizer and bounded execution. Two agreeing, nonempty results end selection. Otherwise the model independently proposes a second pair, with no local results sent back. Local result-set agreement and output width determine support. Duplicate suggestions count as votes, not independent accuracy evidence. Ties favor nonempty, complete results and then proposal order. Queries over the materialization limit cannot establish agreement. Executability and agreement do not establish correctness.

## Recovery and accounting

- Run only one process per output directory. Restrict access to the evaluation team. Predictions may contain database values.
- Repeat the command to resume from completed question files in `tasks/`. The run fingerprint covers allowed inputs, database bytes, source, dependencies, split, sampling and model. To change those settings, specify a new directory. Worker count may change.
- `--limit N` processes at most N additional questions. The final prediction file is written atomically only when the roster is complete. Check `summary.json` for processed and empty counts.
- Transient transport errors and selected HTTP errors receive at most two retries. Persistent service errors stop scheduling and return status 2. Check the HTTP category, correct the cause and resume. Completed questions, including unsuccessful SQL generation, are retained. A hard interruption can repeat in-flight calls.
- `summary.json` records the request count, model names, token usage, missing usage and summed task seconds across workers. The time sum is not wall time. Completed-call accounting cannot recover provider charges from lost replies or a hard interruption.

## Dev verification

Use exactly the same inference procedure with the full development databases. The development JSON can contain SQL, but supplying only the three permitted fields is recommended.

```sh
DATA=/path/to/dev
python run.py --split dev --input "$DATA/dev.json" --tables "$DATA/dev_tables.json" \
  --databases "$DATA/dev_databases" --output ./dev-run --model deepseek-flash --samples --workers 16
```

Keep `dev-run/predict_dev.json` and `dev-run/summary.json` together. Evaluate predictions in a separate process after generation ends. This archive deliberately contains no grader, reference answers, prior predictions or database files.

See LICENSE for the repository's distribution terms. Original code copyright 2026 Bin Wu, VERA AI. Installed dependencies retain their respective licenses.
