"""Synthetic, fully exportable examples. No research inputs, labels or row values are sent by this module."""
import json
from pathlib import Path


def table(keys, values):
    keys = keys.split()
    return [dict(zip(keys, row, strict=True)) for row in values]


EXAMPLES = {
    "seek": (
        "帮我找出可以和发货单按运单号关联的表，比较签收表和仓位表的列值覆盖情况，不合并。",
        {"shipments": table("waybill", [["WF-10"], ["WF-11"], ["WF-12"]]),
         "receipts": table("tracking", [["WF-10"], ["WF-12"], ["WF-13"]]),
         "storage": table("slot", [["A1"], ["A2"]])}),
    "clean": (
        "把到货数量清洗成整数，新列叫 units。原值要保留，返回每一行，不要四舍五入。",
        {"arrivals": table("到货数量", [["1,250.00"], ["-30.00"], ["4"]])}),
    "fuse": (
        "合并同一批次的三方标签，按多数票生成统一标签。没有多数的冲突留空，保留原始三列和每一行。",
        {"inspection": table("warehouse carrier supplier", [
            ["通过", "通过", "待查"], ["退回", "通过", "待查"], ["退回", "通过", "退回"]])}),
    "link": (
        "给知识图谱做实体对齐。只返回新旧目录中名称和类型都符合且双向唯一的实体编号对。",
        {"incoming": table("id label kind", [["n1", "West  End", "site"], ["n2", "Atlas", "vendor"],
                                              ["n3", "Blue", "vendor"]]),
         "existing": table("id label kind", [["o1", "west end", "site"], ["o2", "Atlas", "vendor"],
                                              ["o3", "ATLAS", "vendor"], ["o4", "Blue", "site"]])}),
    "investigate": (
        "跨库核对采购和门店两张表。仅统计已签收的采购单，签收日期为空的不计。按门店所在区域汇总笔数和金额，只给分组结果。",
        {"purchases": table("store_id signed_on amount", [
            ["S01", "2026-01-01", 42], ["S02", None, 300], ["S02", "2026-01-03", 64], ["S03", "2026-01-04", 8]]),
         "stores": table("store_code region", [["S01", "西区"], ["S02", "东区"], ["S03", "西区"]])}),
    "query": (
        "查询哪家门店的销售额合计最高，列出全部并列门店、各自笔数和合计金额。",
        {"sales": table("store amount", [["甲", 27], ["乙", 100], ["丙", 95], ["甲", 73]])}),
    "build": (
        "检查增量同步。比较执行前后两份作业记录，逐个连接列出新作业编号和终态。没有新增或状态未定也要说明。",
        {"before": table("connection job status", [["upload", 101, "succeeded"], ["sync", 102, "succeeded"]]),
         "after": table("connection job status", [["upload", 101, "succeeded"], ["sync", 102, "succeeded"],
                                                ["upload", 103, "running"], ["index", 104, "failed"]])}),
    "curate": (
        "评估两组训练语料对目标样本的覆盖程度，按每个目标文本与候选文本的最佳词汇重合度取平均，给出来源排名。",
        {"targets": table("goal", [["invoice number"], ["warehouse stock"]]),
         "samples": table("source example", [["logistics", "invoice number"], ["logistics", "warehouse stock"],
                                              ["office", "meeting room"], ["office", "staff schedule"]])}),
    "combined": (
        "先把订货数量清洗成整数，保留原值。然后查询订货总量最高的供应商，给出供应商、笔数及总量。只交汇总。",
        {"orders": table("vendor quantity", [["v1", "1,250.00"], ["v2", "2,000.00"], ["v1", "800.00"]])}),
}
GRANTS = {"clean": {"arrivals": ["units"]}, "fuse": {"inspection": ["consensus"]},
          "investigate": {"purchases": ["region"]}, "combined": {"orders": ["units"]}}
ROLES = {"purchases": {"store_id": "store"}, "stores": {"store_code": "store"},
         "shipments": {"waybill": "shipment"}, "receipts": {"tracking": "shipment"},
         "incoming": {"id": "new"}, "existing": {"id": "prior"}}
HEADERS = {"arrivals": {"quantity": "到货数量"}}


def prepare(key, folder):
    """Write a tiny private demo in a new directory, with explicit column permissions."""
    question, tables = EXAMPLES[key]
    root = Path(folder).resolve()
    root.mkdir(parents=True, exist_ok=False)
    control = dict(sources={}, writable=GRANTS.get(key, {}), max_steps=10 if key == "investigate" else 6,
                   allow_row_tables=key in {"clean", "fuse"})
    for name, rows in tables.items():
        filename = name + ".ndjson"
        (root/filename).write_text("".join(json.dumps(row, ensure_ascii=False)+"\n" for row in rows), encoding="utf-8")
        headers = HEADERS.get(name, {})
        columns = {k: ROLES.get(name, {}).get(k) for k in (headers if headers else rows[0])}
        control["sources"][name] = dict(file=filename, columns=columns, headers=headers)
    (root/"question.txt").write_text(question, encoding="utf-8")
    (root/"workspace.json").write_text(json.dumps(control, ensure_ascii=False, indent=2), encoding="utf-8")
    return question, control
