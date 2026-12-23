# Which assignments disappear when we aggregate?

[Home](../README.md) · [Taxi study](taxi.md) · [Source counts](fixture-roles.json) · [Method](../Report/README.md)

An identifier can point to a valid team whether it denotes the home or the away side. This read-only audit measures how much of a reversal is observable. A data owner or source definition still decides which interpretation is right. No approval is inferred from the result.

## Try the operation with a small, synthetic file

Save the following as `moves.csv`. Each row is a count of shipments between two sites, by period. The two sites use a common directory.

```csv
period,origin,destination,loads
A,10,20,8
A,20,10,7
B,20,10,1
```

```bash
python -m vera_data roles moves.csv --left origin --right destination --count loads --by period
```

All 16 loads change direction. Ignoring the period gives eight loads in each direction, so the reported joint and marginal distances are zero. Keeping the two periods gives one unmatched unit in each, or 2/16 = **12.50%**. This is a discrepancy between candidate plans. It is not an estimate of how often your system makes mistakes.

Use `--by` more than once to retain several authorized columns. Omit `--count` for unaggregated records. The input is UTF-8 CSV, with unique headers. Labels are compared as strings, so leading zeros are significant. Nulls need an explicit category or resolution. The implementation counts at most 250,000 nonempty (context, left, right) cells. It stops on overflow and does not return a partial sample. The output includes a source digest and aggregate counts only. Use `--json` to retain integer numerators. The source must already be authorized locally. The command does not grant access or certify a definition.

## A second source, with a control for group size

We used [the BIRD team's Dev 20251106 data card](https://huggingface.co/datasets/birdsql/bird_sql_dev_20251106/tree/3c11fb193e5439b338e23677fa0aae11e8b85db9). Obtain the SQLite package from that card under its terms and point the script at `european_football_2.sqlite`. No database, questions, predictions, reference queries, or user identifiers are bundled. The script checks the source SHA-256 before opening an immutable read-only connection. It checks the hash again after use.

```bash
python examples/fixture_roles.py PATH_TO/european_football_2.sqlite
python Report/paper/recalculate.py --json
```

Required SHA-256: `f72f5c9b990371417288a67b27a02e601ef904d45525c2c9f7931fb01001c536`. The older file with the same name has different contents. A digest mismatch stops this experiment. See [the check](../examples/fixture_roles.py) and [counter implementation](../src/nexus/algorithms/role_impact.py).

We exchanged `home_team_api_id` and `away_team_api_id` while keeping `home_team_goal` attached to its role. All **25,979** records still match valid records in the 299-team dictionary. The total number of home goals is 40,127 for both plans. The totals for 1,425 of 1,481 league–season–team groups change. This is an intervention on the source. It does not improve or otherwise modify the BIRD execution score.

![Comparing observed fixture rounds with a size-preserving null model](../Report/paper/fig/fixture-rounds.svg)

| Context retained in both plans | Groups | Row changes | Joint TV numerator | Single-team TV numerator |
|---|---:|---:|---:|---:|
| None | 1 | 25,979 | 145 | 10 |
| League and season | 88 | 25,979 | 379 | 14 |
| League, season and round | 3,060 | 25,979 | 25,979 | 25,979 |

Divide each numerator by 25,979. In each real round the home and away teams are disjoint. Even a random assignment to small rounds will produce some separation. We therefore also calculate the exact mean under a uniform reassignment within each league and season, fixing each round size. It permits invalid match schedules to isolate the effect of the sizes. The expected distances are **97.27% joint** and **68.42% marginal**. The additional information in real rounds is much clearer for the single-team measurement (31.58 points) than for the pair (2.73 points).

The `size_control` histograms contain tuples `[N, k, a, b, multiplicity]`. Within a league and season, `N` is the number of fixtures and `k` the number in one round. For marginal TV, `a` and `b` count one team in its two roles. For joint TV they count a directed fixture pair and the reverse. Only categories with positive `a` can contribute to the positive excess. Multiplicity combines identical terms across teams or pairs and rounds. The example computes the positive part directly. The offline report check uses the equivalent absolute difference and signed mean. Tests exhaustively enumerate small draws without replacement.

The aggregate study cites J. Li et al., [BIRD](https://papers.neurips.cc/paper_files/paper/2023/hash/83fc8fab1710363050bbd1d4b8cc0021-Abstract-Datasets_and_Benchmarks.html), NeurIPS 2023. [Source terms](https://creativecommons.org/licenses/by-sa/4.0/) apply to the original dataset. The file `fixture-roles.json` is a derived aggregate of the two named tables, shared under the same terms.
