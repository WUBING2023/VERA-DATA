"""Build a deterministic, allowlisted Type 3 solver archive from the VERA-DATA checkout."""
from hashlib import sha256
from pathlib import Path
import sys
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def build(path):
    files = {name: (HERE / name).read_bytes()
             for name in ("README.md", "run.py", "database.py", "requirements.txt")}
    files["LICENSE"] = (ROOT / "LICENSE").read_bytes()
    for name in ("nexus/__init__.py", "nexus/algorithms/__init__.py"):
        files[name] = b""
    for name in ("sql_checks.py", "schema_retrieval.py"):
        key = "nexus/algorithms/" + name
        files[key] = (ROOT / "src" / key).read_bytes()
    files["SHA256SUMS"] = "".join(f"{sha256(data).hexdigest()}  {name}\n"
                                    for name, data in sorted(files.items())).encode()
    with ZipFile(path, "x") as z:
        for name, data in sorted(files.items()):
            z.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    print(sha256(path.read_bytes()).hexdigest(), path)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
