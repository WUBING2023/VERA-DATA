# How a question becomes a dataset

[Home](../README.md) · [Quick start](quickstart.md) · [Local agent](agent.md) · [Study design](evaluation.md)

A join can preserve every row and still assign a defect to the wrong factory. The engine keeps three decisions separate. Which fields are available? What do they mean for this request? Who can receive the result?

![Nexus engine](figures/engine-en.svg)

## Data and responsibility

| Layer | What remains available | What can change |
|---|---|---|
| Raw sources | Approved columns, native keys, source versions and file locations held by the host | A refreshed file or an updated table creates new evidence |
| Semantic foundation | Field roles, units, scoped rules, relations and reviewed meanings | A change in scope or meaning can require review or revalidation |
| Curated datasets | A version of the output, quality findings, lineage and a manifest | A corrected output is a new version with its own approval |

Nexus can inspect structure, measure collisions and check output values. A table alone may never establish whether an identifier denotes a parent company or an actual factory. A person can supply that fact. Approval to release the dataset is a separate role.

## Eight operations

The [router](../src/nexus/algorithms/routing.py) provides hints. Eligible tools depend on the workspace and the task. [Local plans](../src/nexus/harness/local.py) operate on registered handles and permitted fields. The [ordinary execution path](../src/nexus/harness/ordinary.py) also handles typed user requests without loading research cases.

| Operation | Example of an executed calculation | What to verify | Related study and adapter |
|---|---|---|---|
| Seek | Rank a tracking number against shipment IDs | How many IDs overlap, which scope the key covers, and whether it is unique | [LakeBench](../src/nexus/bench/seek.py) |
| Clean | Parse a quantity such as `1,250.00` | Sign, precision, unit and the scope of the edits | [AutoDCWorkflow](../src/nexus/bench/clean.py) |
| Fuse | Reconcile three inspection labels | A disagreement without a majority should remain unresolved | [MaDI-Bench](../src/nexus/bench/fuse.py) |
| Link | Match entities across two batches | Name alone can be insufficient. Check types and distinct identifiers | [KGI-Bench](../src/nexus/bench/link.py) |
| Investigate | Combine received purchases with a regional lookup | Missing and duplicate records, lookup identity and per-region totals | [DataAgentBench](../src/nexus/bench/investigate.py) |
| Query | Rank stores by sales | Keep tied winners and use the requested grouping | [BIRD Dev](../src/nexus/bench/query.py) |
| Build | Compare synchronization runs | Missing jobs, failed jobs and pending jobs require different results | [ELT-Bench++](../src/nexus/bench/build.py) |
| Curate | Compare source coverage against example target questions | State the proxy and the downstream population it represents | [DataPrep-Bench](../src/nexus/bench/curate.py) |

The last column links to [research profiles](../src/nexus/bench/__main__.py) with their own inputs and scoring processes. A workspace plan can combine operations across rows. Its tools come from the [operation catalog](../src/nexus/algorithms/routing.py) and workspace permissions. The agent has no access to the specialist profiles through that catalog. See the [eight comparisons](evaluation.md#recalculate-the-comparisons) for their study conditions.

Run `python -m examples.operations` from the installed source tree. The [nine synthetic examples](../examples/operations.py) supply explicit plans, run real operators, verify the results and check that sources are unchanged. The last example cleans quantities before comparing vendor totals. This checks how the tools compose. It does not evaluate a model's choice of tools. Individual research systems may require additional indexes, classification features or models.

## Interfaces

| Entry point | Inputs and result | Boundary |
|---|---|---|
| `nexus-local open` | Local workspace, source inspection and preview | Loopback service. The initial data are synthetic |
| `nexus-local ask` | Question plus optional registered configuration, snapshot and typed measure | Returns a JSON status and a bounded result. A non-candidate yields exit code 2 |
| `python -m nexus --catalog` | Lists the eight operations and available tools | No data is opened by this command |
| `python -m nexus.bench list` | Lists specialist profile contracts | Source and wheel only. Separate from the workspace |
| `nexus-local mcp` | Client over standard input/output, approved registration and preview allowance | No shell, arbitrary SQL or release tool |
| `nexus.api.create_app` | A host supplies registries, actors, standards, file limits, planner and state | The deployment owns identity, storage, network isolation and secret handling |

For a direct Python call after installation, start with the built-in example.

```python
from vera_data.demo import run

result = run()
print(result["status"], result["answer"]["with_both"])
print(result["source_writes"], result["published"])
```

Expected output is `candidate 91` followed by `0 False`. See the [demo implementation](../vera_data/demo.py) for creation of an isolated session. [The taxi example](../examples/nyc_taxi.py) demonstrates the governed API in process with data from two files.

### Governed runs

Implement a host with [Settings and Actor](../src/nexus/api.py), approved [source and target contracts](../src/nexus/contracts.py) and a durable state location. Use a trusted application boundary. Never expose test credentials or bind the local desktop server as an organizational service.

1. Submit `POST /v1/runs` with a requirement and registered source references. Optional fields include `standard_ref` and `purpose_ref`. Check `GET /v1/runs/{run_id}`.
2. Review evidence and any open questions. Post scoped answers through `/v1/runs/{run_id}/clarifications`. Use the current plan digest and revision. A mapping decision and a release decision have distinct schemas at `/v1/runs/{run_id}/decisions`.
3. For a release, the approver binds the version, content digest and purpose. Use `GET /v1/datasets/{dataset}/versions/{version}/artifacts/{kind}` as the intended recipient with the approved purpose. Inspect the manifest and verify the data and lineage digests.
4. Use `GET /v1/runs/{run_id}/audit` to inspect decisions and `POST /v1/runs/{run_id}/replay` to check a frozen execution. Changing the inputs is a new computation.

### Automation and review

With a configured [dataset builder](../src/nexus/dataset_builder.py), `POST /v1/dataset-builder` accepts a requirement, `purpose_ref` and a mode. These policies belong to the governed service. The single-user desktop exposes local operations and previews.

| Mode | Decision policy |
|---|---|
| `autonomous` | Advance eligible work when definitions and evidence suffice. Missing facts and safety checks still apply |
| `expert` | Route unresolved choices for review, retain evidence and incorporate scoped corrections |
| `strict` | Require confirmation under stricter controls. A configured strict purpose takes precedence over a client preference |

[Continuity](../src/nexus/dataset_continuity.py) and [corrections](../src/nexus/dataset_corrections.py) record the affected results and handle new source versions. [Local rule review](../src/nexus/harness/rulebook.py) stores approved policies. The presence of a matching name alone is insufficient to prove the rule still applies.

### Optional model

Offline examples need no key. For a local, Chat Completions-compatible endpoint set `NEXUS_MODEL_BASE_URL`, `NEXUS_MODEL` and `NEXUS_MODEL_API_KEY` in the host environment. The base is the service root, such as `http://127.0.0.1:8000/v1`. The client appends `/chat/completions`. Then opt in with `nexus-local ask "..." --local-model` or `nexus-local open --local-model`. Do not combine a typed measure with `--local-model`.

The local planner requires a loopback host. A local relay can still forward requests elsewhere. Confirm authorization for the question, catalog and feedback before enabling it. A server integration can separately configure HTTPS through [ChatModel](../src/nexus/model.py). Research billing configuration is independent. Neither setup is needed to inspect the reported scores.


## Measure candidate disagreements

For two field roles that refer to the same dictionary, the [pair diagnostic](../src/nexus/algorithms/role_impact.py) reports which fraction of pairs a reversal would change and how much of the change remains visible after aggregation. The [two-month example](taxi.md) demonstrates a CLI check and an independent SQL implementation. A release still requires the authorized business definition, plan and recipient. The CLI operates on a projection the user can already read. It does not expand the host's grants.
