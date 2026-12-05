"""并箱（两原箱并入新箱）测试：登记核对、退回、退出/留档、一次性参与、复核。"""


def reset_demo(client):
    r = client.post("/api/admin/reset")
    assert r.status_code == 200, r.text
    return r.json()


def issue(client, box, items, gross):
    r = client.post("/api/labels", json={
        "box_no": box, "items": items, "gross_grams": gross})
    assert r.status_code == 201, r.text
    return r.json()


def current_label(client, box):
    return client.get(f"/api/boxes/{box}/label").json()


def test_merge_success_saves_labels_exits_sources_and_rejects_reissue(client):
    reset_demo(client)
    a = current_label(client, "BX-1001")["label"]   # 11300 = 12500 - 1200
    b = current_label(client, "BX-1003")["label"]   # 8200  = 9000 - 800
    c = issue(client, "BX-3000", ["K-A1", "T-B1"], 20700)  # 19500 = 11300 + 8200

    r = client.post("/api/merges", json={
        "source_box_nos": ["BX-1001", "BX-1003"],
        "new_box_no": "BX-3000",
        "net_tolerance_grams": 0,
        "note": "两个半箱倒入新箱",
    })
    assert r.status_code == 201, r.text
    m = r.json()
    assert m["status"] == "merged"
    assert m["merge_no"].startswith("MRG-")
    assert m["source_box_nos"] == ["BX-1001", "BX-1003"]
    assert m["new_box_no"] == "BX-3000"
    # 保存登记时三个签号
    assert m["registered"]["a"]["label_no"] == a["label_no"]
    assert m["registered"]["b"]["label_no"] == b["label_no"]
    assert m["registered"]["c"]["label_no"] == c["label_no"]
    assert m["registered"]["a"]["label_id"] == a["id"]
    assert m["registered"]["b"]["label_id"] == b["id"]
    assert m["registered"]["c"]["label_id"] == c["id"]
    assert m["current_check"]["ok"] is True
    assert m["current_check"]["difference_grams"] == 0
    assert m["current_check"]["new_net_grams"] == 19500
    assert m["current_check"]["source_sum_grams"] == 19500

    # 两原箱退出，旧签留档（可回查但不再是现用签）
    for src, lab in (("BX-1001", a), ("BX-1003", b)):
        state = current_label(client, src)
        assert state["status"] == "exited"
        assert state["merge_no"] == m["merge_no"]
        assert state["new_box_no"] == "BX-3000"
        assert state["archived_label"]["id"] == lab["id"]
        archived = client.get(f"/api/labels/{lab['id']}").json()
        assert archived["is_current"] is False

    # 出签拒收已退出原箱号
    r = client.post("/api/labels", json={
        "box_no": "BX-1001", "items": ["K-A1", "T-B1"], "gross_grams": 13000})
    assert r.status_code == 409
    assert r.json()["code"] == "box_exited"

    # 新箱仍有效，可继续回查原签
    assert current_label(client, "BX-3000")["status"] == "valid"

    # 每个箱号只参与一次并箱：用已参与的新箱再并一次
    issue(client, "BX-4000", ["K-A2", "T-B1"], 13000)
    r = client.post("/api/merges", json={
        "source_box_nos": ["BX-1002", "BX-3000"],
        "new_box_no": "BX-4000",
        "net_tolerance_grams": 10000,
    })
    assert r.status_code == 409
    assert r.json()["code"] == "box_already_merged"
    assert r.json()["box_no"] == "BX-3000"

    # 已退出原箱也不能再当并箱对象
    r = client.post("/api/merges", json={
        "source_box_nos": ["BX-1001", "BX-1002"],
        "new_box_no": "BX-4000",
        "net_tolerance_grams": 10000,
    })
    assert r.status_code == 409
    assert r.json()["code"] == "box_exited"


def test_merge_rejections_leave_labels_and_merges_untouched(client):
    reset_demo(client)
    # 三个箱都有现用签，但净重差远超允差
    f1 = issue(client, "F-1", ["K-A1", "T-B1"], 12500)  # 11300
    f2 = issue(client, "F-2", ["K-A2", "T-B1"], 12000)  # 10700
    issue(client, "F-3", ["K-A3"], 9000)                # 8200
    assert f1["net_grams"] + f2["net_grams"] == 22000

    r = client.post("/api/merges", json={
        "source_box_nos": ["F-1", "F-2"],
        "new_box_no": "F-3",
        "net_tolerance_grams": 10,
    })
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "merge_net_mismatch"
    assert body["difference_grams"] == 8200 - 22000
    assert body["tolerance_grams"] == 10
    assert client.get("/api/merges").json()["total"] == 0
    for box in ("F-1", "F-2", "F-3"):
        assert current_label(client, box)["status"] == "valid"
    assert client.get("/api/stats").json()["exited_boxes"] == 0

    # 无现用签 -> 整单退回
    r = client.post("/api/merges", json={
        "source_box_nos": ["F-1", "NO-SUCH-BOX"],
        "new_box_no": "F-3",
        "net_tolerance_grams": 10000,
    })
    assert r.status_code == 422
    assert r.json()["code"] == "merge_label_missing"
    assert r.json()["box_no"] == "NO-SUCH-BOX"
    assert client.get("/api/merges").json()["total"] == 0
    assert current_label(client, "F-1")["status"] == "valid"

    # 三个箱号必须互不相同
    r = client.post("/api/merges", json={
        "source_box_nos": ["F-1", "F-1"],
        "new_box_no": "F-3",
        "net_tolerance_grams": 10,
    })
    assert r.status_code == 422
    r = client.post("/api/merges", json={
        "source_box_nos": ["F-1", "F-2"],
        "new_box_no": "F-2",
        "net_tolerance_grams": 10,
    })
    assert r.status_code == 422


def test_merge_query_rechecks_with_current_tare_and_marks_pending_then_recovers(client):
    reset_demo(client)
    c = issue(client, "BX-3000", ["K-A1", "T-B1"], 20700)  # 19500
    r = client.post("/api/merges", json={
        "source_box_nos": ["BX-1001", "BX-1003"],
        "new_box_no": "BX-3000",
        "net_tolerance_grams": 0,
    })
    assert r.status_code == 201, r.text
    merge_id = r.json()["id"]

    # 更正 TC-B3 300 -> 200：K-A3 = 1100-200 = 900，BX-1003 净重 8200 -> 8100；
    # 新箱不受影响，差 100g > 允差 0 -> 待复核（超差）
    r = client.patch("/api/tare-records/4", json={"total_grams": 200})
    assert r.status_code == 200, r.text
    m = client.get(f"/api/merges/{merge_id}").json()
    assert m["status"] == "pending_review"
    assert m["review_reason"] == "net_mismatch"
    assert m["current_check"]["new_net_grams"] == 19500
    assert m["current_check"]["source_sum_grams"] == 19400
    assert m["current_check"]["difference_grams"] == 100
    assert m["current_check"]["boxes"]["b"]["current_net_grams"] == 8100
    # 原单仍完整可查：三个签号快照都在，原箱保持退出
    assert m["registered"]["a"]["label_no"]
    assert m["registered"]["b"]["label_no"]
    assert m["registered"]["c"]["label_no"] == c["label_no"]
    for src in ("BX-1001", "BX-1003"):
        assert current_label(client, src)["status"] == "exited"

    # 删除 TC-B3：K-A3 组合空重无法唯一算出 -> 待复核（算不出有效净重）
    r = client.delete("/api/tare-records/4")
    assert r.status_code == 200, r.text
    m = client.get(f"/api/merges/{merge_id}").json()
    assert m["status"] == "pending_review"
    assert m["review_reason"] == "not_unique"
    assert m["current_check"]["new_net_grams"] is None
    assert m["current_check"]["boxes"]["b"]["computed"] is False
    assert m["current_check"]["boxes"]["b"]["reason"] == "not_unique"
    for src in ("BX-1001", "BX-1003"):
        assert current_label(client, src)["status"] == "exited"

    # 更正空称（补回 T-B3=300）后复核恢复通过
    r = client.post("/api/tare-records", json={
        "ref": "TC-B3-FIX", "items": ["T-B3"], "total_grams": 300})
    assert r.status_code == 201, r.text
    m = client.get(f"/api/merges/{merge_id}").json()
    assert m["status"] == "merged"
    assert m["review_reason"] is None
    assert m["current_check"]["difference_grams"] == 0
    assert m["current_check"]["ok"] is True

    # 复核流水记录“待复核 -> 恢复”
    events = client.get("/api/stats").json()
    assert events["merge_recheck_events"] >= 1
    assert events["merges_pending_review"] == 0
    # 原箱仍退出
    for src in ("BX-1001", "BX-1003"):
        assert current_label(client, src)["status"] == "exited"


def test_merge_list_filters_and_pending_count(client):
    reset_demo(client)
    issue(client, "BX-3000", ["K-A1", "T-B1"], 20700)
    r = client.post("/api/merges", json={
        "source_box_nos": ["BX-1001", "BX-1003"],
        "new_box_no": "BX-3000", "net_tolerance_grams": 0})
    assert r.status_code == 201
    lst = client.get("/api/merges").json()
    assert lst["total"] == 1 and lst["pending_review"] == 0
    one = client.get("/api/merges", params={"box_no": "BX-3000"}).json()
    assert one["total"] == 1
    none = client.get("/api/merges", params={"box_no": "BX-1002"}).json()
    assert none["total"] == 0
    assert client.get(f"/api/merges/{r.json()['id']}").json()["merge_no"] == r.json()["merge_no"]
    assert client.get("/api/merges/99999").status_code == 404
