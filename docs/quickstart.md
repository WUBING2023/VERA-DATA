# Your first workspace

[简体中文](quickstart.zh-CN.md) · [Home](../README.md) · [Agent instructions](agent.md)

Start with the included visit data. This tests a real local join without granting access to your own files. The browser UI is currently in Chinese. The two `vera-data` commands print English summaries.

## Start on Windows

1. Download [the x64 portable archive](https://github.com/WUBING2023/VERA-DATA/releases/download/v0.10.0/VERA-DATA-0.10.0-windows-x64.zip). [Check SHA-256](reproduction.md#check-a-download). The executable is unsigned. Follow the policies of your device administrator.
2. Extract the whole archive to a short local path. Double-click `Nexus.exe` in the extracted `Nexus` folder. The process runs locally and opens a browser tab. Keep the session link private.
3. Select **试试提问** (examples), choose the question about lab records and follow-ups and edit it as shown below. The arrow on the right submits it.
4. Quit from **本机工作区** (local workspace) or the notification area. Closing the tab alone can leave the service running.

In PowerShell in this folder, use `.\VERA-DATA.cmd demo` and `.\VERA-DATA.cmd scores` for the English checks. Use `.\Nexus.cmd` wherever the following examples use `nexus-local`. For a failed browser launch, run `.\Nexus.cmd open --no-open` and open the printed local URL yourself.

## Start with Python

Use Python 3.11 or later and a fresh environment. From the [unpacked source](https://github.com/WUBING2023/VERA-DATA/releases/download/v0.10.0/VERA-DATA-v0.10.0-source.zip), run these commands. A normal installation downloads the declared Python dependencies.

```bash
python -m pip install .
vera-data demo
nexus-local open
```

You can also install the downloaded wheel instead of installing from source.

```bash
python -m pip install ./vera_data_nexus-0.10.0-py3-none-any.whl
```

### Ask and verify

Paste this question in the input at the bottom.

> 东院区的门诊登记中，检验记录和随访登记两者都有、两者都没有的各有多少？

The question asks how many East campus visits have both a lab record and a follow-up, and how many have neither. A visit counts once, even if it has multiple records of either kind. The counts describe visits, not distinct people or clinical outcomes.

| Count | Expected |
|---|---:|
| Visits selected from 720 | 282 |
| Both | 91 |
| Lab only | 85 |
| Follow-up only | 56 |
| Neither | 50 |
| Raw lab and follow-up rows in scope | 258 and 176 |

The four groups sum to 282. Open **计算依据与数据版本** for input identifiers and how the calculation was checked. **保存候选预览** saves the visible preview locally. The preview may be truncated. No release approval is implied by a preview.

To repeat this with the same working files, choose a new folder name once and reopen that configuration thereafter.

```bash
nexus-local init visits
nexus-local catalog --config visits/workspace.json
nexus-local ask "按科室统计检验记录条数" --config visits/workspace.json --preview 6
nexus-local open --config visits/workspace.json --preview 6
```

The third command counts lab records for all sites by department. Expect six rows totaling **676**. The synthetic workspace uses a SQLite database, CSV lookup tables, a CSV detail file and an NDJSON detail file. Removing the campus filter changes the population. The unchanged files can be opened again without calling `init`.

## Bring a small file

- Start `nexus-local open` without a configuration. Choose **接入数据** and select permitted UTF-8 CSV or TSV files. Verify the headers, selected columns and any declared keys. The browser sends selected file contents to the local process. The active projection keeps the selected columns. Exclude sensitive information before choosing files.
- The browser import is bounded to eight files, 4 MiB combined UTF-8 content, 96 columns and 10,000 data rows per file, with a combined 240,000-cell limit. These are interactive limits. The separate [taxi case](taxi.md) configures a columnar connector directly.
- For a trusted SQLite file use `nexus-local open --database ./orders.sqlite`. Select tables and fields before asking a question. A primary key identifies a record in one table. Mark columns as related only when they refer to the same business identifier within the same scope.
- Download a registration if you want to reopen a file workspace. Keep the configuration beside the source files it names. Treat the registration as sensitive. Check the file and every location before opening someone else's registration.
- For an existing approved configuration run `nexus-local open --review ./workspace.json`. To open it directly, use `nexus-local open --config ./workspace.json --preview 5`. A separate `--source-preview 2` enables up to two raw rows. For your own sources both limits default to zero. Limit output deliberately. Row limits do not anonymize data.

Use a read-only database account for PostgreSQL. The Python installation needs `python -m pip install ".[connectors]"` from source. Provision a connection in the host environment as `NEXUS_PG_<ALIAS>`. Use `nexus-local setup ./workspace.json` to select allowed tables. The portable archive excludes the PostgreSQL driver.

## When a result needs review

Check the snapshot and the unit of analysis before changing the question. If identifiers are only unique within a site, include that scope. If a source changed, reopen it, inspect the approved fields, and recalculate. A blocked response cannot be treated as an empty result. The local interface supports bounded operations. A complex request may need an explicitly defined metric or a configured model.

[Approved model configuration and interface boundaries](engine.md) · [Independent demo source](../vera_data/demo.py)
