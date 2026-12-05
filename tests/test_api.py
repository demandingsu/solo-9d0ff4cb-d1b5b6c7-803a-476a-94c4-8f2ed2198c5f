"""端到端 API 测试：出签规则、矛盾退回、更正传播、换签清单、待复秤与版本认新。"""

import pytest


def reset_demo(client):
    r = client.post("/api/admin/reset")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reset"] is True
    assert body["records"] == 5
    assert body["labels"] == 3
    return body


def test_health_and_docs(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").status_code == 200


def test_seed_dataset_self_consistent_and_labels_valid(client):
    reset_demo(client)
    records = client.get("/api/tare-records").json()
    assert [r["ref"] for r in records] == ["TC-A1", "TC-A2", "TC-A3", "TC-B3", "TC-K3"]

    for box, net in [("BX-1001", 11300), ("BX-1002", 10700), ("BX-1003", 8200)]:
        r = client.get(f"/api/boxes/{box}/label")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "valid"
        assert body["label"]["net_grams"] == net, (box, body["label"]["net_grams"])

    # 种子出签各产生一条 issued 事件，换签清单初始有 3 条
    rl = client.get("/api/relabel-list").json()
    assert rl["summary"]["issued"] == 3
    assert rl["pending_boxes"] == 0


def test_issue_label_rules_and_errors(client):
    reset_demo(client)

    # 正常直接出签
    r = client.post("/api/labels", json={
        "box_no": "BX-2001", "items": ["K-A1", "T-B1"], "gross_grams": 13000})
    assert r.status_code == 201, r.text
    lab = r.json()
    assert lab["label_no"].startswith("LBL-")
    assert lab["tare_grams"] == 1200
    assert lab["net_grams"] == 11800
    assert lab["method"] == "direct"
    assert lab["certificate"]["terms"][0]["ref"] == "TC-A1"

    # 组合无法唯一算出 -> 拒绝出签
    r = client.post("/api/labels", json={
        "box_no": "BX-2002", "items": ["K-ONLY"], "gross_grams": 8000})
    assert r.status_code == 422
    assert r.json()["code"] == "tare_not_unique"

    # 空重超过毛重 -> 拒绝出签
    r = client.post("/api/labels", json={
        "box_no": "BX-2003", "items": ["K-A1", "T-B1"], "gross_grams": 1000})
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "tare_exceeds_gross"
    assert body["tare_grams"] == 1200

    # 入参校验
    assert client.post("/api/tare-records", json={
        "items": [], "total_grams": 1}).status_code == 422
    assert client.post("/api/tare-records", json={
        "items": ["A"], "total_grams": -5}).status_code == 422
    assert client.post("/api/tare-records", json={
        "items": ["A", "A"], "total_grams": 10}).status_code == 422
    assert client.post("/api/labels", json={
        "box_no": "", "items": ["A"], "gross_grams": 10}).status_code == 422


def test_contradictory_create_is_rejected_and_nothing_changes(client):
    reset_demo(client)
    before = client.get("/api/tare-records").json()
    before_nets = {
        b: client.get(f"/api/boxes/{b}/label").json()["label"]["net_grams"]
        for b in ["BX-1001", "BX-1002", "BX-1003"]
    }

    r = client.post("/api/tare-records", json={
        "ref": "TC-BAD", "items": ["K-A1", "T-B1"], "total_grams": 999})
    assert r.status_code == 409
    body = r.json()
    assert body["code"] == "tare_conflict"
    assert "矛盾" in body["conflict"]

    after = client.get("/api/tare-records").json()
    assert len(after) == len(before) == 5
    assert all(r["ref"] != "TC-BAD" for r in after)
    # 原记录重量照旧
    tc_a1 = next(r for r in after if r["ref"] == "TC-A1")
    assert tc_a1["total_grams"] == 1200
    # 签照旧
    for b, net in before_nets.items():
        cur = client.get(f"/api/boxes/{b}/label").json()["label"]
        assert cur["net_grams"] == net


def test_correction_propagates_to_all_affected_labels_and_relist(client):
    reset_demo(client)
    recs = client.get("/api/tare-records").json()
    tc_a1 = next(r for r in recs if r["ref"] == "TC-A1")

    # 先给 BX-2001 出一张签，它也直接使用 TC-A1
    r = client.post("/api/labels", json={
        "box_no": "BX-2001", "items": ["K-A1", "T-B1"], "gross_grams": 13000})
    assert r.status_code == 201

    # 更正 TC-A1 总重 1200 -> 1180（与其余记录仍相容）
    r = client.patch(f"/api/tare-records/{tc_a1['id']}", json={"total_grams": 1180})
    assert r.status_code == 200, r.text
    report = r.json()["reconciliation"]
    assert report["checked_boxes"] == 4
    assert report["counts"]["relabeled"] == 3
    assert report["counts"]["unchanged"] == 1

    affected = {it["box_no"]: it for it in report["items"] if it["outcome"] == "relabeled"}
    assert affected["BX-1001"]["old_net_grams"] == 11300
    assert affected["BX-1001"]["new_net_grams"] == 11320
    assert affected["BX-1002"]["old_net_grams"] == 10700
    assert affected["BX-1002"]["new_net_grams"] == 10720  # 1180+1350-1250=1280
    assert affected["BX-2001"]["new_net_grams"] == 11820
    unchanged = [it for it in report["items"] if it["outcome"] == "unchanged"]
    assert len(unchanged) == 1 and unchanged[0]["box_no"] == "BX-1003"

    # 换签清单（每箱最新一条）
    rl = client.get("/api/relabel-list").json()
    assert rl["summary"]["changed"] == 3
    assert rl["summary"]["issued"] == 1  # BX-1003 从未受影响，仍是种子 issued
    by_box = {it["box_no"]: it for it in rl["items"]}
    assert by_box["BX-1001"]["outcome"] == "relabeled"
    assert by_box["BX-1001"]["old_net_grams"] == 11300
    assert by_box["BX-1001"]["new_net_grams"] == 11320
    assert by_box["BX-1001"]["new_label_no"]

    # 同箱只认新签：当前签是 v2，旧版本仍可按 ID 查到但 is_current=False
    cur = client.get("/api/boxes/BX-1001/label").json()
    assert cur["status"] == "valid"
    assert cur["label"]["version"] == 2
    assert cur["label"]["net_grams"] == 11320
    versions = client.get("/api/labels", params={"box_no": "BX-1001"}).json()
    assert len(versions) == 2
    current = [v for v in versions if v["is_current"]]
    assert len(current) == 1 and current[0]["version"] == 2
    old_id = by_box["BX-1001"]["old_label_id"]
    old = client.get(f"/api/labels/{old_id}").json()
    assert old["is_current"] is False and old["version"] == 1
    # current_only 过滤
    only_cur = client.get("/api/labels", params={"box_no": "BX-1001", "current_only": True}).json()
    assert len(only_cur) == 1


def test_correction_can_make_combo_uncomputable_then_recover(client):
    reset_demo(client)
    recs = client.get("/api/tare-records").json()
    tc_a3 = next(r for r in recs if r["ref"] == "TC-A3")

    # 把 TC-A3 的件号 T-B2 更正成从未出现的 T-B9：
    # BX-1002 的 K-A2+T-B1 组合失去推导链 -> 待复秤
    r = client.patch(f"/api/tare-records/{tc_a3['id']}",
                     json={"items": ["K-A1", "T-B9"]})
    assert r.status_code == 200, r.text
    report = r.json()["reconciliation"]
    pending = [it for it in report["items"] if it["outcome"] == "pending_reweigh"]
    assert len(pending) == 1
    assert pending[0]["box_no"] == "BX-1002"
    assert pending[0]["reason"] == "not_unique"
    assert pending[0]["old_net_grams"] == 10700

    box = client.get("/api/boxes/BX-1002/label").json()
    assert box["status"] == "pending_reweigh"
    assert box["reason"] == "not_unique"
    assert box["previous_label"]["net_grams"] == 10700

    rl = client.get("/api/relabel-list").json()
    entry = next(it for it in rl["items"] if it["box_no"] == "BX-1002")
    assert entry["outcome"] == "pending_reweigh"
    assert entry["new_net_grams"] is None
    assert rl["pending_boxes"] == 1

    # 其余箱子不受影响
    assert client.get("/api/boxes/BX-1001/label").json()["label"]["net_grams"] == 11300

    # 恢复件号 -> 重新算出并换出新签（同箱只认新签）
    r = client.patch(f"/api/tare-records/{tc_a3['id']}",
                     json={"items": ["K-A1", "T-B2"]})
    assert r.status_code == 200
    report = r.json()["reconciliation"]
    relab = [it for it in report["items"] if it["box_no"] == "BX-1002"
             and it["outcome"] == "relabeled"]
    assert len(relab) == 1 and relab[0]["new_net_grams"] == 10700

    box = client.get("/api/boxes/BX-1002/label").json()
    assert box["status"] == "valid"
    assert box["label"]["version"] == 2
    assert box["label"]["net_grams"] == 10700
    assert client.get("/api/relabel-list").json()["pending_boxes"] == 0


def test_contradictory_patch_rolls_back_record_and_labels(client):
    reset_demo(client)
    recs = client.get("/api/tare-records").json()
    tc_a1 = next(r for r in recs if r["ref"] == "TC-A1")

    # 先加一条与 TC-A1 同组合同重量的冗余记录（相容）
    r = client.post("/api/tare-records", json={
        "ref": "TC-DUP", "items": ["K-A1", "T-B1"], "total_grams": 1200})
    assert r.status_code == 201

    # 再把 TC-DUP 改成 500 -> 与 TC-A1=1200 矛盾 -> 退回
    dup_id = r.json()["id"]
    r = client.patch(f"/api/tare-records/{dup_id}", json={"total_grams": 500})
    assert r.status_code == 409 and r.json()["code"] == "tare_conflict"

    dup = client.get(f"/api/tare-records/{dup_id}").json()
    assert dup["total_grams"] == 1200
    a1 = client.get(f"/api/tare-records/{tc_a1['id']}").json()
    assert a1["total_grams"] == 1200
    assert client.get("/api/boxes/BX-1001/label").json()["label"]["net_grams"] == 11300

    # 对不存在的记录更正 -> 404；空补丁 -> 400
    assert client.patch("/api/tare-records/99999", json={"total_grams": 1}).status_code == 404
    assert client.patch(f"/api/tare-records/{dup_id}", json={}).status_code == 400


def test_reconcile_is_idempotent(client):
    reset_demo(client)
    r = client.post("/api/relabel/reconcile")
    assert r.status_code == 200
    report = r.json()
    assert report["counts"]["relabeled"] == 0
    assert report["counts"]["pending_reweigh"] == 0
    # 种子三签结果不变 -> 全部 unchanged
    assert report["counts"]["unchanged"] == 3


def test_not_positive_gate_through_api(client):
    # 构造代数上自洽但推出单件空重为负的记录组
    for ref, items, total in [
        ("R1", ["A", "B"], 10),
        ("R2", ["B", "C"], 100),
        ("R3", ["A", "C"], 10),
    ]:
        r = client.post("/api/tare-records", json={"ref": ref, "items": items, "total_grams": total})
        assert r.status_code == 201, r.text

    r = client.post("/api/labels", json={
        "box_no": "NEG-1", "items": ["A"], "gross_grams": 1000})
    assert r.status_code == 422
    assert r.json()["code"] == "tare_not_positive"


def test_admin_disabled_then_enabled(client, monkeypatch):
    from app import config

    config.ENABLE_ADMIN = False
    try:
        r = client.post("/api/admin/reset")
        assert r.status_code == 404
        assert r.json()["code"] == "admin_disabled"
    finally:
        config.ENABLE_ADMIN = True

    assert client.post("/api/admin/reset").status_code == 200


def test_admin_wipe_and_route_aliases(client):
    reset_demo(client)
    r = client.post("/api/admin/wipe")
    assert r.status_code == 200, r.text
    stats = r.json()["stats"]
    assert stats["tare_records"] == 0
    assert stats["label_versions"] == 0
    assert stats["relabel_events"] == 0
    assert client.get("/api/tare-records").json() == []

    r = client.post("/api/tare-records", json={
        "ref": "X1", "items": ["P1", "Q1"], "total_grams": 500})
    assert r.status_code == 201, r.text
    rid = r.json()["id"]

    # /api/net-labels 别名出签
    r = client.post("/api/net-labels", json={
        "box_no": "B1", "items": ["P1", "Q1"], "gross_grams": 1500})
    assert r.status_code == 201, r.text
    assert r.json()["net_grams"] == 1000

    # PUT 别名更正（只改备注，重量不变 -> 不换签）
    r = client.put(f"/api/tare-records/{rid}", json={"note": "put alias"})
    assert r.status_code == 200, r.text
    assert r.json()["note"] == "put alias"
    assert client.get("/api/boxes/B1/label").json()["label"]["version"] == 1

    # /correct 别名更正重量 500 -> 520 -> B1 自动换签 v2，净重 980
    r = client.post(f"/api/tare-records/{rid}/correct", json={"total_grams": 520})
    assert r.status_code == 200, r.text
    assert r.json()["total_grams"] == 520
    cur = client.get("/api/boxes/B1/label").json()["label"]
    assert cur["version"] == 2 and cur["net_grams"] == 980


def test_stats_and_history_endpoint(client):
    reset_demo(client)
    stats = client.get("/api/stats").json()
    assert stats["tare_records"] == 5
    assert stats["current_labels"] == 3
    assert stats["relabel_events"] == 3

    history = client.get("/api/relabel-list", params={"history": "true"}).json()
    assert history["mode"] == "history"
    assert history["total"] >= 3
    one = client.get("/api/relabel-list", params={"box_no": "BX-1001"}).json()
    assert all(it["box_no"] == "BX-1001" for it in one["items"])
