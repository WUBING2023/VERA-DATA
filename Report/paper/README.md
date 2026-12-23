# Evidence and limits

Use [the report guide](../README.md) for compilation and [the scoring guide](../../docs/standings.md) to verify the public record. This directory contains the source of the 23 December 2026 technical report. It is not a claim that one frozen build ran all eight studies.

| File | Contains | What it can verify |
|---|---|---|
| [evidence.json](../../vera_data/evidence.json) | Original release task counts, summaries and controls | Eight historical arithmetic contrasts. The prior CSV remains unchanged. |
| [standings.json](../../vera_data/standings.json) | Public score rows and local outcome counts | Two numerical insertion positions, trial weighting, error counts, cohort definitions and versions |
| [paired.json](paired.json) | Third-party submission totals by DAB dataset and four BIRD methods by database | Correctness and gaps on shared scoring units. Each BIRD array uses the field order declared inside the file. |
| [decision-flows.json](decision-flows.json) | Counted execution routes, partitioned BIRD changes and source revisions | First-query arithmetic and the concentration of changes in exposed development examples |
| [supplement.json](supplement.json) | Secondary measures, published references, input SHA-256 and historical costs | P4 agreement on all tasks, exact differences, controls, fixed plans and input scope. The budget arrays contain input tokens, output tokens and micro-CNY. |
| [role-impact.json](../../docs/role-impact.json) | Counts and raw-file hashes from two months | The three discrepancy numerators per resolution, each checked with a second SQL implementation |
| [icu-stays.json](../../docs/icu-stays.json) | eICU unit-stay counts, source hashes and local API audit | [Three aggregation rules](../../docs/icu-stays.md) and two independent readers. The 434,660 lab rows overlap the historical scale run. |
| [fixture-roles.json](../../docs/fixture-roles.json) | Verified counts and sufficient frequency tables for the second source | Observed role changes, conservation of totals and exact mean distances under fixed group sizes |
| [recalculate.py](recalculate.py) | Offline arithmetic | Rejects drift in pinned inputs. `--json` emits the details used in the paper. |
| [check_pdfs.py](check_pdfs.py) | Typeset PDF cross-check | Checks all eight rows in both languages against the computed reference pairs |
| [paired_tables.py](paired_tables.py) | Typesets both parts of Table 5 | Run `--check` to verify without rewriting. |
| [audit_runs.py](audit_runs.py) | Optional private-holder verification | Compares 270 action logs and 1,534 Dev decisions against the published counts. No model calls. |

No source credentials, private prompts, unrestricted database rows or benchmark answer files are included. The aggregate DAB action order tests which query survived and how a validator judged it. It cannot tell us what an independently sampled one-step agent would do. The paired BIRD rechecks include two database vintages. Reusing candidate SQL cannot establish fresh generation performance. The two numerical placements are hypothetical. The sensitivity analysis recalculates a difference after omitting each dataset in turn, leaving the reported full scores intact.

### Authorized archive holders

The aggregate package is sufficient for all default checks. An authorized maintainer with the unchanged historical handoff may additionally run the following command locally. Point `--dab` at the directory containing `prespecified.json` and `r19.34-t1` through `r19.34-t5`. Point `--bird` at the directory containing the R47 identity prediction file and score ledger. The script checks prediction and verdict hashes, checks per-question action selection, and pairs original and selected judgments by identifier. It does not require the private files to be in the Git tree.

```bash
python Report/paper/audit_runs.py --dab PATH_TO_R19_34 --bird PATH_TO_R47
```

### Scope of reconstruction

The DAB decision audit and BIRD selection audit use historical artifacts. The current source differs from the original wheels. The paper never treats either as a re-run of the latest system. The two role interventions and independent SQL checks are newly executed. The soccer study uses BIRD data, without the task split or labels. It contributes no additional BIRD successes. The 4,821,725 fixed-plan rows overlap January's taxi file and must not be added to the two-month 5,972,150 trips. Reproduction of externally controlled benchmark inference, generator budgets or private releases requires access to the corresponding authorized inputs.
