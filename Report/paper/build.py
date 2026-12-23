"""Build both paper editions from local files. No shell escape or model requests."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"
PROBLEMS = ("Missing character:", "Overfull ", "LaTeX Warning: Reference",
            "LaTeX Warning: Citation", "There were undefined references",
            "Label(s) may have changed", "Rerun to get outlines right",
            "There were multiply-defined labels", "Package balance Warning:")


def build(lang):
    executable = shutil.which("xelatex")
    if not executable:
        raise SystemExit("XeLaTeX is required. Refer to Report/README.md.")
    env = {**os.environ, "SOURCE_DATE_EPOCH": "1797984000", "FORCE_SOURCE_DATE": "1"}
    tex = f"paper-{lang}.tex"
    for _ in range(3):
        run = subprocess.run([executable, "-no-shell-escape", "-interaction=nonstopmode",
                              "-halt-on-error", "-file-line-error", "-output-directory=build", tex],
                             cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
        lines = run.stdout.decode("utf-8", errors="replace").splitlines()
        if run.returncode:
            raise SystemExit("\n".join(lines[-24:]))
    log = (BUILD/f"paper-{lang}.log").read_text(encoding="utf-8", errors="replace").splitlines()
    bad = [line for line in log if any(needle in line for needle in PROBLEMS)]
    if bad:
        raise SystemExit("\n".join(bad))
    print(next(line for line in lines if "Output written" in line))


if __name__ == "__main__":
    BUILD.mkdir(exist_ok=True)
    subprocess.run([sys.executable, "-B", "paired_tables.py", "--check"], cwd=HERE, check=True)
    for edition in ("en", "zh"):
        build(edition)
