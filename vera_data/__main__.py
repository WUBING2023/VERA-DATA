"""Small entry point. The score path only needs the Python standard library."""
import argparse
import json


def main(argv=None):
    parser = argparse.ArgumentParser(prog="vera-data", description="VERA-DATA local checks")
    sub = parser.add_subparsers(dest="command", required=True)
    for command, help_text in [
        ("scores", "Recompute the published aggregate comparisons without model or data access."),
        ("demo", "Generate a synthetic workspace and independently check the engine's answer."),
    ]:
        sub.add_parser(command, help=help_text).add_argument("--json", action="store_true")
    options = parser.parse_args(argv)
    if options.command == "scores":
        from .scores import run, show
    else:
        from .demo import run, show
    try:
        result = run()
    except ModuleNotFoundError as exc:
        parser.error(f"Missing {exc.name}. Install the package first with python -m pip install .")
    if options.json:
        print(json.dumps(result, indent=2, ensure_ascii=True, allow_nan=False))
    else:
        show(result)


if __name__ == "__main__":
    main()
