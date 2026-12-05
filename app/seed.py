"""演示数据：一套自洽的成套空称记录 + 三张已出的现用签。

数字设计同时覆盖三种求解形态：
- BX-1001 直接命中成套记录 TC-A1（组合空重 1200g）；
- BX-1002 用的 K-A2+T-B1 从未成套称过，由 TC-A1+TC-A2−TC-A3 唯一推出 1300g；
- BX-1003 只用筐 K-A3，单件未知，由 TC-K3−TC-B3 推出 K-A3=800g。

后续 scripts/demo.py 会在此数据上演示更正、矛盾退回、全量换签与待复秤。
"""

from __future__ import annotations

import sqlite3

from . import database, services
from .schemas import LabelIssue, TareRecordCreate


DEMO_RECORDS: list[TareRecordCreate] = [
    TareRecordCreate(
        ref="TC-A1",
        items=["K-A1", "T-B1"],
        total_grams=1200,
        note="筐 K-A1 + 内托 T-B1 成套空称",
    ),
    TareRecordCreate(
        ref="TC-A2",
        items=["K-A2", "T-B2"],
        total_grams=1350,
        note="筐 K-A2 + 内托 T-B2 成套空称",
    ),
    TareRecordCreate(
        ref="TC-A3",
        items=["K-A1", "T-B2"],
        total_grams=1250,
        note="交叉成套：筐 K-A1 + 内托 T-B2",
    ),
    TareRecordCreate(
        ref="TC-B3",
        items=["T-B3"],
        total_grams=300,
        note="内托 T-B3 单件空称",
    ),
    TareRecordCreate(
        ref="TC-K3",
        items=["K-A3", "T-B3"],
        total_grams=1100,
        note="筐 K-A3 + 内托 T-B3 成套空称",
    ),
]

DEMO_LABELS: list[LabelIssue] = [
    LabelIssue(box_no="BX-1001", items=["K-A1", "T-B1"], gross_grams=12500,
               note="普通箱，直接成套空重"),
    LabelIssue(box_no="BX-1002", items=["K-A2", "T-B1"], gross_grams=12000,
               note="交叉组合，空重由三条记录组合推出"),
    LabelIssue(box_no="BX-1003", items=["K-A3"], gross_grams=9000,
               note="只用筐，单件空重由两条记录相减推出"),
]


def load_demo_data(conn: sqlite3.Connection) -> dict:
    for rec in DEMO_RECORDS:
        services.create_record(conn, rec)
    labels = [services.issue_label(conn, lab) for lab in DEMO_LABELS]
    return {"records": len(DEMO_RECORDS), "labels": len(labels)}


def reset_and_seed(conn: sqlite3.Connection) -> dict:
    database.reset_all_data(conn)
    seeded = load_demo_data(conn)
    return {"reset": True, **seeded, "stats": services.stats(conn)}


def wipe_all(conn: sqlite3.Connection) -> dict:
    """清空全部业务数据，回到空库（表结构保留）。"""
    database.reset_all_data(conn)
    return {"wiped": True, "stats": services.stats(conn)}
