import csv
import hashlib
import os
import subprocess
import tempfile
import time
from pathlib import Path

from .contracts import Snapshot
from .sources import MAX_RECORDS, record_value


class ProfilingError(Exception):
    pass


class WhiteRabbitProfiler:
    """Run OHDSI WhiteRabbit on a flat projection of each immutable input snapshot."""

    def __init__(self, home: Path, scratch: Path, java: str = "java"):
        self.home = home.resolve()
        self.scratch = scratch.resolve()
        self.java = java
        jars = list((self.home / "repo").glob("whiterabbit-*.jar"))
        if len(jars) != 1:
            raise ProfilingError("WhiteRabbit 的发布目录中须有一个 whiterabbit JAR。")
        self.version = jars[0].stem.removeprefix("whiterabbit-")
        self.jar_sha256 = hashlib.sha256(jars[0].read_bytes()).hexdigest()

    def scan(self, snapshots: dict[str, Snapshot]) -> tuple[dict[str, dict], dict]:
        try:
            from openpyxl import load_workbook
        except ImportError:
            raise ProfilingError("WhiteRabbit 画像需要安装 whiterabbit 依赖。") from None

        self.scratch.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="profile-", dir=self.scratch) as directory:
            work = Path(directory).resolve()
            if work.parent != self.scratch:
                raise ProfilingError("画像临时目录偏离部署配置。")
            filenames = []
            for snapshot in snapshots.values():
                filename = snapshot.source + ".csv"
                filenames.append(filename)
                with (work / filename).open("w", encoding="utf-8", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(snapshot.fields)
                    for record in snapshot.records:
                        writer.writerow(record_value(record, field) for field in snapshot.fields.values())

            ini = work / "scan.ini"
            ini.write_text(
                f"WORKING_FOLDER = {work.as_posix()}\n"
                "DATA_TYPE = Delimited text files\n"
                f"SERVER_LOCATION = {work.as_posix()}\n"
                f"DATABASE_NAME = {work.as_posix()}\n"
                "DELIMITER = ,\n"
                f"TABLES_TO_SCAN = {','.join(filenames)}\n"
                "SCAN_FIELD_VALUES = yes\nMIN_CELL_COUNT = 3\nMAX_DISTINCT_VALUES = 100\n"
                f"ROWS_PER_TABLE = {MAX_RECORDS}\nCALCULATE_NUMERIC_STATS = no\n",
                encoding="utf-8",
            )
            classpath = os.pathsep.join((str(self.home / "etc"), str(self.home / "repo" / "*")))
            try:
                completed = subprocess.run(
                    [self.java, "-Dfile.encoding=UTF-8", "-Duser.language=en", "-Duser.country=US",
                     "-Djava.awt.headless=true", "-Xmx512m", "-cp", classpath,
                     "org.ohdsi.whiterabbit.WhiteRabbitMain", "-ini", str(ini)],
                    cwd=work, capture_output=True, timeout=90,
                )
                reports = list(work.glob("*.xlsx"))
                if completed.returncode or len(reports) != 1:
                    raise ProfilingError(f"WhiteRabbit 扫描未生成完整报告（退出码 {completed.returncode}）。")
                report_path = reports[0]
                report_hash = hashlib.sha256(report_path.read_bytes()).hexdigest()
                with report_path.open("rb") as stream:
                    book = load_workbook(stream, read_only=True, data_only=True)
                    try:
                        overview = book["Field Overview"].iter_rows(values_only=True)
                        header = next(overview)
                        if tuple(header[:9]) != ("Table", "Field", "Description", "Type", "Max length", "N rows",
                                                 "N rows checked", "Fraction empty", "N unique values"):
                            raise ProfilingError("WhiteRabbit 的字段报告格式不匹配。")
                        results = {key: {} for key in snapshots}
                        for row in overview:
                            if not row[0] and row[1] is None:
                                continue  # WhiteRabbit separates tables with an empty row.
                            table = str(row[0]).replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".csv")
                            field = row[1]
                            if table not in snapshots or field not in snapshots[table].fields or field in results[table]:
                                raise ProfilingError("WhiteRabbit 报告含未知或重复的来源字段。")
                            results[table][field] = {
                                "type": row[3], "max_length": row[4], "rows_checked": int(row[6]),
                                "fraction_empty": row[7], "unique_values": row[8],
                            }
                    finally:
                        book.close()
            except (OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError, IndexError, StopIteration) as error:
                raise ProfilingError(f"无法读取 WhiteRabbit 画像（{type(error).__name__}）。") from None

        for key, snapshot in snapshots.items():
            if results[key].keys() != snapshot.fields.keys() or any(
                field["rows_checked"] != len(snapshot.records) for field in results[key].values()
            ):
                raise ProfilingError("WhiteRabbit 报告未覆盖本次冻结的全部源字段和记录。")
        return results, {
            "name": "OHDSI WhiteRabbit", "version": self.version, "jar_sha256": self.jar_sha256,
            "report_sha256": report_hash, "sources": len(snapshots),
            "fields": sum(len(fields) for fields in results.values()),
            "elapsed_ms": round((time.monotonic() - started) * 1000),
        }
