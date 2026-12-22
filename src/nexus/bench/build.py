"""ELT: the existing bounded short planner, source-only probes, and typed stage-2 scorer."""
import sys
import json
import re
from pathlib import Path
from threading import Timer

from . import pinned, read, require, sha, source_hash, protect_solver, write
from . import elt_sources
from . import duckdb_repair
from .model import Metered
from .query_engine import checked_select, quote


def competing_labels(sql, model):
    """Recognize a simple class assignment used directly at a one-entity output grain.

    A UNION across overlapping populations can assign two different constant labels
    to the same root row. Do not assume that every first column is a primary key.
    """
    from sqlglot import exp, parse_one
    if not re.search(r"\beach (?:record|row) represents (?:a|an|one)\b", model.get("description", ""), re.I):
        return []
    if not re.search(r"\bunion\b", sql, re.I):
        return []
    tree = parse_one(sql, read="duckdb")
    if not isinstance(tree, exp.Select) or tree.args.get("group") or not tree.expressions:
        return []
    selected = {x.alias_or_name.casefold(): x.unalias() for x in tree.expressions}
    key = model["columns"][0]["name"].strip().casefold()
    if not isinstance(selected.get(key), exp.Column):
        return []
    alerts = []
    for cte in tree.ctes:
        union = cte.this
        if not isinstance(union, exp.Union):
            continue
        l, r = union.left, union.right
        if not all(isinstance(x, exp.Select) and len(x.expressions) == 2 for x in (l, r)):
            continue
        keys = [s.expressions[0].unalias() for s in (l, r)]
        values = [s.expressions[1].unalias() for s in (l, r)]
        if not all(isinstance(x, exp.Column) and x.name.casefold() == key for x in keys):
            continue
        if not all(isinstance(x, exp.Literal) and x.is_string for x in values) or values[0].this == values[1].this:
            continue
        name = l.expressions[1].alias_or_name.casefold()
        col = selected.get(name)
        if not isinstance(col, exp.Column) or col.name.casefold() != name:
            continue
        for join in tree.args.get("joins", []):
            table = join.this
            if (isinstance(table, exp.Table) and table.name.casefold() == cte.alias.casefold()
                    and table.alias_or_name.casefold() == col.table.casefold()):
                alerts.append((key, name))
    return alerts


def assignment_check(warehouse, sql, model, timezone):
    """A local aggregate only. No values, answers or task-specific names go to the planner."""
    import duckdb
    from paired_elt_runtime import configure_source_session
    targets = competing_labels(sql, model)
    if not targets:
        return None
    with duckdb.connect(str(warehouse), read_only=True, config={
        "threads":"2", "memory_limit":"300MB", "enable_external_access":"false",
        "autoload_known_extensions":"false", "autoinstall_known_extensions":"false",
    }) as db:
        configure_source_session(db, timezone)
        for key, label in targets[:2]:
            query = (f"SELECT count(*) FROM (SELECT {quote(key)} FROM ({sql.rstrip(';')}) AS draft "
                     f"WHERE {quote(key)} IS NOT NULL GROUP BY 1 HAVING count(DISTINCT {quote(label)})>1)")
            timer = Timer(8, db.interrupt)
            timer.start()
            try:
                count = db.execute(query).fetchone()[0]
            finally:
                timer.cancel()
                timer.join()
            if count:
                return dict(ok=False, error="Conflicting categorical assignments after a UNION. Check the "
                            "published population and field definitions. Overlapping groups cannot imply "
                            "mutually exclusive labels. Preserve the intended grain. Do not arbitrarily deduplicate.",
                            identifier=key, category=label, overlapping_keys=count)
    return None


def _paths(job):
    root = job.project/"contract-trials/round-20261202"
    support = job.project/"pilot_support"
    require(source_hash(support.glob("*.py"), support) ==
            "154ec53bf3f12dccbbf49736b78a5067adfbf6c3967e836d56cb81d04204b5ba", "Different ELT runtime")
    pinned(root/"short.py", "f2f538b13c6299b27d0c096d7b531d77ddac4e078cd21caf1fb4c3002d5a8ab6")
    pinned(root/"literal.py", "3903a1535ab6b84ff6074c2c385b47aff2aa103c709dc85882efbb9abc37e26e")
    order = read(pinned(root/"test-order.json",
                        "437540cbf5375d4dc771ccb12745857c7f235d73f20920e93ee6099548d02842"))["tasks"]
    sources = root/"sources"
    public = []
    models = {}
    for task in order:
        manifest = sources/task/"source-manifest.json"
        public.append(manifest)
        models[task] = read(manifest)["models"]
        for m in models[task]:
            public.extend([sources/task/m/"visible.json", sources/task/m/"source-relations.json"])
    require(source_hash(public, sources) == "7e9b4389739da2c9cebfc589e19fd4d0926b1c9eff78773177be4244edf7f69c",
            "Different public ELT inputs")
    sys.path[:0] = [str(support), str(root)]
    mode = job.case.removeprefix("audit@")
    batch = order if mode == "frozen" else order[:1] if mode == "default" else mode.split(",")
    release = {}
    if not set(batch) <= set(order):
        release = elt_sources.index(job.project, verify_archive=True)
        require(all(release[t]["models"] == models[t] for t in order), "ELT frozen batch is out of date")
        if mode == "all":
            batch = list(release)
        models = {t: v["models"] for t, v in release.items()}
    require(batch and len(set(batch)) == len(batch) and set(batch) <= set(models), "Unknown or repeated ELT task")
    if release:
        elt_sources.check_space(job.out, max(release[t]["bytes"] for t in batch))
    return sources, {t: models[t] for t in batch}, release


class _Budget:
    """Preserve the frozen planner's request interface but delegate all accounting to the gateway."""
    def __init__(self, client, name, limit):
        self.client, self.name, self.left = client, name, limit
        self.model = client.model

    def complete(self, request):
        if not self.left:
            return 429, {}
        self.left -= 1
        text, finish = self.client.request(request["messages"], task=self.name, tokens=1800)
        return 200, {"choices": [{"finish_reason": finish, "message": {"content": text}}]}


def solve(job):
    if job.case in {"rest", "rest-stock"}:
        from .elt_rest import solve as load_streams
        return load_streams(job)
    protect_solver("/judge/", "/gt_snowflake/", "/evaluation/", "/paired-receipt.json",
                   "/past-outputs/", "/legacy-judge/")
    sources, selected, release = _paths(job)
    from paired_elt_run import COMPLETE_FIRST, SourceTools, compact_catalogue
    import short
    audited = job.case.startswith("audit@")
    client = Metered(job)
    jobs = [(t, m) for t in selected for m in selected[t]]
    require(client.left >= len(jobs), "At least one model call per required table")

    class LocalTools(SourceTools):
        def sql(self, sql, submit=False):
            from sqlglot.errors import SqlglotError
            import duckdb
            public = read(self.visible)
            try:
                checked_select(sql, "duckdb", public["tables"], schema="sources")
            except (SqlglotError, ValueError, RecursionError):
                return {"ok": False, "error": "Use a single SELECT on the declared sources schema, no external tables."}
            require(not submit, "Short planner only publishes checked drafts")
            previous = self.checked
            response = super().sql(sql, False)
            if response.get("error_type") == "ParserException" and len(self.calls) < short.TOOL_CALLS:
                quoted = duckdb_repair.quote_aliases(sql, public["tables"], "sources")
                if quoted:
                    sql = quoted
                    response = super().sql(sql, False)
                    write(self.output/f"quote-aliases-{len(self.calls)}.json",
                          dict(action="quote_relation_aliases", compiled=response.get("ok") is True))
            if not (response.get("ok") and response.get("shape_matches_target")):
                return response
            try:
                issue = assignment_check(self.warehouse, sql, public["model"], self.sql_timezone)
            except (duckdb.Error, SqlglotError, ValueError):
                issue = dict(ok=False, error="Categorical conflict check could not finish. Simplify the query.")
            if issue:
                self.checked = previous
                write(self.output/f"counterexample-{len(self.calls)}.json", issue)
                return issue
            return response

    events, inputs = {}, {}

    def generate(source, index, task, name):
        location = source/name
        visible = location/"visible.json"
        checks = read(location/"source-relations.json")
        if "visible_sha256" in checks:
            pinned(visible, checks["visible_sha256"])
        dest = job.pred/task/name
        dest.mkdir(parents=True)
        # Send the same published schema and source-only statistics as the registered short planner.
        prompt = ("The SQL session uses the time zone UTC.\n"
                  "The output writer applies date and timestamp masks explicitly specified in the published model.\n"
                  "In the compact catalogue, column arrays follow column_attribute_order.\n" + COMPLETE_FIRST
                  + "\n" + compact_catalogue(visible.read_text(encoding="utf-8"))
                  + "\nShared diagnostics measured only on source tables:\n"
                  + json.dumps(checks, ensure_ascii=False, separators=(",", ":")))
        tools = LocalTools(visible, source/"source_snapshot.duckdb", dest, grain=checks.get("grain"),
                           sql_timezone="UTC", render_declared_dates=True)
        name_id = task+"/"+name
        limit = min(4, client.left-(len(jobs)-index-1))
        budget = _Budget(client, name_id, limit)
        if audited:
            from .elt_contract import run
            status = run(visible, budget, tools, prompt, grain=checks.get("grain"))
        else:
            status = short.run_nexus(visible, budget, tools, prompt, root_projection_grain=checks.get("grain"))
        selection = tools.finish()
        events[name_id] = dict(status=status, calls=limit-budget.left, checks=len(tools.calls),
                               selected=bool(selection), output=(dest/"prediction"/(name+".csv")).exists())
        write(dest/"event.json", events[name_id])
    for task in selected:
        with elt_sources.workspace(job, sources, selected, release, task) as (source, stamp):
            inputs[task] = stamp
            for name in selected[task]:
                generate(source, len(events), task, name)
            print(task, len(events), "/", len(jobs), flush=True)
    write(job.pred/"sources.json", inputs)
    return dict(**client.summary(), tasks=len(selected), tables=len(jobs),
                release=elt_sources.RELEASE, staging_sha256=sha(Path(elt_sources.__file__)),
                quoting_sha256=sha(Path(duckdb_repair.__file__)),
                outputs=sum(v["output"] for v in events.values()), events=events,
                protocol="local DuckDB, source contracts and whole-output checks" if audited else
                         "local DuckDB, short planner with source-only categorical conflict checks")


def grade(job, seal):
    if job.case in {"rest", "rest-stock"}:
        from .elt_rest import grade as verify_streams
        return verify_streams(job, seal)
    sources, selected, release = _paths(job)
    from score_native_v5_batch import reference_identities, audit, evaluate_arm
    root = job.project/"official-openhands-v5"
    judge = root/"judge"
    evaluation = judge/"author-v5-snowflake-evaluators/evaluation"
    pinned(evaluation/"eva_stage2.py", "a32084b77e6f72b88217c99ce807a57c83e50d22405545c54461f2d740b82e26")
    manifest = read(pinned(judge/"reference-manifest.json",
                           "4a606c9f98d0eff160aa7d33d20bcad8d04b0ef25f133b81e4994ed4cdb60147"))
    target = [Path(f).relative_to("gt_snowflake").with_suffix("").as_posix() for f in manifest["references"]
              if f.endswith(".csv")]
    canonical = {k.casefold(): k for k in target}
    require(len(target) == len(canonical) == 202, "Ambiguous ELT target case")
    pairs = [dict(task=t, model=canonical[(t+"/"+m).casefold()].split("/")[1])
             for t in selected for m in selected[t]]
    reference, identities = reference_identities(judge, pairs)
    tables, gates = {}, {}
    recorded = read(job.pred/"sources.json") if "sources.json" in seal["predictions"] else None
    require(recorded is not None or not release, "No source evidence for released ELT tasks")
    for task in selected:
        directory = job.score/("src-"+task)
        with elt_sources.workspace(job, sources, selected, release, task) as (source, stamp):
            require(recorded is None or recorded[task] == stamp, "ELT source or evidence changed")
            warehouse = source/"source_snapshot.duckdb"
            with elt_sources.readonly_audit_cache(warehouse, job.score):
                audit(task, warehouse, evaluation, directory,
                      legacy_counts=root/"input/author-rest-source/evaluation/table.json")
        gates[task] = read(directory/"native-ingest-audit.json")["native_legacy_row_gate_passed"]
        for model in selected[task]:
            path = job.pred/task/model/"prediction"/(model+".csv")
            if path.is_file():
                tables[task, canonical[(task+"/"+model).casefold()].split("/")[1]] = path
    comparison = evaluate_arm(evaluation, reference, tables, set(selected), job.score/"nexus")
    records = {}
    for (task, model), spec in identities.items():
        row = comparison.get(task, {}).get(model, comparison.get(task, {}).get(model.casefold(), {}))
        passed = (task, model) in tables and row.get("match") is True
        records[(task+"/"+model).casefold()] = dict(source_gate=gates[task], stage2=passed, success=passed and gates[task],
                                       matched_columns=len(row.get("matched", [])) if gates[task] else 0,
                                       columns=len(spec["columns"]), reference_sha=spec["sha256"])
    write(job.score/"comparison.json", records)
    return dict(tasks=len(selected), models=len(records), outputs=len(tables),
                passed_models=sum(x["success"] for x in records.values()),
                passed_tasks=sum(all(records[(t+"/"+m).casefold()]["success"] for m in selected[t]) for t in selected),
                matched_columns=sum(x["matched_columns"] for x in records.values()),
                columns=sum(x["columns"] for x in records.values()),
                native_source_gate=gates, official_cloud_run=False)
