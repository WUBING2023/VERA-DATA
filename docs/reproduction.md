# Install, check and rebuild VERA-DATA 0.10.0

**Research edition, 23 December.** The [new technical report](../Report/README.md), [public reference scores](standings.md) and [role diagnostic](role-context.md) accompany this source tree. Use a clean environment with this source or its research wheel for those commands. The files under the existing GitHub release below are the earlier version.


[Home](../README.md) · [Downloads](https://github.com/WUBING2023/VERA-DATA/releases/tag/v0.10.0) · [Quick start](quickstart.md) · [Evaluation](evaluation.md)

## Check a download

Use the files named below from the same GitHub Release. GitHub also creates its own source archives. Their bytes may differ from our explicitly packaged source zip.

| File | Contents |
|---|---|
| `VERA-DATA-0.10.0-windows-x64.zip` | Standalone Windows runtime, local workspace, MCP, demo and arithmetic |
| `VERA-DATA-v0.10.0-source.zip` | Source tree of the tagged commit, examples, tests, docs and reports |
| `vera_data_nexus-0.10.0-py3-none-any.whl` | Python application with declared dependencies and research entry points |
| `VERA-DATA-v0.10.0.pdf`, `VERA-DATA-v0.10.0-zh.pdf` | English and Chinese technical report |
| `VERA-DATA-0.10.0-windows-x64.zip.sha256` | SHA-256 line for the portable archive |
| [SHA256SUMS](https://github.com/WUBING2023/VERA-DATA/releases/download/v0.10.0/SHA256SUMS) | Six checksums, including the small checksum file |

Download `SHA256SUMS` and the files you need to one directory. In PowerShell select the desired filename, check for exactly one entry and compare.

```powershell
$name = 'VERA-DATA-0.10.0-windows-x64.zip'
$entry = @(Get-Content -LiteralPath .\SHA256SUMS | Where-Object { $_.EndsWith("  $name") })
if ($entry.Count -ne 1) { throw 'Missing or duplicate entry' }
$actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $name).Hash
if ($actual -ne $entry[0].Substring(0,64)) { throw 'SHA-256 mismatch' }
"Verified $name"
```

On Linux run `sha256sum -c SHA256SUMS` with all six files present. On macOS use `shasum -a 256 -c SHA256SUMS`. Check the source of the manifest too. No code-signing certificate is included. If the file differs, stop before launching it.

With a trusted source checkout and all seven assets in a single directory, you can also run the following cross-check. It verifies the six hashes, both copies of each PDF, the commit embedded in both archives, the application files in the wheel and every entry in the portable manifest. It reads the downloads without launching them.

```bash
python tools/check_downloads.py ./downloads
```

## Choose a verification level

**Arithmetic only.** From the source root with Python 3.11+, run `python -m vera_data scores --json`. This needs only the standard library. It verifies denominators and recomputes the historical contrasts from grouped evidence. See [the protocol](evaluation.md).

**Installed wheel.** In an empty folder beside the wheel, create an environment, activate it and install the package. On Windows use `.\.venv\Scripts\Activate.ps1`. In a POSIX shell use `. .venv/bin/activate`. Use the environment's Python directly if activation is unavailable.

```bash
python -m venv .venv
# Activate the environment before continuing.
python -m pip install ./vera_data_nexus-0.10.0-py3-none-any.whl
python -m pip check
python -I -m vera_data demo
python -I -m vera_data scores
nexus-local catalog
```

Expect seven matching values, zero source changes and no publication. This route checks the installed package away from a source checkout. To add MCP to an existing wheel installation use `python -m pip install "./vera_data_nexus-0.10.0-py3-none-any.whl[agent]"`.

**Full source tests.** In a second environment, from the unpacked source root, install the extended test dependencies. You can constrain these versions on Windows x64 with Python 3.12 by adding `-c packaging/test-windows-py312.txt` to the first command. The [constraints](../packaging/test-windows-py312.txt) record a tested environment and are platform-specific.

```bash
python -m pip install ".[test,agent,bench,connectors,whiterabbit]"
python -m pip check
python -m pytest -q
python -m examples.operations
python examples/visit_audit.py
python examples/agent_client.py
python -m nexus.bench list
```

- The [operation checks](../examples/operations.py) exercise eight tools and one composed plan on synthetic sources. The examples supply the plans.
- The [visit audit](../examples/visit_audit.py) reads the records a second way. Compare its JSON to [visit-result.json](visit-result.json).
- The [MCP client](agent.md) checks the counts and verifies that a changed snapshot is blocked. The server uses the same local Python interpreter.
- The last command lists eight research profiles. It neither downloads third-party tasks nor spends a model budget.
- To run a real public file with the approval API, follow [the NYC TLC exercise](taxi.md). It has a larger memory and temporary storage footprint than the demo.

Run tests with no production secrets, model endpoints or live database registrations in the environment. External database access, live paid inference and benchmarking on full external corpora require separate verification. Tests use local fixtures where external services would be required.

## Build the Python distribution

Run from a clean source tree with Python 3.11 or later. This release was built on Windows with Python 3.12.4, build 1.5.0 and setuptools 82.0.1. Dependency ranges live in [pyproject.toml](../pyproject.toml). The [requirements file](../requirements.txt) lists the core dependencies alone.

```bash
python -m pip install build
python -m build --wheel
```

The console scripts are `vera-data` and `nexus-local`. The Python wheel is platform-independent, but some dependencies need native wheels. The [CLI](../src/nexus/studio/cli.py), [governed API](../src/nexus/api.py) and [Python examples](../examples) show the supported interfaces.

## Build the Windows portable kit

Use a clean checkout of the tag with Git, the .NET Framework x64 compiler, PowerShell, Python and uv. The tested uv version was 0.8.22. The installer-free kit has its own [pinned requirements](../packaging/windows/requirements.txt). Use an empty local build directory. First build the wheel above. Download [the official CPython 3.14.11 x64 embeddable archive](https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip) into it. The builder verifies its SHA-256 against `52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964`.

```powershell
$work = Join-Path $PWD 'build\portable'
$rev = git rev-parse HEAD
.\packaging\windows\build.ps1 -OutputFolder "$work\host"
uv pip install --target "$work\base\packages" --python-version 3.14 --python-platform x86_64-pc-windows-msvc --no-deps --only-binary :all: --default-index https://pypi.org/simple -r .\packaging\windows\requirements.txt
python research/package_studio.py build --runtime "$work\base" --launcher "$work\host\Nexus.exe" --commit $rev --wheel dist/vera_data_nexus-0.10.0-py3-none-any.whl --embed "$work\python-3.14.11-embed-amd64.zip" --output dist/VERA-DATA-0.10.0-windows-x64.zip
python research/package_studio.py check dist/VERA-DATA-0.10.0-windows-x64.zip
```

To check a fully extracted tree, pass its `Nexus` directory to `check`. Inspect `runtime/build.json` for the commit, wheel digest, Python digest and dependency inventory. `runtime/SHA256SUMS` covers the selected files. The builder checks each copied package file against its RECORD entry and carries dependency licenses. It excludes research adapters, the PostgreSQL driver, installer scripts and tests. The portable checks do not require a separate Python installation. A local build's compiler metadata and wheel timestamps may produce different bytes.

## Figures and reports

`python tools/figures.py` regenerates the four desktop and four mobile diagrams from the distributed examples and comparisons. A generated cover illustration is stored separately. The [LaTeX build](../Report/README.md) uses the report's own vector sources. Compare a local run at the level of values, named conditions and validated outputs. Use the published checksums for downloaded files.


## Reproduce the 23 December research revision

The released v0.10.0 files above predate the research CLI, two-month data check and new paper. Use the accompanying source tree for [the public score comparison](standings.md), [the two-month field check](taxi.md) and [the paper build](../Report/README.md). Prebuilt distribution checks apply only to the named release. The research revision keeps its own Git revision and checksums.
