# Contributing to VERA-DATA

[Setup](docs/reproduction.md) · [Architecture](docs/engine.md) · [Research results](docs/evaluation.md) · [Security](SECURITY.md)

Start from the current `main` branch. Keep a pull request focused on one change and include a small example that another contributor can run. For bugs, give the operating system, Python version, exact command, expected output and observed output. Use synthetic inputs. Follow the [private reporting guidance](SECURITY.md) for sensitive issues.

## Choose the relevant checks

- **Documentation.** Update the [English](README.md) and [Chinese](README.zh-CN.md) introductions together if a shared claim or command changes. Preview links and figures at phone width. From the source root with Python 3.11+ and pytest installed, run `python -m pytest -q tests/test_release_docs.py`.
- **Engine or tool.** Include an example with a known output and a case where the operation must stop or ask for clarification. Exercise the affected tests and follow the [source checks](docs/reproduction.md#choose-a-verification-level). For changes to data access, include the behavior for an unauthorized caller.
- **Research.** Run `python -m vera_data scores --json` to check the published arithmetic offline. Cite the study revision, split, metric, denominator, comparison system and inference budget. Describe reused data, tuning, missing predictions and timeouts. Keep a new run separate from the historical comparison. See [reporting and submissions](docs/evaluation.md#reporting-and-submissions).

## Before opening a pull request

Review the diff for machine-specific paths, logs, credentials, model messages and third-party data. Include only material you have permission to share. Check the [license](LICENSE) and [third-party notices](NOTICE.md). List the checks you ran and describe anything you could not verify.
