# BIRD-SQL Overall · Type 3 submission build

Run the following commands at the repository root with Python 3.12. The output zip contains only the solver, its two Nexus helpers, locked dependencies, license, runbook and checksums. Keep Dev predictions and validation outputs separate from the solver.

```sh
mkdir -p private/bird
python packaging/bird_type3/build.py private/bird/solver.zip
python -m zipfile -e private/bird/solver.zip private/bird/solver
cd private/bird/solver
shasum -a 256 -c SHA256SUMS
```

Follow the [runner instructions](bird_type3/README.md) to install, check a new input and run inference. To run the offline tests, install pytest and the runner requirements and run `python -m pytest -q tests/test_bird_type3.py` at the repository root.

## Reproduce the local Dev check

Use the [Dev 1106 question revision](https://huggingface.co/datasets/birdsql/bird_sql_dev_20251106/tree/3c11fb193e5439b338e23677fa0aae11e8b85db9) and [full BIRD SQLite release](https://bird-bench.oss-cn-beijing.aliyuncs.com/dev.zip). Unpack the nested dev_databases.zip. Use the full dev_20240627 folder for the databases and dev_tables.json. Check the actual archive contents before using another mirror. Matching database names need not imply matching rows.

Save the original 1106 JSON as dev1106.json in a private working directory. Prepare a question-only copy and keep the original outside the inference environment.

```sh
python -c 'import json; rows=json.load(open("dev1106.json")); print(json.dumps([{k:r[k] for k in ("db_id","question","evidence")} for r in rows]))' > dev.json
```

After the runner has exported all predictions, run the following **separate** local audit from the repository root. Use absolute paths for DEV, DB and RUN. The audit processes only authorized public development data and must stay outside the Test package.

```sh
python tools/bird_dev_ex.py --dev "$DEV/dev1106.json" --databases "$DB/dev_databases" \
  --predictions "$RUN/predict_dev.json" --report "$RUN/ex.json" --seconds 30
```

This measures set equality of SQLite query results in the style of the [published EX evaluator](https://github.com/AlibabaResearch/DAMO-ConvAI/blob/main/bird/llm/src/evaluation.py). It uses a shared deadline per prediction/reference pair, counts errors and missing outputs as failures, and checks order and database identity. The audit uses SQLite progress callbacks, so exact timing can vary. Only the organizers can report hidden Test performance.

The historical R47 replay depends on frozen Dev pools. This runner is a new inference method. Its results, model usage and Dev predictions must be reported together. Do not attach another run’s scores or credentials to the solver.
