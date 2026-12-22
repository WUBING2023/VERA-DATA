"""Verify a full VERA-DATA download without extracting it or executing its code."""
from __future__ import annotations

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path, PurePosixPath
import re
from zipfile import ZipFile


def require(ok, message):
    if not ok:
        raise ValueError(message)


def manifest(raw):
    result = {}
    for line in raw.decode("utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([a-zA-Z0-9._-]+)", line)
        require(match, "Malformed checksum line")
        digest, name = match.groups()
        require(name not in result and name not in {".", ".."}, "Duplicate or unsafe entry")
        result[name] = digest
    return result


def file_hash(file):
    require(file.is_file() and not file.is_symlink(), f"Expected regular file: {file.name}")
    with file.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def blob(z, name, limit=16 * 1024 * 1024):
    info = z.getinfo(name)
    require(info.file_size <= limit, f"Unexpected member size: {name}")
    with z.open(info) as f:
        return f.read(limit + 1)


def check(folder, version):
    require(re.fullmatch(r"\d+\.\d+\.\d+", version), "Use an x.y.z version")
    stem = f"VERA-DATA-v{version}"
    source = f"{stem}-source.zip"
    win = f"VERA-DATA-{version}-windows-x64.zip"
    wheel = f"vera_data_nexus-{version}-py3-none-any.whl"
    reports = [stem+".pdf", stem+"-zh.pdf"]
    checksum = win+".sha256"
    values = manifest((folder/"SHA256SUMS").read_bytes())
    require(set(values) == {source, win, wheel, checksum, *reports}, "Unexpected asset set")
    for name, expected in values.items():
        require(file_hash(folder/name) == expected, f"SHA-256 mismatch: {name}")
    require(manifest((folder/checksum).read_bytes()) == {win: values[win]}, "Windows checksum differs")
    with ZipFile(folder/source) as src, ZipFile(folder/wheel) as package, ZipFile(folder/win) as kit:
        prefix = f"VERA-DATA-{version}/"
        commit = src.comment.decode("ascii")
        require(re.fullmatch("[0-9a-f]{40}", commit), "Source archive lacks a Git commit")
        for name in reports:
            require(sha256(blob(src, prefix+"Report/"+name)).hexdigest() == values[name],
                    "Standalone PDF differs from source")
        info = json.loads(blob(kit, "Nexus/runtime/build.json"))
        require(info["project_commit"] == commit, "Windows and source commits differ")
        require(info["package"] == wheel and info["wheel_sha256"] == values[wheel], "Windows wheel differs")
        require(sha256(blob(kit, "Nexus/Nexus.exe")).hexdigest() == info["host_sha256"], "Host differs")
        published = 0
        for name in package.namelist():
            if not name.startswith(("nexus/", "vera_data/")) or name.endswith("/"):
                continue
            root = prefix + ("src/" if name.startswith("nexus/") else "")
            payload = blob(package, name)
            require(payload == blob(src, root+name), f"Wheel differs from source: {name}")
            if not name.startswith("nexus/bench/"):
                require(payload == blob(kit, "Nexus/runtime/app/"+name), f"Portable code differs: {name}")
            published += 1
        require(published > 0, "Empty application")
        expected = {}
        for line in blob(kit, "Nexus/runtime/SHA256SUMS").decode().splitlines():
            h, entry = line.split("  ", 1)
            require(entry not in expected, "Duplicate portable manifest entry")
            expected[entry] = h
        checked = set()
        total = 0
        for member in kit.infolist():
            name = member.filename
            path = PurePosixPath(name)
            require(name.startswith("Nexus/") and name == path.as_posix() and
                    not {"..", "."}.intersection(path.parts) and "\\" not in name and ":" not in name,
                    "Unsafe portable archive member")
            require(name.casefold() not in checked, "Duplicate portable member")
            checked.add(name.casefold())
            total += member.file_size
            require(total <= 1024**3, "Unexpected uncompressed kit size")
            if name == "Nexus/runtime/SHA256SUMS":
                continue
            with kit.open(member) as f:
                require(file_digest(f, "sha256").hexdigest() == expected.pop(name[6:], None),
                        f"Portable content mismatch: {name}")
        require(not expected, "Portable kit incomplete")
    return dict(sha256_files=len(values), project_commit=commit, checked_application_files=published,
                portable_entries=len(checked), portable_dependencies=len(info["dependencies"]),
                python_license=info["python_license"], report_copies_checked=len(reports))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="directory containing all assets and SHA256SUMS")
    parser.add_argument("--version", default="0.10.0")
    args = parser.parse_args()
    print(json.dumps(check(args.folder, args.version), indent=2))
