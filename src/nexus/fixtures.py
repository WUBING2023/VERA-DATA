import json
import sqlite3
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from .contracts import Equality, Source, SourceField, Standard, TargetField


REQUIREMENT = "把订单和客户档案关联起来，每单一行，只保留已付款订单，金额用人民币元，附客户等级。"
PURPOSE = "internal-order-analysis"
DATASET = "sales_orders"
PAID_STANDARD = "paid-orders@1"
ALL_STANDARD = "all-order-statuses@1"

ORDERS = [
    ("O100", "0001", "P", 12345, "CNY"),
    ("O101", "0002", "P", 6600, "CNY"),
    ("O102", "0001", "P", 2599, "CNY"),
    ("O103", "0003", "P", 499, "CNY"),
    ("O104", "0004", "P", 333, "CNY"),
    ("O105", "0003", "N", 4870, "CNY"),
    ("O106", "0002", "P", -100, "CNY"),
    ("O107", "0002", "X", 300, "CNY"),
    ("O108", "0002", "P", 123, "USD"),
    ("O101", "0002", "P", 6600, "CNY"),
    ("O109", "0001", "P", 1010, "CNY"),
    ("O109", "0001", "P", 2020, "CNY"),
]

CUSTOMERS = [
    {"profile": {"id": "C01"}, "keys": {"billing": "0001", "legacy": "0002"}, "segment": {"tier": "gold"}},
    {"profile": {"id": "C02"}, "keys": {"billing": "0002", "legacy": "0003"}, "segment": {"tier": "silver"}},
    {"profile": {"id": "C03"}, "keys": {"billing": "0003", "legacy": "0001"}, "segment": {"tier": "bronze"}},
]


def seed_orders(path: Path) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("""CREATE TABLE orders (
                order_ref TEXT NOT NULL, billed_customer TEXT, pay_flag TEXT, gross_minor INTEGER, iso_currency TEXT
            )""")
            db.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?)", ORDERS)
    finally:
        db.close()


@contextmanager
def serve_json(body: dict, path: str):
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path != path:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True, name="synthetic-customer-directory")
    thread.start()
    stopped = False

    def stop():
        nonlocal stopped
        if not stopped:
            stopped = True
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            if thread.is_alive():
                raise RuntimeError("合成数据源未能停止。")

    try:
        yield f"http://127.0.0.1:{server.server_port}{path}", stop
    finally:
        stop()


def customer_directory():
    return serve_json({"payload": {"customers": CUSTOMERS}}, "/customer-directory")


def sources(orders_path: Path, customer_url: str) -> tuple[Source, Source]:
    return (
        Source(id="orders", connector="sqlite", location=str(orders_path), table="orders", fields={
            "order_ref": SourceField(path=("order_ref",), type="text", semantic="order-id",
                                     description="Unique order business reference. One row per order."),
            "billed_customer": SourceField(
                path=("billed_customer",), type="text", semantic="billing-account-id",
                namespace="active-billing-account",
                description="Reference to the customer's current billing account. Leading zeroes are significant.",
            ),
            "pay_flag": SourceField(path=("pay_flag",), type="text", semantic="order-payment-status",
                                    description="Order payment state from the source codebook.",
                                    codes={"P": "paid", "N": "pending", "R": "refunded"}),
            "gross_minor": SourceField(
                path=("gross_minor",), type="integer", semantic="order-gross-amount",
                description="Order gross amount in minor units (one hundredth of the currency unit).",
                currency_field="iso_currency",
            ),
            "iso_currency": SourceField(path=("iso_currency",), type="text", semantic="currency",
                                        description="ISO currency code of the amount on the same record."),
        }),
        Source(id="customer_profiles", connector="http-json", location=customer_url,
               records_path=("payload", "customers"), fields={
            "profile_id": SourceField(path=("profile", "id"), type="text", semantic="customer-profile-id",
                                      description="Directory's unique internal customer profile ID."),
            "billing_key": SourceField(
                path=("keys", "billing"), type="text", semantic="billing-account-id", namespace="active-billing-account",
                description="Current billing account ID, in the same namespace as orders' billed customer.",
            ),
            "legacy_key": SourceField(
                path=("keys", "legacy"), type="text", semantic="legacy-customer-id", namespace="retired-crm-account",
                description="Retired CRM account. Its codes are distinct in meaning from current billing accounts.",
            ),
            "tier": SourceField(path=("segment", "tier"), type="text", semantic="customer-tier",
                                description="Current customer membership tier."),
        }),
    )


def standards() -> tuple[Standard, Standard]:
    fields = (
        TargetField(id="order_id", type="text", semantic="order-id", description="Business identifier of the order."),
        TargetField(id="payment_status", type="text", semantic="order-payment-status",
                    description="Normalized payment status.", operator="code_map", values=("paid", "pending", "refunded")),
        TargetField(id="amount_cny", type="decimal", semantic="order-gross-amount",
                    description="Nonnegative gross order amount in CNY yuan, two decimal places.",
                    currency="CNY", minimum=0, operator="minor_to_decimal"),
        TargetField(id="customer_tier", type="text", semantic="customer-tier",
                    description="Current membership tier in the customer directory.", values=("gold", "silver", "bronze")),
    )
    shared = {"dataset": DATASET, "row_grain": "one row per order", "primary_key": "order_id", "fields": fields}
    return (
        Standard(ref=PAID_STANDARD, title="Paid orders with customer tiers",
                 description="Order-level analysis restricted to paid orders in CNY with customer tier.",
                 required_filters=(Equality(field="payment_status", equals="paid"),), **shared),
        Standard(ref=ALL_STANDARD, title="Orders across all payment states",
                 description="Order-level reconciliation across paid, pending and refunded orders in CNY.", **shared),
    )
