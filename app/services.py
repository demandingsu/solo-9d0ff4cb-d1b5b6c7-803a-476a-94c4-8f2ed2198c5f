"""核心业务逻辑：空称记录录入/更正、出签、更正后的全量受影响签核对与换签。

事务约定：database.connect() 为 autocommit 模式；所有写操作在本模块的
``tx(conn)`` 显式事务内完成。矛盾闸门（RREF 相容性检查）在开事务之前执行，
因此被退回的改动不会留下任何痕迹，原记录与签均不变。
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from fractions import Fraction
from typing import Any, Iterator

from . import database
from .schemas import LabelIssue, TareRecordCreate, TareRecordUpdate
from .tare_solver import (
    Equation,
    analyze_target,
    expression_text,
    find_duplicate_set_conflict,
    fraction_from_grams,
    grams_number,
    system_consistency,
)


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


# --------------------------------------------------------------------------- #
# 序列化
# --------------------------------------------------------------------------- #

def _item_ids(conn: sqlite3.Connection, record_id: int) -> list[str]:
    rows = conn.execute(
        "SELECT item_id FROM tare_record_items WHERE record_id=? "
        "ORDER BY position ASC, rowid ASC",
        (record_id,),
    ).fetchall()
    return [r["item_id"] for r in rows]


def record_to_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    total = Fraction(row["total_grams"])
    return {
        "id": row["id"],
        "ref": row["ref"],
        "items": _item_ids(conn, row["id"]),
        "total_grams": grams_number(total),
        "total_grams_exact": str(total),
        "note": row["note"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def label_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    cert = json.loads(row["tare_certificate"]) if row["tare_certificate"] else None
    gross = Fraction(row["gross_grams"])
    tare = Fraction(row["tare_grams"])
    net = Fraction(row["net_grams"])
    return {
        "id": row["id"],
        "label_no": row["label_no"],
        "box_no": row["box_no"],
        "version": row["version"],
        "item_ids": json.loads(row["item_ids"]),
        "gross_grams": grams_number(gross),
        "tare_grams": grams_number(tare),
        "net_grams": grams_number(net),
        "gross_grams_exact": str(gross),
        "tare_grams_exact": str(tare),
        "net_grams_exact": str(net),
        "status": row["status"],
        "trigger": row["trigger"],
        "method": row["method"],
        "certificate": cert,
        "note": row["note"],
        "is_current": bool(row["is_current"]),
        "supersedes_id": row["supersedes_id"],
        "created_at": row["created_at"],
    }


def event_to_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    new_label_no = None
    if row["new_label_id"] is not None:
        lr = conn.execute(
            "SELECT label_no FROM labels WHERE id=?", (row["new_label_id"],)
        ).fetchone()
        if lr is not None:
            new_label_no = lr["label_no"]

    def num(col: str) -> int | float | None:
        return grams_number(Fraction(row[col])) if row[col] is not None else None

    return {
        "event_id": row["id"],
        "created_at": row["created_at"],
        "box_no": row["box_no"],
        "outcome": row["outcome"],
        "trigger": row["trigger"],
        "tare_record_id": row["tare_record_id"],
        "old_label_id": row["old_label_id"],
        "new_label_id": row["new_label_id"],
        "new_label_no": new_label_no,
        "old_net_grams": num("old_net_grams"),
        "new_net_grams": num("new_net_grams"),
        "old_tare_grams": num("old_tare_grams"),
        "new_tare_grams": num("new_tare_grams"),
        "reason": row["reason"],
        "message": row["message"],
    }


# --------------------------------------------------------------------------- #
# 空称记录读取与方程装载
# --------------------------------------------------------------------------- #

def list_records(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM tare_records ORDER BY id ASC").fetchall()
    return [record_to_dict(conn, r) for r in rows]


def get_record(conn: sqlite3.Connection, record_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM tare_records WHERE id=?", (record_id,)
    ).fetchone()
    return record_to_dict(conn, row) if row is not None else None


def load_equations(conn: sqlite3.Connection) -> list[Equation]:
    recs = conn.execute("SELECT * FROM tare_records ORDER BY id ASC").fetchall()
    eqs: list[Equation] = []
    for r in recs:
        eqs.append(
            Equation(
                record_id=r["id"],
                ref=r["ref"],
                items=tuple(_item_ids(conn, r["id"])),
                total=Fraction(r["total_grams"]),
            )
        )
    return eqs


def _assert_candidate_consistent(eqs: list[Equation]) -> None:
    ok, generic = system_consistency(eqs)
    if ok:
        return
    readable = find_duplicate_set_conflict(eqs) or generic or "记录矛盾"
    from .schemas import ApiError

    raise ApiError(
        409,
        "tare_conflict",
        "这次新录/更正的空称与其余记录矛盾，改动已退回；原空称记录和已出签全部照旧。",
        conflict=readable,
        reason="contradictory_records",
    )


# --------------------------------------------------------------------------- #
# 换签/待复秤内部落库（调用方必须已持有写事务）
# --------------------------------------------------------------------------- #

def _new_label_ids(conn: sqlite3.Connection, box_no: str) -> tuple[int, int, str]:
    next_id = conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM labels").fetchone()[0]
    version = conn.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 FROM labels WHERE box_no=?",
        (box_no,),
    ).fetchone()[0]
    return next_id, version, f"LBL-{next_id:06d}"


def _certificate_payload(
    analysis: Any, target: list[str], eqs: list[Equation], tare: Fraction
) -> tuple[str, str, dict[str, Any]]:
    direct = any(tuple(e.items) == tuple(target) for e in eqs)
    cert = {
        "method": "direct" if direct else "derived",
        "expression": expression_text(analysis),
        "terms": [t.to_dict() for t in analysis.certificate],
        "tare_grams": grams_number(tare),
        "tare_grams_exact": str(tare),
    }
    return "direct" if direct else "derived", json.dumps(cert, ensure_ascii=False), cert


def _apply_relabel_locked(
    conn: sqlite3.Connection,
    box: str,
    cur: sqlite3.Row | None,
    base: sqlite3.Row,
    analysis: Any,
    tare: Fraction,
    net: Fraction,
    trigger: str,
    tare_record_id: int | None,
    eqs: list[Equation],
) -> dict[str, Any]:
    target = json.loads(base["item_ids"])
    method, cert_json, _cert = _certificate_payload(analysis, target, eqs, tare)
    next_id, version, label_no = _new_label_ids(conn, box)
    old_tare = base["tare_grams"]
    old_net = base["net_grams"]

    conn.execute(
        "UPDATE labels SET is_current=0 WHERE box_no=? AND is_current=1", (box,)
    )
    conn.execute("DELETE FROM reweigh_marks WHERE box_no=?", (box,))
    conn.execute(
        """
        INSERT INTO labels (
            id, label_no, box_no, version, item_ids, gross_grams,
            tare_grams, net_grams, tare_numeric, net_numeric,
            status, trigger, method, tare_certificate, note,
            is_current, supersedes_id
        ) VALUES (?,?,?,?,?,?,?,?,?,?, 'valid', ?,?,?,?, 1, ?)
        """,
        (
            next_id,
            label_no,
            box,
            version,
            json.dumps(target, ensure_ascii=False),
            base["gross_grams"],
            str(tare),
            str(net),
            float(tare),
            float(net),
            trigger,
            method,
            cert_json,
            base["note"] or "",
            base["id"],
        ),
    )
    message = (
        f"受空称更正影响换签：空重 {grams_number(Fraction(old_tare))}g → "
        f"{grams_number(tare)}g；净重 {grams_number(Fraction(old_net))}g → "
        f"{grams_number(net)}g（新签 {label_no}）"
    )
    ev = conn.execute(
        """
        INSERT INTO relabel_events (
            box_no, outcome, trigger, tare_record_id, old_label_id,
            new_label_id, old_net_grams, new_net_grams,
            old_tare_grams, new_tare_grams, reason, message
        ) VALUES (?, 'relabeled', ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
        """,
        (
            box,
            trigger,
            tare_record_id,
            base["id"],
            next_id,
            old_net,
            str(net),
            old_tare,
            str(tare),
            message,
        ),
    )
    return {
        "box_no": box,
        "outcome": "relabeled",
        "reason": None,
        "old_label_id": base["id"],
        "new_label_id": next_id,
        "new_label_no": label_no,
        "old_net_grams": grams_number(Fraction(old_net)),
        "new_net_grams": grams_number(net),
        "old_tare_grams": grams_number(Fraction(old_tare)),
        "new_tare_grams": grams_number(tare),
        "event_id": ev.lastrowid,
        "message": message,
    }


def _mark_pending_locked(
    conn: sqlite3.Connection,
    box: str,
    cur: sqlite3.Row | None,
    base: sqlite3.Row | None,
    mark: sqlite3.Row | None,
    reason: str,
    message: str,
    trigger: str,
    tare_record_id: int | None,
) -> dict[str, Any]:
    effective = cur or base
    old_id = effective["id"] if effective is not None else None
    old_net = effective["net_grams"] if effective is not None else None
    old_tare = effective["tare_grams"] if effective is not None else None

    # 已经是同一原因的待复秤状态、且没有现行签：不重复产生事件。
    if cur is None and mark is not None and mark["reason"] == reason:
        return {
            "box_no": box,
            "outcome": "pending_unchanged",
            "reason": reason,
            "old_net_grams": grams_number(Fraction(old_net)) if old_net else None,
            "new_net_grams": None,
            "new_label_no": None,
            "message": message,
        }

    if cur is not None:
        conn.execute("UPDATE labels SET is_current=0 WHERE id=?", (cur["id"],))
    conn.execute(
        """
        INSERT INTO reweigh_marks (
            box_no, reason, detail, previous_label_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))
        ON CONFLICT(box_no) DO UPDATE SET
            reason = excluded.reason,
            detail = excluded.detail,
            previous_label_id = excluded.previous_label_id,
            updated_at = datetime('now','localtime')
        """,
        (box, reason, message, old_id),
    )
    ev = conn.execute(
        """
        INSERT INTO relabel_events (
            box_no, outcome, trigger, tare_record_id, old_label_id,
            new_label_id, old_net_grams, new_net_grams,
            old_tare_grams, new_tare_grams, reason, message
        ) VALUES (?, 'pending_reweigh', ?, ?, ?, NULL, ?, NULL, ?, NULL, ?, ?)
        """,
        (box, trigger, tare_record_id, old_id, old_net, old_tare, reason, message),
    )
    return {
        "box_no": box,
        "outcome": "pending_reweigh",
        "reason": reason,
        "old_label_id": old_id,
        "new_label_id": None,
        "new_label_no": None,
        "old_net_grams": grams_number(Fraction(old_net)) if old_net else None,
        "new_net_grams": None,
        "old_tare_grams": grams_number(Fraction(old_tare)) if old_tare else None,
        "new_tare_grams": None,
        "event_id": ev.lastrowid,
        "message": message,
    }


def _reconcile_locked(
    conn: sqlite3.Connection,
    trigger: str,
    tare_record_id: int | None = None,
) -> dict[str, Any]:
    """核对所有曾出签的箱子：重算组合空重，能变则换签，不能算则标待复秤。"""
    eqs = load_equations(conn)
    box_rows = conn.execute(
        """
        SELECT box_no FROM labels
        UNION
        SELECT box_no FROM reweigh_marks
        ORDER BY box_no
        """
    ).fetchall()

    items: list[dict[str, Any]] = []
    counts = {
        "relabeled": 0,
        "pending_reweigh": 0,
        "pending_unchanged": 0,
        "unchanged": 0,
    }

    for br in box_rows:
        box = br["box_no"]
        cur = conn.execute(
            "SELECT * FROM labels WHERE box_no=? AND is_current=1", (box,)
        ).fetchone()
        mark = conn.execute(
            "SELECT * FROM reweigh_marks WHERE box_no=?", (box,)
        ).fetchone()
        base = cur
        if base is None and mark is not None and mark["previous_label_id"] is not None:
            base = conn.execute(
                "SELECT * FROM labels WHERE id=?", (mark["previous_label_id"],)
            ).fetchone()
        if base is None:
            continue

        target = json.loads(base["item_ids"])
        gross = Fraction(base["gross_grams"])
        analysis = analyze_target(eqs, target)

        if not analysis.system_consistent:
            rep = _mark_pending_locked(
                conn, box, cur, base, mark, "system_inconsistent",
                "空称记录方程组互相矛盾，无法算出有效净重，请先核查空称记录并复秤。",
                trigger, tare_record_id,
            )
        elif not analysis.unique or analysis.tare is None:
            rep = _mark_pending_locked(
                conn, box, cur, base, mark, "not_unique",
                f"组合 [{', '.join(target)}] 的空重无法由现有空称记录唯一算出"
                "（单件空重可未知，但组合总重必须能唯一推出），请安排复秤。",
                trigger, tare_record_id,
            )
        elif analysis.tare <= 0:
            rep = _mark_pending_locked(
                conn, box, cur, base, mark, "not_positive",
                f"算出的组合空重为 {grams_number(analysis.tare)}g，不是正值，"
                "物理上不成立，请复秤。",
                trigger, tare_record_id,
            )
        elif analysis.tare > gross:
            rep = _mark_pending_locked(
                conn, box, cur, base, mark, "exceeds_gross",
                f"组合空重 {grams_number(analysis.tare)}g 超过毛重 "
                f"{grams_number(gross)}g，净重非正，请复秤。",
                trigger, tare_record_id,
            )
        else:
            tare = analysis.tare
            net = gross - tare
            if cur is not None and Fraction(cur["tare_grams"]) == tare:
                if mark is not None:
                    conn.execute("DELETE FROM reweigh_marks WHERE box_no=?", (box,))
                counts["unchanged"] += 1
                items.append({
                    "box_no": box,
                    "outcome": "unchanged",
                    "reason": None,
                    "old_net_grams": grams_number(Fraction(cur["net_grams"])),
                    "new_net_grams": grams_number(net),
                    "new_tare_grams": grams_number(tare),
                    "new_label_no": cur["label_no"],
                    "message": "空重与净重均未变化，沿用现用签。",
                })
                continue
            rep = _apply_relabel_locked(
                conn, box, cur, base, analysis, tare, net,
                trigger, tare_record_id, eqs,
            )

        counts[rep["outcome"]] = counts.get(rep["outcome"], 0) + 1
        items.append(rep)

    return {
        "trigger": trigger,
        "tare_record_id": tare_record_id,
        "checked_boxes": len(box_rows),
        "counts": counts,
        "items": items,
    }


def run_reconcile(conn: sqlite3.Connection, trigger: str = "reconcile") -> dict[str, Any]:
    with tx(conn):
        return _reconcile_locked(conn, trigger=trigger)


# --------------------------------------------------------------------------- #
# 空称记录写操作（含矛盾退回 + 全量签核对）
# --------------------------------------------------------------------------- #

def create_record(
    conn: sqlite3.Connection, payload: TareRecordCreate
) -> tuple[dict[str, Any], dict[str, Any]]:
    total_f = fraction_from_grams(payload.total_grams)
    eqs = load_equations(conn)
    candidate = Equation(None, payload.ref, tuple(payload.items), total_f)
    # 闸门在事务外：矛盾直接抛 409，库不发生任何变化。
    _assert_candidate_consistent(eqs + [candidate])

    with tx(conn):
        cur = conn.execute(
            "INSERT INTO tare_records (ref, total_grams, note) VALUES (?, ?, ?)",
            (payload.ref, str(total_f), payload.note or ""),
        )
        rid = cur.lastrowid
        for pos, item in enumerate(payload.items):
            conn.execute(
                "INSERT INTO tare_record_items (record_id, item_id, position) "
                "VALUES (?, ?, ?)",
                (rid, item, pos),
            )
        report = _reconcile_locked(conn, trigger="tare_create", tare_record_id=rid)

    return get_record(conn, rid), report  # type: ignore[return-value]


def update_record(
    conn: sqlite3.Connection, record_id: int, patch: TareRecordUpdate
) -> tuple[dict[str, Any], dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM tare_records WHERE id=?", (record_id,)
    ).fetchone()
    if row is None:
        from .schemas import ApiError

        raise ApiError(404, "tare_record_not_found", f"空称记录 #{record_id} 不存在")

    fields = patch.model_dump(exclude_unset=True)
    if not fields:
        from .schemas import ApiError

        raise ApiError(400, "empty_patch", "更正内容为空：请至少提供 items 或 total_grams")

    old_items = _item_ids(conn, record_id)
    new_items = fields.get("items", old_items)
    if "total_grams" in fields:
        new_total = fraction_from_grams(fields["total_grams"])
    else:
        new_total = Fraction(row["total_grams"])
    new_ref = fields.get("ref", row["ref"])
    new_note = fields.get("note", row["note"])

    eqs = [e for e in load_equations(conn) if e.record_id != record_id]
    candidate = Equation(record_id, new_ref, tuple(new_items), new_total)
    _assert_candidate_consistent(eqs + [candidate])

    with tx(conn):
        conn.execute(
            "UPDATE tare_records SET ref=?, total_grams=?, note=?, "
            "updated_at=datetime('now','localtime') WHERE id=?",
            (new_ref, str(new_total), new_note or "", record_id),
        )
        if "items" in fields:
            conn.execute(
                "DELETE FROM tare_record_items WHERE record_id=?", (record_id,)
            )
            for pos, item in enumerate(new_items):
                conn.execute(
                    "INSERT INTO tare_record_items (record_id, item_id, position) "
                    "VALUES (?, ?, ?)",
                    (record_id, item, pos),
                )
        report = _reconcile_locked(
            conn, trigger="tare_update", tare_record_id=record_id
        )

    return get_record(conn, record_id), report  # type: ignore[return-value]


def delete_record(
    conn: sqlite3.Connection, record_id: int
) -> tuple[dict[str, Any], dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM tare_records WHERE id=?", (record_id,)
    ).fetchone()
    if row is None:
        from .schemas import ApiError

        raise ApiError(404, "tare_record_not_found", f"空称记录 #{record_id} 不存在")
    with tx(conn):
        conn.execute("DELETE FROM tare_records WHERE id=?", (record_id,))
        report = _reconcile_locked(
            conn, trigger="tare_delete", tare_record_id=record_id
        )
    return {"deleted": record_id, "ref": row["ref"]}, report


# --------------------------------------------------------------------------- #
# 出签
# --------------------------------------------------------------------------- #

def issue_label(conn: sqlite3.Connection, payload: LabelIssue) -> dict[str, Any]:
    from .schemas import ApiError

    eqs = load_equations(conn)
    analysis = analyze_target(eqs, payload.items)
    gross = fraction_from_grams(payload.gross_grams)

    if not analysis.system_consistent:
        raise ApiError(
            409,
            "tare_system_inconsistent",
            "现有空称记录互相矛盾，无法计算净重，请先更正矛盾的空称记录。",
        )
    if not analysis.unique or analysis.tare is None:
        raise ApiError(
            422,
            "tare_not_unique",
            f"箱 {payload.box_no} 所用筐托组合 [{', '.join(payload.items)}] "
            "的组合空重无法唯一算出，按规则不能出签；请补录成套空称或对该箱复秤。",
            code_detail="目标组合总重不被现有空称方程唯一确定",
            items=payload.items,
        )

    tare = analysis.tare
    if tare <= 0:
        raise ApiError(
            422,
            "tare_not_positive",
            f"组合空重 {grams_number(tare)}g 不是正值，按规则不能出签。",
            tare_grams=grams_number(tare),
        )
    if tare > gross:
        raise ApiError(
            422,
            "tare_exceeds_gross",
            f"组合空重 {grams_number(tare)}g 不小于毛重 {grams_number(gross)}g"
            "（空重不得超过毛重），净重非正，按规则不能出签。",
            tare_grams=grams_number(tare),
            gross_grams=grams_number(gross),
            net_grams=grams_number(gross - tare),
        )

    net = gross - tare
    with tx(conn):
        cur = conn.execute(
            "SELECT * FROM labels WHERE box_no=? AND is_current=1",
            (payload.box_no,),
        ).fetchone()
        next_id, version, label_no = _new_label_ids(conn, payload.box_no)
        method, cert_json, _cert = _certificate_payload(
            analysis, payload.items, eqs, tare
        )

        conn.execute(
            """
            INSERT INTO labels (
                id, label_no, box_no, version, item_ids, gross_grams,
                tare_grams, net_grams, tare_numeric, net_numeric,
                status, trigger, method, tare_certificate, note,
                is_current, supersedes_id
            ) VALUES (?,?,?,?,?,?,?,?,?,?, 'valid', 'issue', ?,?,?, 1, ?)
            """,
            (
                next_id,
                label_no,
                payload.box_no,
                version,
                json.dumps(payload.items, ensure_ascii=False),
                str(gross),
                str(tare),
                str(net),
                float(tare),
                float(net),
                method,
                cert_json,
                payload.note or "",
                cur["id"] if cur is not None else None,
            ),
        )
        if cur is not None:
            conn.execute(
                "UPDATE labels SET is_current=0 WHERE box_no=? AND is_current=1",
                (payload.box_no,),
            )
            conn.execute(
                "DELETE FROM reweigh_marks WHERE box_no=?", (payload.box_no,)
            )
            same_net = Fraction(cur["net_grams"]) == net
            outcome = "reissued" if same_net else "relabeled"
            message = (
                f"同箱重新出签（新签 {label_no}）；净重 "
                f"{grams_number(Fraction(cur['net_grams']))}g → {grams_number(net)}g"
            )
        else:
            outcome = "issued"
            message = f"首次出签 {label_no}：空重 {grams_number(tare)}g，净重 {grams_number(net)}g"

        conn.execute(
            """
            INSERT INTO relabel_events (
                box_no, outcome, trigger, tare_record_id, old_label_id,
                new_label_id, old_net_grams, new_net_grams,
                old_tare_grams, new_tare_grams, reason, message
            ) VALUES (?, ?, 'issue', NULL, ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                payload.box_no,
                outcome,
                cur["id"] if cur is not None else None,
                next_id,
                cur["net_grams"] if cur is not None else None,
                str(net),
                cur["tare_grams"] if cur is not None else None,
                str(tare),
                message,
            ),
        )

    row = conn.execute("SELECT * FROM labels WHERE id=?", (next_id,)).fetchone()
    return label_to_dict(row)


def get_label(conn: sqlite3.Connection, label_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM labels WHERE id=?", (label_id,)).fetchone()
    return label_to_dict(row) if row is not None else None


def list_labels(
    conn: sqlite3.Connection, box_no: str | None = None, current_only: bool = False
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM labels"
    where: list[str] = []
    params: list[Any] = []
    if box_no:
        where.append("box_no=?")
        params.append(box_no)
    if current_only:
        where.append("is_current=1")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY box_no ASC, version DESC, id DESC"
    return [label_to_dict(r) for r in conn.execute(sql, params).fetchall()]


def current_box_label(conn: sqlite3.Connection, box_no: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM labels WHERE box_no=? AND is_current=1", (box_no,)
    ).fetchone()
    if row is not None:
        return {"status": "valid", "box_no": box_no, "label": label_to_dict(row)}
    mark = conn.execute(
        "SELECT * FROM reweigh_marks WHERE box_no=?", (box_no,)
    ).fetchone()
    if mark is not None:
        prev = None
        if mark["previous_label_id"] is not None:
            prow = conn.execute(
                "SELECT * FROM labels WHERE id=?", (mark["previous_label_id"],)
            ).fetchone()
            prev = label_to_dict(prow) if prow is not None else None
        return {
            "status": "pending_reweigh",
            "box_no": box_no,
            "reason": mark["reason"],
            "message": mark["detail"],
            "updated_at": mark["updated_at"],
            "previous_label": prev,
        }
    return None


# --------------------------------------------------------------------------- #
# 换签清单与统计
# --------------------------------------------------------------------------- #

def relabel_list(
    conn: sqlite3.Connection,
    history: bool = False,
    box_no: str | None = None,
    limit: int = 300,
) -> dict[str, Any]:
    if history:
        sql = "SELECT * FROM relabel_events"
        where = []
        params: list[Any] = []
        if box_no:
            where.append("box_no=?")
            params.append(box_no)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        return {"mode": "history", "total": len(rows),
                "items": [event_to_dict(conn, r) for r in rows]}

    # 清单主体：每箱最新一条换签/待复秤事件。
    sql = """
        SELECT e.* FROM relabel_events e
        JOIN (
            SELECT box_no, MAX(id) AS mid FROM relabel_events
            {where}
            GROUP BY box_no
        ) m ON e.id = m.mid
        ORDER BY e.id DESC
        LIMIT ?
    """.format(where="WHERE box_no=?" if box_no else "")
    params: list[Any] = []
    if box_no:
        params.append(box_no)
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    items = [event_to_dict(conn, r) for r in rows]

    # 事件 outcome 与清单汇总键的映射（relabeled 即“净重变了的换签”）
    outcome_to_summary = {
        "relabeled": "changed",
        "pending_reweigh": "pending_reweigh",
        "issued": "issued",
        "reissued": "reissued",
    }
    summary = {"changed": 0, "pending_reweigh": 0, "issued": 0, "reissued": 0}
    for it in items:
        key = outcome_to_summary.get(it["outcome"])
        if key is not None:
            summary[key] += 1
    pending_boxes = conn.execute(
        "SELECT COUNT(*) AS c FROM reweigh_marks"
    ).fetchone()["c"]
    current_labels = conn.execute(
        "SELECT COUNT(*) AS c FROM labels WHERE is_current=1"
    ).fetchone()["c"]
    return {
        "mode": "latest_per_box",
        "summary": summary,
        "pending_boxes": pending_boxes,
        "current_labels": current_labels,
        "total_boxes_in_list": len(items),
        "items": items,
    }


def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    def count(sql: str) -> int:
        return conn.execute(sql).fetchone()[0]

    return {
        "tare_records": count("SELECT COUNT(*) FROM tare_records"),
        "tare_piece_rows": count("SELECT COUNT(*) FROM tare_record_items"),
        "distinct_piece_ids": count(
            "SELECT COUNT(DISTINCT item_id) FROM tare_record_items"
        ),
        "label_versions": count("SELECT COUNT(*) FROM labels"),
        "current_labels": count("SELECT COUNT(*) FROM labels WHERE is_current=1"),
        "pending_reweigh_boxes": count("SELECT COUNT(*) FROM reweigh_marks"),
        "relabel_events": count("SELECT COUNT(*) FROM relabel_events"),
    }
