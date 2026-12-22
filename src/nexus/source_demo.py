import os
import secrets
import shutil
import socket
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

import polars as pl

from .contracts import Equality, Source, Standard, TargetField


REQUIREMENT = "出一份已发运的维修件单票对账表，每票一行。运费由分换算为人民币元，带站点区域、承运商名称和签收状态。"
PURPOSE = "repair-freight-reconciliation"
DATASET = "repair_freight"
STANDARD = "repair-dispatched@1"

SHIPMENTS = [
    ("D201", "H01", "PX01", 990, "CNY", "dispatched"),
    ("D202", "H02", "PX02", 2241, "CNY", "dispatched"),
    ("D203", "H03", "PX03", 500, "CNY", "dispatched"),
    ("D204", "H01", "PX04", 220, "CNY", "dispatched"),
    ("D205", "H02", "PX05", 900, "CNY", "pending"),
    ("D206", "H04", "PX06", 1000, "CNY", "dispatched"),
    ("D207", "H03", "PX07", -200, "CNY", "dispatched"),
    ("D208", "H02", "PX08", 510, "USD", "dispatched"),
    ("D202", "H02", "PX02", 2241, "CNY", "dispatched"),
    ("D209", "H01", "PX09", 1010, "CNY", "dispatched"),
    ("D209", "H01", "PX09", 2020, "CNY", "dispatched"),
]
HUBS_CSV = "tag_a,tag_b,zone\nH01,H02,北区\nH02,H03,南区\nH03,H01,东区\n"
TRACKING = {"payload": {"events": [
    {"packet": {"trace": f"PX{index:02d}"}, "carrier": {"code": code}, "delivery": {"state": state}}
    for index, (code, state) in enumerate(
        [("CR11", "delivered"), ("CR22", "in_transit"), ("CR33", "delivered"),
         ("CR11", "returned"), ("CR22", "in_transit"), ("CR33", "delivered"),
         ("CR11", "delivered"), ("CR22", "delivered"), ("CR33", "delivered")], start=1
    )
]}}


@contextmanager
def postgres_fixture(bin_dir: Path, scratch: Path):
    from psycopg import connect, sql
    from psycopg.conninfo import make_conninfo

    scratch = scratch.resolve()
    scratch.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix="pg-", dir=scratch)).resolve()
    if temporary.parent != scratch:
        raise RuntimeError("PostgreSQL 临时集群偏离指定目录。")
    pgdata = temporary / "data"
    password_file = temporary / "initial-password"
    owner_password = secrets.token_urlsafe(24)
    reader_password = secrets.token_urlsafe(24)
    suffix = ".exe" if os.name == "nt" else ""
    hidden = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    started = False

    def process(name, *args, timeout=60):
        action = args[-1] if name == "pg_ctl" else "init"
        logfile = temporary / f"{name}-{action}.log"
        # A Windows postmaster may inherit pg_ctl's output handles. A file avoids waiting on a live pipe.
        with logfile.open("wb") as stream:
            result = subprocess.run([str(bin_dir.absolute() / (name + suffix)), *map(str, args)],
                                    stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                                    check=False, timeout=timeout, creationflags=hidden)
        if result.returncode:
            msg = logfile.read_bytes().decode("utf-8", errors="replace")[-1400:]
            raise RuntimeError(f"PostgreSQL {name} 失败（{result.returncode}）\n{msg}")

    def stop():
        nonlocal started
        if started or (pgdata / "postmaster.pid").is_file():
            process("pg_ctl", "-D", pgdata, "-w", "-m", "fast", "stop")
            started = False

    try:
        password_file.write_text(owner_password + "\n", encoding="ascii")
        try:
            process("initdb", "-D", pgdata, "-U", "nexus_owner", "-A", "scram-sha-256",
                    "-E", "UTF8", "--locale=C", "--no-sync", "--pwfile", password_file, timeout=90)
        finally:
            password_file.unlink(missing_ok=True)
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        process("pg_ctl", "-D", pgdata, "-l", temporary / "server.log", "-w", "-t", "45",
                "-o", f"-h 127.0.0.1 -p {port}", "start")
        started = True
        connection = {"host": "127.0.0.1", "port": port, "dbname": "postgres", "connect_timeout": 5}
        with connect(**connection, user="nexus_owner", password=owner_password) as db:
            db.execute("""CREATE TABLE public.dispatches (
                ticket text NOT NULL, hub_ref text, trace text, fee_fen integer, iso text, dispatch_status text
            )""")
            with db.cursor() as cur:
                cur.executemany("INSERT INTO public.dispatches VALUES (%s, %s, %s, %s, %s, %s)", SHIPMENTS)
            db.execute(sql.SQL("CREATE ROLE nexus_reader LOGIN PASSWORD {}").format(sql.Literal(reader_password)))
            db.execute("GRANT USAGE ON SCHEMA public TO nexus_reader")
            db.execute("GRANT SELECT ON public.dispatches TO nexus_reader")
            db.execute("ALTER ROLE nexus_reader SET default_transaction_read_only = on")
            version = db.execute("SHOW server_version").fetchone()[0]
        dsn = make_conninfo("", **connection, user="nexus_reader", password=reader_password)
        with connect(dsn) as readonly:
            assert readonly.execute("SHOW transaction_read_only").fetchone()[0] == "on"
            assert not readonly.execute("SELECT has_table_privilege(current_user, 'public.dispatches', 'INSERT')").fetchone()[0]
        yield dsn, version, stop
    finally:
        stop()
        if temporary.resolve() != temporary or temporary.parent != scratch:
            raise RuntimeError("拒绝清理未经核对的临时集群目录。")
        shutil.rmtree(temporary)


def raw_sources(directory: Path, dsn: str, tracking_url: str) -> tuple[Source, ...]:
    files = directory / "input-files"
    files.mkdir(exist_ok=True)
    csv_path = files / "hubs.csv"
    parquet_path = files / "carriers.parquet"
    if not csv_path.exists():
        csv_path.write_text(HUBS_CSV, encoding="utf-8")
    if not parquet_path.exists():
        pl.DataFrame({"carrier_id": ["CR11", "CR22", "CR33"],
                      "carrier_name": ["青岚快运", "松桥物流", "新港货运"]}).write_parquet(parquet_path)
    return (
        Source(id="shipments", connector="postgresql", location=dsn, table="dispatches", order_by=("ticket", "fee_fen")),
        Source(id="hubs", connector="csv", location=str(csv_path)),
        Source(id="tracking", connector="http-json", location=tracking_url, records_path=("payload", "events")),
        Source(id="carriers", connector="parquet", location=str(parquet_path)),
    )


def target_standards() -> tuple[Standard, Standard]:
    fields = (
        TargetField(id="ticket_id", type="text", semantic="shipment-ticket", description="Unique repair shipment ticket."),
        TargetField(id="dispatch_state", type="text", semantic="dispatch-state",
                    description="Whether the parcel has been dispatched.", values=("dispatched", "pending")),
        TargetField(id="freight_cny", type="decimal", semantic="freight-amount",
                    description="Nonnegative freight amount in yuan, converted from cents and restricted to CNY.",
                    operator="minor_to_decimal", minimum=0, currency="CNY"),
        TargetField(id="hub_region", type="text", semantic="hub-region", description="Region to which the dispatch hub belongs."),
        TargetField(id="carrier", type="text", semantic="carrier-name", description="Readable carrier name."),
        TargetField(id="delivery_state", type="text", semantic="delivery-state",
                    description="Parcel delivery state as reported by the tracking source.",
                    values=("delivered", "in_transit", "returned")),
    )
    shared = {"dataset": DATASET, "row_grain": "one row per shipment ticket", "primary_key": "ticket_id", "fields": fields}
    return (
        Standard(ref=STANDARD, title="Dispatched repair freight reconciliation",
                 description="Reconcile dispatched repair parcels only, with regional, carrier and delivery information.",
                 required_filters=(Equality(field="dispatch_state", equals="dispatched"),), **shared),
        Standard(ref="repair-all-states@1", title="Repair dispatch inventory",
                 description="Reconcile repair dispatch inventory across all statuses including pending.", **shared),
    )
