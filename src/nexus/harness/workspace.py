"""Request-local data handles. Only schema, fixed diagnostics and verified counts reach the model."""
from collections.abc import Mapping

from pydantic import TypeAdapter, ValidationError

from ..contracts import Name, Snapshot, SourceField
from ..store import canonical, digest
from .contracts import TableTask
from .methods import MissingIdentityRole, default_methods
from .runtime import Result, Tool, run
from .tables import _check_flat, run_table


def _schema(snapshot, writable):
    return {"rows": len(snapshot.records), "writable": sorted(writable),
            "columns": {k: {"type": f.type, "role": f.namespace} for k, f in snapshot.fields.items()}}


def _execute(method, tables, params, scope, writable, remaining):
    target = getattr(params, "target", None)
    if target and (target not in writable or target in tables[0].fields):
        raise PermissionError("New field outside grant.")
    if method.edit_param:
        column = getattr(params, method.edit_param)
        if column not in writable or column not in tables[0].fields or tables[0].fields[column].namespace:
            raise PermissionError("Existing field outside grant.")
    additions = method.additions(tables, params) if method.additions else {}
    if not additions.keys() <= writable or additions.keys() & tables[0].fields.keys():
        raise PermissionError("Invalid new field.")
    bound = method.build(tables, params)
    effects = frozenset({"read_frozen", "transform"})
    if isinstance(bound, TableTask):
        if (bound.date_column and bound.date_column in tables[0].fields
                and tables[0].fields[bound.date_column].namespace):
            raise PermissionError("Cannot change an identifier.")
        result = run_table(bound, *tables, scope=scope, allowed=effects, writable=writable,
                           max_steps=remaining)
    elif isinstance(bound, Tool):
        data = {"tables": [t.model_dump(mode="json") for t in tables], "params": params.model_dump(mode="json")}
        result = run(tools=[bound], inputs=data, goal=bound.output, scope=scope, allowed=effects,
                     max_steps=remaining, accept=lambda v: v is not None)
    else:
        raise TypeError("A registered method must build a Tool or TableTask.")
    if result.status != "candidate" or method.output == "report":
        return result, None
    base = tables[0]
    fields = {**base.fields, **additions}
    if method.output == "subset":
        # A filter can discard rows, but cannot invent, change, reorder or duplicate them.
        source = iter(base.records)
        if any(not any(canonical(item["data"]) == canonical(row) for item in source) for row in result.value):
            return Result("blocked", "unexpected_change", result.trace), None
    elif method.output == "summary":
        fields = {"group": base.fields[params.group].model_copy(update={"path": ("group",)}),
                  "rows": SourceField(type="integer", path=("rows",))}
        if params.sum_integer:
            fields["sum"] = SourceField(type="integer", path=("sum",))
    else:
        changed = bound.date_column if isinstance(bound, TableTask) else None
        if len(result.value) != len(base.records) or any(
            canonical({k: row[k] for k in base.fields if k != changed}) !=
            canonical({k: v for k, v in record["data"].items() if k != changed})
            for row, record in zip(result.value, base.records, strict=True)
        ):
            return Result("blocked", "unexpected_change", result.trace), None
    derived = base.model_copy(update={"fields": fields, "records": [{"data": r} for r in result.value]})
    _check_flat(derived)
    return result, derived


def _catalog(methods):
    catalog = {}
    for method in methods:
        TypeAdapter(Name).validate_python(method.name)
        if ("inputs" in method.params.model_fields or method.name in catalog or method.name in {"finish", "review", "replan"}
                or not 1 <= method.arity[0] <= method.arity[1] <= 8):
            raise ValueError("Duplicate, reserved or invalid method.")
        if (method.edit_param and method.edit_param not in method.params.model_fields
                or len(set(method.detail_inputs)) != len(method.detail_inputs)
                or any(i not in range(method.arity[1]) for i in method.detail_inputs)):
            raise ValueError("Invalid method effect or input position.")
        for role in method.input_roles:
            TypeAdapter(Name).validate_python(role)
        if method.input_roles and (method.arity != (len(method.input_roles),) * 2
                                   or len(set(method.input_roles)) != len(method.input_roles)):
            raise ValueError("Input roles require fixed arity and unique names.")
        catalog[method.name] = method
    if not catalog:
        raise ValueError("No approved methods.")
    return catalog


class Workspace:
    def __init__(self, sources: Mapping[str, Snapshot], scope, writable, max_steps, methods=None, *,
                 allow_row_tables: bool = True):
        if (not 1 <= len(sources) <= 8 or not writable.keys() <= sources.keys()
                or type(max_steps) is not int or not 1 <= max_steps <= 32):
            raise ValueError("Invalid budget or scope.")
        if type(allow_row_tables) is not bool:
            raise ValueError("Invalid row table policy.")
        self.allow_row_tables = allow_row_tables
        self.tables = {}
        for name, table in sources.items():
            TypeAdapter(Name).validate_python(name)
            if name != table.source or len(table.fields) > 96:
                raise ValueError("Invalid source projection.")
            _check_flat(table)
            self.tables[name] = table.model_copy(deep=True)
        self.catalog = _catalog(default_methods() if methods is None else methods)
        self.scope = scope
        self.grants = {k: frozenset(v) for k, v in writable.items()}
        self.remaining = max_steps
        self.history, self.trace = [], []
        self.results, self.aggregate, self.seen = {}, set(), {}
        self.equivalent = {}
        self.role_checks = {}
        self.terminal = None

    def schema(self, handle):
        table = self.tables[handle]
        grant = self.grants.get(table.source, frozenset())
        return {**_schema(table, grant), "source": table.source,
                "new_names": sorted(grant - table.fields.keys()),
                "grain": "summary" if handle in self.aggregate else "detail"}

    def brief(self, handle, parent=None):
        """Only send the schema delta for row-preserving changes and subsets."""
        table = self.tables[handle]
        grant = self.grants.get(table.source, frozenset())
        inherited = self.tables[parent].fields if parent else {}
        fields = {k: f.type for k, f in table.fields.items() if k not in inherited or f != inherited[k]}
        roles = {k: table.fields[k].namespace for k in fields if table.fields[k].namespace}
        editable = sorted(k for k, f in table.fields.items() if k in grant and not f.namespace)
        return {k: v for k, v in {
            "rows": len(table.records), "inherits": parent, "columns": fields, "roles": roles,
            "new_names": sorted(grant - table.fields.keys()), "editable": editable,
        }.items() if v or k == "rows"}

    def _branch_hint(self, handle, parent):
        """Siblings never acquire each other's new columns, even within one turn."""
        for prev in reversed(self.history):
            other = prev.get("result")
            if other not in self.tables or other in self.aggregate or prev["inputs"][0] != parent:
                continue
            missing = self.tables[other].fields.keys() - self.tables[handle].fields.keys()
            if missing:
                return {"separate": {other: sorted(missing)},
                        "hint": "If needed together, redo one change on the other handle."}
        return {}

    def _compatible(self, handle, required):
        # Suggest by schema only. The planner must still choose the correct row scope.
        return [h for h, t in self.tables.items()
                if t.source == self.tables[handle].source
                and (h in self.aggregate) == (handle in self.aggregate)
                and all(k in t.fields and (not types or t.fields[k].type in types)
                        for k, types in required)][-4:]

    def feedback(self, event):
        """The model already has its arguments. Keep full evidence in the local trace."""
        msg = {"left": self.remaining}
        handle = event.get("result")
        if not handle:
            msg["error"] = event.get("correction") or event["reason"]
            if event.get("evidence"):
                msg["counts"] = event["evidence"][-1]["counts"]
                if msg["counts"].get("duplicates") and msg["counts"].get("not_evaluated"):
                    msg["hint"] = ("Repeated keys on the reference side prevented matching. Zero missing "
                                   "does not mean coverage. Preserve the requested base rows and key scope. "
                                   "If no authorized source can resolve the mapping, call review.")
                elif msg["counts"].get("empty_values"):
                    msg["hint"] = ("Some matched values are blank. Consider starting with the source "
                                   "that defines inclusion, then enriching it. Preserve the required scope.")
            return msg
        kind = event["output"]
        msg["ready"] = handle
        if kind == "report":
            msg["report"] = event.get("report_fields") or event["tool"]
            msg["next"] = "finish if complete"
        else:
            parent = None if kind == "summary" else event["inputs"][0]
            msg[kind] = self.brief(handle, parent)
            if parent:
                source = self.tables[handle].source
                added = sorted(self.tables[handle].fields.keys() - self.tables[source].fields.keys())
                if added and handle not in self.aggregate and set(added) != set(msg[kind].get("columns", {})):
                    msg["derived_columns"] = added
                if handle in self.equivalent:
                    msg["scope"] = "All rows retained. Continue without rechecking."
                elif kind == "table":
                    msg.update(self._branch_hint(handle, parent))
        if kind == "report" and len(self.history) >= 2:
            previous = self.history[-2].get("result")
            if previous in self.results and previous not in self.tables:
                msg["next"] = "Finish if complete. Otherwise perform the missing operation directly."
        evidence = event.get("evidence")
        if evidence and (external := evidence[-1]["counts"].get("external_parents")):
            msg["external_parents"] = external
            msg["hint"] = ("These prerequisite IDs never occur as nodes in the selected column. "
                           "Check the entity and key domain. External roots may be intentional.")
        if handle in self.role_checks:
            msg["role_check"] = self.role_checks[handle]
            msg["next"] = ("The selected key misses references. Check the requested entity. "
                           "Try a covering key if the references are internal.")
        if event.get("reused"):
            msg["reused"] = True
        if "observation" in event:
            msg["observation"] = event["observation"]
        return msg

    def stop(self, status, reason, value=None):
        if self.terminal is None:
            self.terminal = Result(status, reason, self.trace, value)
        return {"status": self.terminal.status, "reason": self.terminal.reason}

    def includes_rows(self, inputs):
        return any(h in self.tables and h not in self.aggregate for h in inputs)

    def valid_handles(self, inputs):
        return bool(inputs) and len(set(inputs)) == len(inputs) and set(inputs) <= self.results.keys()

    def finish(self, inputs):
        if self.terminal:
            return self.stop("blocked", "already_finished")
        if not self.valid_handles(inputs):
            return self.stop("blocked", "invalid_delivery")
        # A model's quote is supporting evidence only. It never grants access.
        if not self.allow_row_tables and self.includes_rows(inputs):
            return self.stop("blocked", "row_table_denied")
        if not self.history or not self.history[-1].get("result"):
            return self.stop("review", "incomplete_plan")
        for row in self.trace:
            row["deliverable"] = row.get("result_handle") in inputs
        value = self.results[inputs[0]] if len(inputs) == 1 else {k: self.results[k] for k in inputs}
        return self.stop("candidate", "verified_steps", value)

    def allowed(self, handle, method):
        table = self.tables[handle]
        grant = self.grants.get(table.source, frozenset())
        if method.edit_param:
            return sorted(k for k in grant if k in table.fields and not table.fields[k].namespace)
        return sorted(grant - table.fields.keys())

    def call(self, name, inputs, params, *, correct=False):
        if self.terminal:
            return self.stop("blocked", "already_finished")
        if self.remaining <= 0:
            return self.stop("review", "budget_exhausted")
        method = self.catalog[name]
        turn = len(self.history) + 1
        event = dict(tool=name, inputs=list(inputs), params=params)
        self.history.append(event)

        def reject(message):
            self.remaining -= 1
            event.update(status="review", reason="invalid_binding", correction=message)
            return {**event, "remaining": self.remaining}

        if (not method.arity[0] <= len(inputs) <= method.arity[1] or len(set(inputs)) != len(inputs)
                or not set(inputs) <= self.tables.keys()):
            return reject(f"Choose distinct inputs from {list(self.tables)}. "
                          "new_names are column targets. Reports cannot be inputs.")
        if any(i < len(inputs) and inputs[i] in self.aggregate for i in method.detail_inputs):
            return reject("A detail argument cannot use aggregated rows. Choose its upstream detail.")
        args = [self.tables[k] for k in inputs]
        grant = self.grants.get(args[0].source, frozenset())
        try:
            bound = method.params.model_validate(params)
        except ValidationError:
            return reject("Check the parameter names and types against the tool schema.")
        # Reject invalid proposals before building a tool. Never expand a grant.
        slot = method.edit_param or ("target" if "target" in method.params.model_fields else None)
        if slot and getattr(bound, slot) not in self.allowed(inputs[0], method):
            if not correct:
                return self.stop("blocked", "unauthorized_binding")
            return reject(f"Invalid {slot}. Allowed names: {self.allowed(inputs[0], method)}. "
                          "Use a granted name or skip this operation if unnecessary.")
        for i, roles in enumerate(method.field_roles):
            required = [(getattr(bound, r), types) for r, types in roles.items() if getattr(bound, r) is not None]
            for key, kinds in required:
                field = args[i].fields.get(key) if i < len(args) else None
                if not field or (kinds and field.type not in kinds):
                    compatible = self._compatible(inputs[i], required) if i < len(inputs) else []
                    hint = (f"Compatible schemas: {compatible}. Check row scope."
                            if compatible else "Prepare all required fields sequentially on one handle.")
                    return reject(f"Input {i} needs {key} ({kinds or 'any'}). {hint}")
        signature = digest([name, [self.equivalent.get(h, h) for h in inputs], bound.model_dump(mode="json")])
        if signature in self.seen:
            prior = self.seen[signature]
            if prior:
                # A just-verified unchanged subset may consume the same report as its parent.
                # Keep the original evidence and charge an attempt, never revive a failed call.
                previous = self.history[-2].get("result")
                if (method.output == "report" and previous in self.equivalent and previous in inputs):
                    self.remaining -= 1
                    event.update(status="candidate", reason="equivalent_inputs", result=prior, reused=True)
                    if method.report_fields:
                        event["report_fields"] = list(method.report_fields)
                    return {**event, "remaining": self.remaining, "output": method.output}
                return reject(f"Duplicate of {prior}. Advance to a different operation before delivery.")
            return reject("Previous attempt failed. Change the arguments or approach.")
        self.seen[signature] = None
        try:
            result, table = _execute(method, args, bound, self.scope, grant, self.remaining)
        except MissingIdentityRole:
            return reject("These inputs have no shared ID role. Matching names or values cannot establish "
                          "one. Reversing the inputs cannot help. Use a verified ID path if available. "
                          "If the required relationship cannot be established, call review.")
        except PermissionError:
            return self.stop("blocked", "unauthorized_binding")
        except ValueError:
            return reject("Incompatible fields or sources. Check identity roles, types and input order.")
        self.remaining -= max(1, len(result.trace))
        event.update(status=result.status, reason=result.reason, evidence=[
            {k: row[k] for k in ("tool", "preset", "usable", "counts")} for row in result.trace])
        for row in result.trace:
            self.trace.append({**row, "method": name, "origin": method.origin, "turn": turn,
                               "handles": list(inputs), "params": bound.model_dump(mode="json")})
        if result.status == "blocked":
            return self.stop("blocked", result.reason)
        if result.status == "candidate":
            if not result.trace or not result.trace[-1]["usable"]:
                return self.stop("blocked", "missing_evidence")
            handle = f"out{turn}"
            while handle in self.tables or handle in self.results:
                handle += "_"
            self.seen[signature] = handle
            self.results[handle] = result.value
            event["result"] = self.trace[-1]["result_handle"] = handle
            if table is not None:
                self.tables[handle] = table
                # Verified ordered subsets of equal length retain exactly the same rows.
                if (method.output == "subset" and len(table.records) == len(args[0].records)
                        and table.fields == args[0].fields):
                    self.equivalent[handle] = self.equivalent.get(inputs[0], inputs[0])
                if method.output == "summary" or inputs[0] in self.aggregate:
                    self.aggregate.add(handle)
                event["table"] = self.schema(handle)
            elif method.report_fields:
                event["report_fields"] = list(method.report_fields)
            if method.review_roles:
                note = method.review_roles(args, bound, event["evidence"][-1]["counts"])
                if note:
                    self.role_checks[handle] = note
            if method.observe:
                event["observation"] = method.observe(result.value)
        return {**event, "remaining": self.remaining, "output": method.output}
