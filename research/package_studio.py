"""Reproducible selection of local product files. Never zip a worktree or user folder.

The runtime is an isolated CPython embed distribution with binary wheels installed
into runtime/packages. Keep its license files and package metadata. The only
application input is a built wheel. No test assets, receipts or shell history.
"""
import argparse
import base64
import csv
from io import StringIO
from email.parser import BytesParser
from hashlib import sha256
import json
from pathlib import Path,PurePosixPath
import re
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

EMBED="52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
ENTRY=Path(__file__).resolve().parents[1]/"packaging/windows"
SKILL="nexus/studio/skills/nexus-data/"
PTH="python314.zip\n.\napp\npackages\npackages\\win32\npackages\\win32\\lib\npackages\\pywin32_system32\n"
DROP={"__pycache__","tests","test","_tests","demo","demos","examples","testdata","test_data",".git",
      "samples","benchmarks","scripts","docs"}
RESERVED={".env",".lock","record","installer","direct_url.json","uv_cache.json","requested",
          "jsonpatch_cli.py","pywin32.version.txt"}
SENSITIVE=re.compile(rb"(?:-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----|\bsk-[a-zA-Z0-9_-]{23,}|"
                     rb"(?:[A-Za-z]:[\\/]+users[\\/]+[^/\\]+[\\/]+(?:documents|downloads|desktop)|private-audit-\d))",re.I)


def scan_material(name,data):
    checked=data
    if name=="runtime/packages/cryptography/hazmat/primitives/serialization/ssh.py":
        # The dependency parser declares a literal format marker.
        # Keep scanning for actual PEM blocks and any other hits.
        checked=re.sub(rb'^_SK_START = b"-----BEGIN OPENSSH PRIVATE KEY-----"\r?$',
                       b'',data,flags=re.M)
    # scikit-learn 1.8.0 renders this CSS class. Restrict the exception
    # to the exact distribution file. A modified byte restores the rejection.
    if (name=="runtime/packages/sklearn/utils/_repr_html/estimator.py" and
            sha256(data).hexdigest()=="c2957d061f96f9d566b8008641a38c4b8f9c93dba240e9853cfee5ce6391042c"):
        checked=data.replace(b"sk-toggleable__label-arrow",b"")
    require(not SENSITIVE.search(checked),"private material flagged in "+name)


def digest(file):
    with open(file,"rb") as stream:
        h=sha256()
        for piece in iter(lambda:stream.read(1024*1024),b""):
            h.update(piece)
    return h.hexdigest()


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def keep(name):
    p=PurePosixPath(name)
    if p.parts[0].endswith(".dist-info"):
        # Do not keep RECORD entries for wrappers and build-specific paths.
        return p.name.lower() not in RESERVED and not p.name.startswith(".")
    return (not set(x.lower() for x in p.parts).intersection(DROP)
        and p.parts[0].lower() not in {"bin","pythonwin","isapi","adodbapi","win32comext","_duckdb-stubs",
                                     "jsonpatch-stubs","jsonpointer-stubs"}
        and p.suffix.lower() not in {".whl",".exe",".chm",".h",".lib",".pdb",".pys",".pth",".vbs",".cmd",".asp",
                                     ".ps1",".pyw",".bat",".pyi",".pyc",".lnk",".reg"}
        and p.name.lower() not in RESERVED and not p.name.startswith("."))


def packages(src,*,numeric=False):
    locks={}
    for path in sorted(src.glob("*.dist-info")):
        meta=BytesParser().parsebytes((path/"METADATA").read_bytes())
        licenses=sorted(x.relative_to(src).as_posix() for x in path.rglob("*")
                        if x.is_file() and any(p.lower().startswith(("license","licence","copying")) for p in x.parts))
        require(licenses,"Missing distribution license: "+meta["Name"])
        locks[meta["Name"]]=dict(version=meta["Version"],files=licenses)
    names={p.lower().replace("_","-") for p in locks}
    if numeric:
        require(names=={"numpy","scipy","scikit-learn","joblib","threadpoolctl"},
                "unexpected or missing numerical dependency")
    else:
        require({"duckdb","sqlglot","mcp","polars","uvicorn","pywin32","fastapi"}<=names,
                "incomplete runtime")
    return locks


def wheel_records(lines):
    checks = {}
    for name, checksum, _ in csv.reader(lines):
        if checksum:
            safe = name.replace(chr(92), "/")
            require(checksum.startswith("sha256=") and safe not in checks, "bad RECORD: "+name)
            checks[safe] = checksum
    return checks


def verified_bytes(blob, name, checks):
    actual = "sha256=" + base64.urlsafe_b64encode(sha256(blob).digest()).rstrip(b"=").decode("ascii")
    require(checks.get(name) == actual, "distribution content mismatch: "+name)
    return blob


def notices(locks):
    title = [
        "Third-party components of VERA-DATA for Windows",
        "Python 3.14.11 (x64)   runtime/LICENSE.txt",
        "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip",
        "Apache ECharts 6.0.0   runtime/app/nexus/web/vendor/LICENSE.echarts",
        "                       runtime/app/nexus/web/vendor/NOTICE.echarts",
        "",
        "Library versions, upstream distributions and local license files",
        "Unmodified files from the indicated distributions are supplied here.",
        "Unneeded documentation, command wrappers and test files are omitted.",
        "Bundled software retains its own terms. Source distributions are",
        "available through the project links below. See also runtime/build.json.",
    ]
    for name, item in sorted(locks.items()):
        title.extend(["", name+" "+item["version"], item["url"]])
        title.extend("  runtime/packages/"+f for f in item["files"])
    return ("\r\n".join(title)+"\r\n").encode("utf8")


def portable(args):
    require(digest(args.embed)==EMBED,"unexpected embedded Python SHA-256")
    require(args.launcher.name=="Nexus.exe" and args.launcher.read_bytes()[:2]==b"MZ","missing host")
    require(re.fullmatch(r"[0-9a-f]{40}",args.commit),"expected full commit")
    output=args.output
    site=args.runtime/"packages"
    locks=packages(site)
    roots=[site]
    extra=getattr(args,"numeric_packages",None)
    if extra:
        addon=packages(extra,numeric=True)
        require(not {k.casefold() for k in locks}.intersection(k.casefold() for k in addon),
                "duplicate distribution in numeric layer")
        locks.update(addon)
        roots.append(extra)
    norm=lambda name: re.sub("[-_.]+","-",name).lower()
    declared={norm(n):v for n,v in (line.strip().split("==") for line in
              (ENTRY/"requirements.txt").read_text("utf8").splitlines()
              if line.strip() and not line.lstrip().startswith("#"))}
    require({norm(k):v["version"] for k,v in locks.items()} == declared, "runtime lock mismatch")
    for k,v in locks.items():
        v["url"]="https://pypi.org/project/"+k+"/"+v["version"]+"/#files"
    output.parent.mkdir(parents=True,exist_ok=True)
    require(not output.exists() and output.suffix==".zip","new zip path required")
    seen=set()
    manifest={}
    with ZipFile(output,"x",compression=ZIP_DEFLATED,compresslevel=5) as target:
        def add(name,data,*,plain=False):
            p=PurePosixPath(name)
            require(p.as_posix()==name and not p.is_absolute() and not {"..","."}&set(p.parts)
                    and not re.search(r'[\x00-\x1f:\\|<>"?*]',name) and not any(x.endswith((" ",".")) for x in p.parts),
                    "invalid archive name: "+name)
            require(name.casefold() not in seen,"duplicate: "+name)
            seen.add(name.casefold())
            if p.suffix.lower() in {".py",".yaml",".json",".ps1",".html",".toml",".js",".md",".txt",".cmd"}:
                scan_material(name,data)
            item=ZipInfo("Nexus/"+name,(2026,12,22,0,0,0))
            item.create_system=0
            item.external_attr=32
            target.writestr(item,data,compress_type=ZIP_STORED if plain else ZIP_DEFLATED,compresslevel=5)
            manifest[name]=sha256(data).hexdigest()

        add("Nexus.exe",args.launcher.read_bytes())
        add("Nexus.cmd",(ENTRY/"Nexus.cmd").read_text("ascii").replace("\n","\r\n").encode("ascii"))
        add("使用说明.txt",(ENTRY/"StartHere.txt").read_text("utf-8-sig").replace("\n","\r\n").encode("utf-8-sig"))
        add("VERA-DATA.cmd",(ENTRY/"VERA-DATA.cmd").read_text("ascii").replace("\n","\r\n").encode("ascii"))
        add("QuickStart.txt",(ENTRY/"QuickStart.txt").read_text("utf8").replace("\n","\r\n").encode())
        add("THIRD-PARTY.txt",notices(locks))
        for text in ("LICENSE","NOTICE.md"):
            add(text,(ENTRY.parents[1]/text).read_bytes())
        with ZipFile(args.embed) as distro:
            for name in sorted(distro.namelist()):
                if name not in {"python314._pth","python.cat"}:
                    add("runtime/"+name,distro.read(name),plain=name.endswith(".zip"))
        add("runtime/python314._pth",PTH.encode("ascii"))
        with ZipFile(args.wheel) as wh:
            manifests = [f for f in wh.namelist() if f.endswith(".dist-info/RECORD")]
            require(len(manifests) == 1 and manifests[0].startswith("vera_data_nexus-0.10.0."),
                    "expected VERA-DATA 0.10.0 wheel")
            checks = wheel_records(StringIO(wh.read(manifests[0]).decode("utf8")))
            for name in sorted(wh.namelist()):
                if name.endswith("/") or name.startswith("nexus/bench/"):
                    continue
                if name.startswith(("nexus/", "vera_data/")) or ".dist-info/licenses/" in name or ".dist-info/" in name and name.split("/")[-1] in {"METADATA","WHEEL","entry_points.txt","top_level.txt"}:
                    data=verified_bytes(wh.read(name), name, checks)
                    add("runtime/app/"+name,data)
                    if name.startswith(SKILL):
                        add("skills/nexus-data/"+name[len(SKILL):],data)
        print("Assembling runtime with",len(locks),"distributions",flush=True)
        for folder in roots:
            checks = {}
            for record in folder.glob("*.dist-info/RECORD"):
                with record.open(encoding="utf8",newline="") as f:
                    rows = wheel_records(f)
                require(not (set(checks) & set(rows)), "conflicting distribution paths")
                checks.update(rows)
            prefix=folder.resolve()
            for path in sorted(folder.rglob("*")):
                name=path.relative_to(folder).as_posix()
                if path.is_file() and keep(name):
                    require(not path.is_symlink() and path.resolve().is_relative_to(prefix),"link in packages")
                    add("runtime/packages/"+name,verified_bytes(path.read_bytes(),name,checks))
        required={"runtime/python.exe","runtime/LICENSE.txt","runtime/app/nexus/studio/mcp.py",
                  "runtime/app/nexus/web/studio.js","runtime/app/nexus/web/vendor/LICENSE.echarts",
                  "runtime/app/nexus/web/vendor/NOTICE.echarts","skills/nexus-data/SKILL.md",
                  "skills/nexus-data/agents/openai.yaml"}
        required.update(("LICENSE", "NOTICE.md", "THIRD-PARTY.txt", "VERA-DATA.cmd",
                         "runtime/app/vera_data/demo.py","runtime/app/vera_data/evidence.json",
                         "runtime/app/vera_data/scores.py","runtime/app/vera_data/__main__.py"))
        if "scikit-learn" in locks:
            required.update("runtime/packages/"+module+"/__init__.py" for module in ("numpy","scipy","sklearn"))
            required.update(("runtime/packages/threadpoolctl.py","runtime/packages/joblib/__init__.py",
                             "runtime/app/nexus/algorithms/fictional_desks.json"))
        required.update("runtime/packages/"+name for v in locks.values() for name in v["files"])
        require(required<=set(manifest),"missing: "+repr(required-set(manifest)))
        details=dict(package=args.wheel.name,wheel_sha256=digest(args.wheel),host_sha256=digest(args.launcher),
                     project_commit=args.commit,python="3.14.11 amd64 embeddable",python_upstream_sha256=EMBED,
                     python_url="https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip",
                     python_license="runtime/LICENSE.txt",source="frozen wheel excluding benchmark adapters",
                     licenses_relative_to="runtime/packages/",dependencies=locks,
                     release="VERA-DATA 0.10.0 for Windows x64, unsigned",
                     measurements="Summary scores only. No benchmark inputs or reference answers.")
        add("runtime/build.json",json.dumps(details,ensure_ascii=False,sort_keys=True,indent=2).encode())
        add("runtime/SHA256SUMS",lines(manifest).encode("utf8"))
    report=verify(output)
    report.update(wheel_sha256=details["wheel_sha256"],commit=args.commit,dependencies=len(locks),
                  host_sha256=details["host_sha256"])
    result=output.with_suffix(".receipt.json")
    with result.open("x",encoding="utf8") as stream:
        json.dump(report,stream,indent=2)
    print(report)


def lines(mapping):
    return "".join(f"{value}  {name}\n" for name,value in sorted(mapping.items()))


def verify(output):
    data={}
    with ZipFile(output) as z:
        index=z.read("Nexus/runtime/SHA256SUMS").decode()
        for info in z.infolist():
            require(info.filename.startswith("Nexus/"),"unexpected root")
            name=info.filename[6:]
            if name=="runtime/SHA256SUMS":
                continue
            with z.open(info) as part:
                h=sha256()
                for block in iter(lambda:part.read(1024*1024),b""):
                    h.update(block)
                data[name]=h.hexdigest()
        require(len(data)+1==len(z.infolist()) and index==lines(data),"manifest mismatch")
        paths=[v.filename for v in z.infolist()]
        return dict(name=output.name,sha256=digest(output),bytes=output.stat().st_size,
                    decoded=sum(i.file_size for i in z.infolist()),members=len(paths),max_path=max(map(len,paths)),
                    manifest="all file hashes verified",executables=[n for n in paths if n.endswith(".exe")])


def check_directory(root):
    entries=(root/"runtime/SHA256SUMS").read_text("utf8").splitlines()
    for row in entries:
        signature,name=row.split("  ",1)
        p=root.joinpath(*PurePosixPath(name).parts)
        require(p.resolve().is_relative_to(root.resolve()) and not p.is_symlink(),"unsafe verification path")
        require(digest(p)==signature,"content mismatch at "+name)
    print(len(entries),"files checked after extraction")


if __name__=="__main__":
    ap=argparse.ArgumentParser()
    sub=ap.add_subparsers(required=True,dest="task")
    build=sub.add_parser("build")
    for name in ("runtime","embed","launcher","wheel","output"):
        build.add_argument("--"+name,type=Path,required=True)
    build.add_argument("--commit",required=True)
    build.add_argument("--numeric-packages",type=Path,help="Verified CPython x64 numerical packages for text evidence")
    ver=sub.add_parser("check")
    ver.add_argument("artifact",type=Path)
    args=ap.parse_args()
    if args.task=="build":
        portable(args)
    elif args.artifact.is_dir():
        check_directory(args.artifact)
    else:
        print(verify(args.artifact))
