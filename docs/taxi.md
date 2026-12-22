# Two meanings for one zone table

[Home](../README.md) · [Program](../examples/nyc_taxi.py) · [Recorded aggregates](taxi-result.json)

The [New York City Taxi and Limousine Commission](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page) publishes a zone dictionary for both ends of a trip. In January 2024, **150,203** yellow taxi trips went from Queens to Manhattan and **76,535** went in the opposite direction. Reversing the keys would reverse this finding while keeping perfect lookup coverage.

<picture>
  <source media="(max-width: 760px)" srcset="figures/taxi-mobile-en.svg">
  <img src="figures/taxi-en.svg" alt="True origin and destination flows in January 2024 and the result of reversing the keys.">
</picture>

## Reproduce it

Download the two original files to a folder called `tlc`. Leave the names unchanged. Consult the provider's terms. No trip records are distributed here.

| File | SHA-256 of the evaluated revision |
|---|---|
| [yellow_tripdata_2024-01.parquet](https://d37ci6vzurychx.cloudfront.net/trip-data/yellow_tripdata_2024-01.parquet) | `c4d59da7bbc8abaeeeb1727947ee93d9891a71acb42854bd80db1571b2030510` |
| [taxi_zone_lookup.csv](https://d37ci6vzurychx.cloudfront.net/misc/taxi_zone_lookup.csv) | `1a99e105092230f8620f301edcca7f80d3080642ff404d28ed957d3fa222c8ed` |

In a fresh Python environment at the root of the source distribution, run the following. Use a location with room for temporary Parquet outputs and a replay. For a much smaller first check, use [the visit example](quickstart.md).

```bash
python -m pip install ".[taxi]"
python examples/nyc_taxi.py ./tlc > taxi-observed.json
python -c "import json, pathlib as p; read=lambda f:json.loads(p.Path(f).read_text(encoding='utf-8-sig')); assert read('taxi-observed.json')==read('docs/taxi-result.json'); print('All fields match')"
```

Use a UTF-8 terminal, such as PowerShell 7 or a POSIX shell, when redirecting JSON. The script checks both source hashes before and after the run. If an upstream file is revised, a hash error is the expected behavior. Use the cited revision to compare with these results. Record a new study for a new input.

## What is checked

1. A documented, fixed plan maps `PULocationID` to pickup and `DOLocationID` to drop-off, each against `LocationID`. An input row number identifies a trip for this frozen file. It has no meaning across other versions.
2. The in-process API receives separate test identities. It requests mapping review, executes the approved plan, and checks the recipient and purpose against a separate release decision.
3. An independent Python reader streams the original trip file with PyArrow and uses a dictionary read from the CSV. It compares the output identifier and both zone names in source order. A row count alone would miss a swapped role.
4. The script checks the content hashes and number of lineage rows, then asks the service to replay the frozen plan. Four negative checks cover access before approval, self-approval, a different reader and a different purpose.
5. The program counts trips for which the two names differ. This measures how many would change under a role swap. The wrong mapping is a counterfactual. It is never distributed.

| Check | Expected result |
|---|---:|
| Input trips, distinct output identifiers and lineage rows | 2,964,624 each |
| Lookup rows | 265 |
| Resolved zone values | 5,929,248 |
| Checked cells | 8,893,872 |
| Trips with any mismatch | 0 |
| Trips affected by a role swap | 2,803,858 |
| Denied operations | 4 of 4, HTTP 403 |
| Frozen replay | Matches, zero model requests |

The chart shows five boroughs. The full matrix retains EWR, N/A and Unknown as well. The program uses the complete January file, with no extra date or fare exclusions. The test validates a known definition, local enforcement and deterministic processing. It does not measure unaided role discovery or an independent human review. Test identities and outputs live inside a temporary local run. The release decision has no effect on an external system.
