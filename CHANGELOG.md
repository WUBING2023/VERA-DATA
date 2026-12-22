# Release history

## [0.10.0](https://github.com/WUBING2023/VERA-DATA/releases/tag/v0.10.0) · 2026-12-22

First public release of VERA-DATA by VERA AI. The version continues the research engine's 0.x series. The public source history begins here.

### Try it

- Inspect three synthetic sources from the [local workspace](docs/quickstart.md), Python or a [read-only MCP connection](docs/agent.md). The offline check expects 282 visits, including 91 with both records and 50 with neither.
- Run [eight data operations and a composed plan](examples/operations.py). The ordinary path and the research adapters have separate entry points.
- Reproduce a [role-sensitive lookup](docs/taxi.md) on 2,964,624 NYC taxi trips with a fixed plan, four local test identities, cell checks, lineage and replay.
- Recalculate [eight historical comparisons](docs/evaluation.md) offline, with separate coverage notes for four more studies. Read the [report and LaTeX sources](Report/README.md) in English and Chinese.

### Installation and compatibility

The source and wheel require Python 3.11 or later. The portable Windows x64 package includes its own runtime, local workspace, MCP support and offline checks. It is unsigned. The workspace currently uses Chinese. PostgreSQL and the research profiles are available through the Python distribution. Data files, paid inference and external benchmark environments are separate.

[Artifacts and verification](docs/reproduction.md) · [Third-party materials](NOTICE.md) · [License](LICENSE)
