"""SQLite 持久层：空称记录、现用签版本、待复秤标记、换签事件。

重量在库中以“精确十进制/分数字符串”保存（如 '1200'、'1280'、'301/2'），
数值列仅用于排序/便利；业务计算一律走 fractions.Fraction。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterator

from . import config

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS tare_records (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ref          TEXT UNIQUE,                          -- 空称记录编号（可空，唯一）
    total_grams  TEXT NOT NULL,                        -- 总克数（精确值字符串）
    note         TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS tare_record_items (
    record_id  INTEGER NOT NULL REFERENCES tare_records(id) ON DELETE CASCADE,
    item_id    TEXT NOT NULL,                          -- 筐托件号，如 K-A1 / T-B1
    position   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (record_id, item_id)
);

-- 签的每个版本一行；is_current=1 表示同箱当前唯一认的新签。
CREATE TABLE IF NOT EXISTS labels (
    id               INTEGER PRIMARY KEY,               -- 显式分配，label_no 用它编号
    label_no         TEXT NOT NULL UNIQUE,             -- 如 LBL-000001
    box_no           TEXT NOT NULL,                     -- 箱号
    version          INTEGER NOT NULL,                 -- 同箱版本号从 1 递增
    item_ids         TEXT NOT NULL,                    -- 所用筐托件号 JSON 数组
    gross_grams      TEXT NOT NULL,                   -- 毛重（精确字符串）
    tare_grams       TEXT NOT NULL,                   -- 组合空重（精确 Fraction 字符串）
    net_grams        TEXT NOT NULL,                    -- 净重 = 毛重 - 空重
    tare_numeric     REAL,                             -- 空重克数（数值，便于查询）
    net_numeric      REAL,
    status           TEXT NOT NULL DEFAULT 'valid',   -- 目前只有 valid 签落本表
    trigger          TEXT NOT NULL DEFAULT 'issue',    -- issue|tare_create|tare_update|tare_delete|reconcile|seed
    method           TEXT NOT NULL DEFAULT 'direct',   -- direct|derived
    tare_certificate TEXT,                             -- 推导证书 JSON
    note             TEXT NOT NULL DEFAULT '',
    is_current       INTEGER NOT NULL DEFAULT 1,
    supersedes_id    INTEGER REFERENCES labels(id),
    created_at       TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (box_no, version)
);

-- 算不出有效净重的箱子标记“待复秤”。
CREATE TABLE IF NOT EXISTS reweigh_marks (
    box_no             TEXT PRIMARY KEY,
    reason             TEXT NOT NULL,                 -- not_unique|not_positive|exceeds_gross|system_inconsistent
    detail             TEXT NOT NULL DEFAULT '',
    previous_label_id  INTEGER REFERENCES labels(id),
    created_at         TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at         TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 换签/出签事件流水，换签清单按“每箱最新一条”生成。
CREATE TABLE IF NOT EXISTS relabel_events (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at       TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    box_no           TEXT NOT NULL,
    outcome          TEXT NOT NULL,                   -- issued|relabeled|reissued|pending_reweigh
    trigger          TEXT NOT NULL,
    tare_record_id   INTEGER REFERENCES tare_records(id),
    old_label_id     INTEGER REFERENCES labels(id),
    new_label_id     INTEGER REFERENCES labels(id),
    old_net_grams    TEXT,
    new_net_grams    TEXT,
    old_tare_grams   TEXT,
    new_tare_grams   TEXT,
    reason           TEXT,
    message          TEXT NOT NULL DEFAULT ''
);

-- 并箱单：两个原箱 + 一个新箱。登记时把三张现用签及其净重/筐托/毛重快照在案，
-- 之后查单用“当前空称 + 快照的筐托与毛重”复核三箱净重。
CREATE TABLE IF NOT EXISTS merges (
    id                 INTEGER PRIMARY KEY,             -- 显式分配，merge_no 用它编号
    merge_no           TEXT NOT NULL UNIQUE,            -- 如 MRG-000001
    status             TEXT NOT NULL DEFAULT 'merged',  -- merged | pending_review
    box_a              TEXT NOT NULL,                   -- 原箱 1（并箱后退出）
    box_b              TEXT NOT NULL,                   -- 原箱 2（并箱后退出）
    box_c              TEXT NOT NULL,                   -- 新箱（保留）
    tolerance_grams    TEXT NOT NULL,                   -- 净重允差（精确字符串）
    label_a_id         INTEGER NOT NULL REFERENCES labels(id),
    label_b_id         INTEGER NOT NULL REFERENCES labels(id),
    label_c_id         INTEGER NOT NULL REFERENCES labels(id),
    label_a_no         TEXT NOT NULL,                   -- 登记时三个签号快照
    label_b_no         TEXT NOT NULL,
    label_c_no         TEXT NOT NULL,
    items_a            TEXT NOT NULL,                   -- 各箱筐托件号 JSON 快照
    items_b            TEXT NOT NULL,
    items_c            TEXT NOT NULL,
    gross_a            TEXT NOT NULL,                   -- 毛重精确字符串快照
    gross_b            TEXT NOT NULL,
    gross_c            TEXT NOT NULL,
    tare_a             TEXT NOT NULL,                   -- 登记时签上空重快照
    tare_b             TEXT NOT NULL,
    tare_c             TEXT NOT NULL,
    net_a              TEXT NOT NULL,                   -- 登记时签上净重快照
    net_b              TEXT NOT NULL,
    net_c              TEXT NOT NULL,
    review_reason      TEXT,                            -- 最近一次复核原因（通过时为 NULL）
    review_detail      TEXT NOT NULL DEFAULT '',
    last_rechecked_at  TEXT,
    note               TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at         TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 已退出的箱号（只登记两个原箱；新箱不退）。出签时拒收这些箱号。
CREATE TABLE IF NOT EXISTS box_exits (
    box_no      TEXT PRIMARY KEY,
    merge_id    INTEGER NOT NULL REFERENCES merges(id) ON DELETE CASCADE,
    label_id    INTEGER NOT NULL REFERENCES labels(id),
    role        TEXT NOT NULL,                         -- source_a | source_b
    exited_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 并箱单复核流水：仅在复核状态/原因发生变化（或手工复核）时追加。
CREATE TABLE IF NOT EXISTS merge_recheck_events (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    merge_id            INTEGER NOT NULL REFERENCES merges(id) ON DELETE CASCADE,
    created_at          TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    trigger             TEXT NOT NULL,
    status              TEXT NOT NULL,
    reason              TEXT,
    detail              TEXT NOT NULL DEFAULT '',
    new_net_grams       TEXT,
    source_sum_grams    TEXT,
    difference_grams    TEXT,
    tolerance_grams     TEXT
);

CREATE INDEX IF NOT EXISTS idx_tare_items_item ON tare_record_items(item_id);
CREATE INDEX IF NOT EXISTS idx_labels_box_current ON labels(box_no, is_current);
CREATE INDEX IF NOT EXISTS idx_labels_box_version ON labels(box_no, version);
CREATE INDEX IF NOT EXISTS idx_events_box_id ON relabel_events(box_no, id);
CREATE INDEX IF NOT EXISTS idx_merges_box_a ON merges(box_a);
CREATE INDEX IF NOT EXISTS idx_merges_box_b ON merges(box_b);
CREATE INDEX IF NOT EXISTS idx_merges_box_c ON merges(box_c);
CREATE INDEX IF NOT EXISTS idx_merge_rechecks_merge ON merge_recheck_events(merge_id, id);
"""


def configure_db(path: str | Path) -> Path:
    """测试用：切换数据库路径。"""
    config.DB_PATH = Path(path)
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    return config.DB_PATH


def db_path() -> Path:
    return config.DB_PATH


def connect() -> sqlite3.Connection:
    path = config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db() -> None:
    conn = connect()
    try:
        conn.executescript(SCHEMA)
    finally:
        conn.close()


def get_db() -> Iterator[sqlite3.Connection]:
    """FastAPI 依赖：每请求一个连接（autocommit，写事务由 service 显式控制）。"""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def reset_all_data(conn: sqlite3.Connection) -> None:
    """清空全部业务数据（演示重置用）。"""
    conn.execute("DELETE FROM merge_recheck_events")
    conn.execute("DELETE FROM box_exits")
    conn.execute("DELETE FROM merges")
    conn.execute("DELETE FROM relabel_events")
    conn.execute("DELETE FROM reweigh_marks")
    conn.execute("DELETE FROM labels")
    conn.execute("DELETE FROM tare_record_items")
    conn.execute("DELETE FROM tare_records")
    conn.execute("DELETE FROM sqlite_sequence")
