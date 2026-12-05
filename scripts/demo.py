#!/usr/bin/env python3
"""分装台净重标签 API —— 端到端演示与自测脚本（仅用 Python 标准库）。

用法：
    python3 scripts/demo.py [BASE_URL]
默认 BASE_URL=http://127.0.0.1:8000

建议先启动服务：
    docker compose up --build        # 或本地：
    NETLABEL_SEED_DEMO=1 NETLABEL_ENABLE_ADMIN=1 \
      python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE_URL", sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
FAILURES: list[str] = []
STEP = 0


def check(name: str, cond: bool, detail: object = "") -> None:
    if cond:
        print(f"  ✅ {name}")
    else:
        print(f"  ❌ {name}  -> {detail}")
        FAILURES.append(name)


def step(title: str) -> None:
    global STEP
    STEP += 1
    print(f"\n===== 步骤 {STEP}：{title} =====")


def call(method: str, path: str, body: dict | None = None):
    url = BASE + path
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"raw": raw}
        return exc.code, payload


def wait_for_health() -> None:
    print(f"等待服务 {BASE}/healthz ...")
    for _ in range(60):
        try:
            status, body = call("GET", "/healthz")
            if status == 200 and body.get("status") == "ok":
                print(f"  服务已就绪：{body.get('app')} v{body.get('version')}")
                return
        except Exception:
            pass
        time.sleep(0.5)
    raise SystemExit(f"服务在 {BASE} 不可用，请先启动（docker compose up --build）")


def main() -> int:
    print(f"分装台净重标签 API 端到端演示，目标：{BASE}")
    print(f"Swagger 文档：{BASE}/docs")
    wait_for_health()

    # 0. 重置为内置演示数据，保证脚本可重复
    step("重置演示数据（5 条成套空称 + 3 张现用签）")
    status, body = call("POST", "/api/admin/reset")
    check("admin reset 返回 200", status == 200, (status, body))
    check("写入 5 条空称记录", body.get("records") == 5, body)
    check("写入 3 张签", body.get("labels") == 3, body)

    status, records = call("GET", "/api/tare-records")
    check("查询空称列表 200", status == 200, status)
    by_ref = {r["ref"]: r for r in records}
    tc_a1_id = by_ref["TC-A1"]["id"]
    tc_a3_id = by_ref["TC-A3"]["id"]
    print("  空称记录：")
    for r in records:
        print(f"    #{r['id']} {r['ref']:<6} {','.join(r['items']):<16} {r['total_grams']}g")

    # 1. 正常出签（直接命中成套记录）
    step("给新箱 BX-2001 出签：K-A1+T-B1，毛重 13000g")
    status, lab = call("POST", "/api/labels", {
        "box_no": "BX-2001", "items": ["K-A1", "T-B1"], "gross_grams": 13000})
    check("出签返回 201", status == 201, (status, lab))
    check("空重=1200g（直接命中 TC-A1）", lab.get("tare_grams") == 1200, lab)
    check("净重=11800g", lab.get("net_grams") == 11800, lab)
    check("证书显示 direct", lab.get("method") == "direct", lab.get("method"))
    print(f"  签号 {lab.get('label_no')}，证书：{lab.get('certificate', {}).get('expression')}")

    # 2. 组合算不出 -> 拒签
    step("对无法唯一确定空重的组合 K-ONLY 出签（应拒绝）")
    status, err = call("POST", "/api/labels", {
        "box_no": "BX-2002", "items": ["K-ONLY"], "gross_grams": 8000})
    check("返回 422", status == 422, (status, err))
    check("错误码 tare_not_unique", err.get("code") == "tare_not_unique", err)
    print(f"  拦截原因：{err.get('message')}")

    # 3. 空重超过毛重 -> 拒签
    step("毛重 1000g < 组合空重 1200g 出签（应拒绝）")
    status, err = call("POST", "/api/labels", {
        "box_no": "BX-2003", "items": ["K-A1", "T-B1"], "gross_grams": 1000})
    check("返回 422", status == 422, (status, err))
    check("错误码 tare_exceeds_gross", err.get("code") == "tare_exceeds_gross", err)

    # 4. 矛盾新录 -> 409 退回
    step("录入与 TC-A1 矛盾的新空称（同组 999g，应整次退回）")
    status, err = call("POST", "/api/tare-records", {
        "ref": "TC-BAD", "items": ["K-A1", "T-B1"], "total_grams": 999})
    check("返回 409", status == 409, (status, err))
    check("错误码 tare_conflict", err.get("code") == "tare_conflict", err)
    print(f"  矛盾说明：{err.get('conflict')}")
    status, records = call("GET", "/api/tare-records")
    check("记录数仍是 5（未写入）", len(records) == 5, len(records))
    check("TC-A1 仍是 1200g", next(r for r in records if r["ref"] == "TC-A1")["total_grams"] == 1200)

    # 5. 合法更正 TC-A1 1200 -> 1180，自动查全受影响签
    step("更正 TC-A1 总重 1200 -> 1180（系统应自动核对全部箱子）")
    status, updated = call("PATCH", f"/api/tare-records/{tc_a1_id}", {"total_grams": 1180})
    check("更正返回 200", status == 200, (status, updated))
    report = updated.get("reconciliation", {})
    counts = report.get("counts", {})
    check("核对了 4 个箱子", report.get("checked_boxes") == 4, report)
    check("3 张签净重变化并换签", counts.get("relabeled") == 3, counts)
    check("BX-1003 不受影响（unchanged=1）", counts.get("unchanged") == 1, counts)
    affected = {it["box_no"]: it for it in report.get("items", [])}
    check("BX-1001 净重 11300 -> 11320",
          affected["BX-1001"]["new_net_grams"] == 11320
          and affected["BX-1001"]["old_net_grams"] == 11300, affected.get("BX-1001"))
    check("BX-1002 派生空重变 1280，净重 10700 -> 10720",
          affected["BX-1002"]["new_net_grams"] == 10720, affected.get("BX-1002"))
    check("BX-2001 净重 11800 -> 11820",
          affected["BX-2001"]["new_net_grams"] == 11820, affected.get("BX-2001"))
    for box in ["BX-1001", "BX-1002", "BX-2001"]:
        it = affected[box]
        print(f"  换签 {box}: {it['old_net_grams']}g -> {it['new_net_grams']}g "
              f"（新签 {it['new_label_no']}）")

    # 6. 换签清单
    step("查询 GET /api/relabel-list 换签清单")
    status, rl = call("GET", "/api/relabel-list")
    check("清单 200", status == 200, status)
    latest = {it["box_no"]: it for it in rl["items"]}
    check("清单含 BX-1001 且为 changed/relabeled",
          latest.get("BX-1001", {}).get("outcome") == "relabeled"
          and latest["BX-1001"]["new_net_grams"] == 11320, latest.get("BX-1001"))
    check("清单含 BX-1002 新值 10720",
          latest.get("BX-1002", {}).get("new_net_grams") == 10720, latest.get("BX-1002"))
    print(f"  汇总：{rl['summary']}，待复秤箱数：{rl['pending_boxes']}")

    # 7. 同箱只认新签
    step("验证同箱只认新签：BX-1001 当前签应为 v2 / 11320g")
    status, cur = call("GET", "/api/boxes/BX-1001/label")
    check("当前签状态 valid", cur.get("status") == "valid", cur)
    check("版本号 v2", cur["label"]["version"] == 2, cur["label"])
    check("当前净重 11320", cur["label"]["net_grams"] == 11320, cur["label"])
    status, versions = call("GET", "/api/labels?box_no=BX-1001")
    currents = [v for v in versions if v["is_current"]]
    check("BX-1001 恰好 1 张现用签", len(currents) == 1 and currents[0]["version"] == 2, versions)
    old_id = latest["BX-1001"]["old_label_id"]
    status, old = call("GET", f"/api/labels/{old_id}")
    check("旧签仍可追溯但 is_current=false", old.get("is_current") is False, old)

    # 8. 更正件号导致推导链断裂 -> 待复秤
    step("更正 TC-A3 件号 T-B2 -> T-B9，使 BX-1002 组合无法唯一计算")
    status, updated = call("PATCH", f"/api/tare-records/{tc_a3_id}",
                          {"items": ["K-A1", "T-B9"]})
    check("更正返回 200", status == 200, (status, updated))
    report = updated.get("reconciliation", {})
    pending = [it for it in report.get("items", []) if it["outcome"] == "pending_reweigh"]
    check("恰好 1 箱待复秤：BX-1002 / not_unique",
          len(pending) == 1 and pending[0]["box_no"] == "BX-1002"
          and pending[0]["reason"] == "not_unique", report)
    print(f"  待复秤说明：{pending[0]['message'] if pending else ''}")

    status, box = call("GET", "/api/boxes/BX-1002/label")
    check("BX-1002 当前状态 pending_reweigh", box.get("status") == "pending_reweigh", box)
    check("原因 not_unique", box.get("reason") == "not_unique", box)

    status, rl = call("GET", "/api/relabel-list")
    entry = next((it for it in rl["items"] if it["box_no"] == "BX-1002"), None)
    check("换签清单中 BX-1002 标待复秤且无新值",
          entry and entry["outcome"] == "pending_reweigh" and entry["new_net_grams"] is None, entry)
    check("pending_boxes=1", rl["pending_boxes"] == 1, rl)

    # 9. 恢复件号 -> 重新出有效新签
    # 注意：步骤 6 已把 TC-A1 更正为 1180，所以 BX-1002 当前派生空重为
    # 1180+1350-1250=1280，恢复后净重仍是 10720（经历待复秤后换出 v3 新签）。
    step("把 TC-A3 件号改回 K-A1+T-B2，BX-1002 恢复有效并换出新签")
    status, updated = call("PATCH", f"/api/tare-records/{tc_a3_id}",
                            {"items": ["K-A1", "T-B2"]})
    check("恢复更正 200", status == 200, (status, updated))
    report = updated.get("reconciliation", {})
    relab = [it for it in report.get("items", [])
             if it["box_no"] == "BX-1002" and it["outcome"] == "relabeled"]
    check("BX-1002 重新换签，净重 10720（TC-A1 更正后的基准）",
          len(relab) == 1 and relab[0]["new_net_grams"] == 10720, report)
    status, box = call("GET", "/api/boxes/BX-1002/label")
    check("BX-1002 恢复 valid，版本 v3，净重 10720",
          box.get("status") == "valid" and box["label"]["version"] == 3
          and box["label"]["net_grams"] == 10720, box)

    # 10. 幂等核对
    step("再次触发全量核对（应幂等，无新换签）")
    status, report = call("POST", "/api/relabel/reconcile")
    check("reconcile 200", status == 200, status)
    check("无 relabeled / pending 转换",
          report["counts"]["relabeled"] == 0 and report["counts"]["pending_reweigh"] == 0,
          report["counts"])
    check("3 张种子签 + BX-2001 等结果均 unchanged",
          report["counts"]["unchanged"] == 4, report["counts"])

    # 11. 更正矛盾退回（针对更正动作本身）
    step("追加同组冗余记录 TC-DUP=1180，再把它更正成 500（应矛盾退回）")
    status, dup = call("POST", "/api/tare-records", {
        "ref": "TC-DUP", "items": ["K-A1", "T-B1"], "total_grams": 1180})
    check("冗余同重记录录入 201", status == 201, (status, dup))
    dup_id = dup["id"]
    status, err = call("PATCH", f"/api/tare-records/{dup_id}", {"total_grams": 500})
    check("矛盾更正返回 409", status == 409 and err.get("code") == "tare_conflict", (status, err))
    status, dup_after = call("GET", f"/api/tare-records/{dup_id}")
    check("TC-DUP 重量保持 1180（改动退回）", dup_after["total_grams"] == 1180, dup_after)
    status, cur = call("GET", "/api/boxes/BX-1001/label")
    check("BX-1001 现用签仍为 11320（签照旧）", cur["label"]["net_grams"] == 11320, cur)

    # 收尾统计（第一阶段：空称/出签/换签）
    status, stats = call("GET", "/api/stats")
    print("\n===== 第一阶段库内统计 =====")
    print(json.dumps(stats, ensure_ascii=False, indent=2))

    # 12. 并箱独立场景：重置回种子，保证数字确定
    step("重置演示数据，演示并箱：BX-1001 + BX-1003 倒入新箱 BX-3000")
    status, body = call("POST", "/api/admin/reset")
    check("重置返回 200 且 5 条空称 / 3 张签", status == 200 and body.get("records") == 5
          and body.get("labels") == 3, (status, body))
    _, cur1001 = call("GET", "/api/boxes/BX-1001/label")
    _, cur1003 = call("GET", "/api/boxes/BX-1003/label")
    net_a = cur1001["label"]["net_grams"]      # 11300
    net_b = cur1003["label"]["net_grams"]      # 8200
    lab_a = cur1001["label"]["label_no"]
    lab_b = cur1003["label"]["label_no"]
    source_sum = net_a + net_b
    print(f"  原箱 BX-1001={net_a}g（{lab_a}），BX-1003={net_b}g（{lab_b}），合计 {source_sum}g")

    # 新箱先出签：净重 = 两原箱合计
    status, lab_c = call("POST", "/api/labels", {
        "box_no": "BX-3000", "items": ["K-A1", "T-B1"],
        "gross_grams": source_sum + 1200})
    check("新箱 BX-3000 出签 201", status == 201, (status, lab_c))
    check(f"新箱净重={source_sum}g（与两原箱合计相等）",
          lab_c.get("net_grams") == source_sum, lab_c)
    lab_c_no = lab_c["label_no"]

    status, merge = call("POST", "/api/merges", {
        "source_box_nos": ["BX-1001", "BX-1003"],
        "new_box_no": "BX-3000",
        "net_tolerance_grams": 5,
        "note": "两个半箱倒入新箱，登记并箱",
    })
    check("并箱登记返回 201", status == 201, (status, merge))
    check("并箱状态 merged", merge.get("status") == "merged", merge)
    check("保存了三个签号",
          merge["registered"]["a"]["label_no"] == lab_a
          and merge["registered"]["b"]["label_no"] == lab_b
          and merge["registered"]["c"]["label_no"] == lab_c_no, merge["registered"])
    check("净重差 0g 在允差 ±5g 内",
          merge["current_check"]["difference_grams"] == 0
          and merge["current_check"]["ok"] is True, merge["current_check"])
    print(f"  并箱单 {merge['merge_no']}：签 {lab_a} + {lab_b} -> {lab_c_no}")

    status, state_a = call("GET", "/api/boxes/BX-1001/label")
    status_b, state_b = call("GET", "/api/boxes/BX-1003/label")
    check("BX-1001 已退出且旧签留档",
          state_a.get("status") == "exited"
          and state_a["archived_label"]["label_no"] == lab_a, state_a)
    check("BX-1003 已退出且旧签留档",
          state_b.get("status") == "exited"
          and state_b["archived_label"]["label_no"] == lab_b, state_b)
    _, archived = call("GET", f"/api/labels/{cur1001['label']['id']}")
    check("退出原箱的旧签仍可按 ID 追溯且不再是现用签",
          archived.get("is_current") is False, archived)
    check("新箱 BX-3000 仍有效", call("GET", "/api/boxes/BX-3000/label")[1]
          .get("status") == "valid", "")
    status, err = call("POST", "/api/labels", {
        "box_no": "BX-1003", "items": ["K-A3"], "gross_grams": 9000})
    check("已退出的原箱号再出签被拒（409 box_exited）",
          status == 409 and err.get("code") == "box_exited", (status, err))

    # 13. 每个箱号只参与一次并箱
    step("用已参与并箱的 BX-3000 再并一次（应拒绝）")
    status, lab_d = call("POST", "/api/labels", {
        "box_no": "BX-4000", "items": ["K-A2", "T-B1"], "gross_grams": 13000})
    check("准备另一新箱 BX-4000", status == 201, (status, lab_d))
    status, err = call("POST", "/api/merges", {
        "source_box_nos": ["BX-1002", "BX-3000"],
        "new_box_no": "BX-4000", "net_tolerance_grams": 5000})
    check("重复参与并箱返回 409 box_already_merged",
          status == 409 and err.get("code") == "box_already_merged", (status, err))
    check("冲突箱号指向 BX-3000", err.get("box_no") == "BX-3000", err)

    # 14. 不符合并箱条件 -> 整单退回
    step("三个箱净重差 8200g 远超允差，并箱应整单退回")
    for box, items, gross in [
        ("F-1", ["K-A1", "T-B1"], 12500),
        ("F-2", ["K-A2", "T-B1"], 12000),
        ("F-3", ["K-A3"], 9000),
    ]:
        status, _lab = call("POST", "/api/labels", {
            "box_no": box, "items": items, "gross_grams": gross})
        check(f"准备箱 {box} 出签", status == 201, (status, _lab))
    before_merges = call("GET", "/api/merges")[1]["total"]
    status, err = call("POST", "/api/merges", {
        "source_box_nos": ["F-1", "F-2"],
        "new_box_no": "F-3", "net_tolerance_grams": 10})
    check("超差并箱返回 422 merge_net_mismatch",
          status == 422 and err.get("code") == "merge_net_mismatch", (status, err))
    check("报告差值为 8200-22000=-13800g",
          err.get("difference_grams") == -13800, err)
    after_merges = call("GET", "/api/merges")[1]["total"]
    check("并箱单数量不变（整单未落库）", after_merges == before_merges, after_merges)
    for box in ["F-1", "F-2", "F-3"]:
        _, st = call("GET", f"/api/boxes/{box}/label")
        check(f"{box} 现用签照旧（并箱退回不影响签）",
              st.get("status") == "valid", st)

    # 15. 无现用签同样整单退回
    step("把无现用签的箱号作为原箱（应整单退回）")
    status, err = call("POST", "/api/merges", {
        "source_box_nos": ["F-1", "NO-SUCH-BOX"],
        "new_box_no": "F-3", "net_tolerance_grams": 5000})
    check("无现用签返回 422 merge_label_missing",
          status == 422 and err.get("code") == "merge_label_missing", (status, err))
    check("并箱单数量仍不变", call("GET", "/api/merges")[1]["total"] == after_merges, "")

    # 16. 更正空称后查单复核：超差 -> 待复核，恢复 -> 通过
    step("更正 TC-B3 300 -> 200，查并箱单应标待复核（超差）")
    _, records = call("GET", "/api/tare-records")
    tc_b3 = next(r for r in records if r["ref"] == "TC-B3")
    status, _upd = call("PATCH", f"/api/tare-records/{tc_b3['id']}", {"total_grams": 200})
    check("空称更正 200", status == 200, (status, _upd))
    status, merge2 = call("GET", f"/api/merges/{merge['id']}")
    check("查单 200 且状态 pending_review",
          status == 200 and merge2.get("status") == "pending_review", merge2)
    check("复核原因 net_mismatch（超差）",
          merge2.get("review_reason") == "net_mismatch", merge2.get("review_reason"))
    check("当前三箱净重复核：原箱合计 19400，差 100g",
          merge2["current_check"]["source_sum_grams"] == 19400
          and merge2["current_check"]["difference_grams"] == 100, merge2["current_check"])
    check("BX-1003 复核净重 8100g（筐 K-A3 = 900g）",
          merge2["current_check"]["boxes"]["b"]["current_net_grams"] == 8100,
          merge2["current_check"]["boxes"]["b"])
    check("待复核仍可回查原单三签号",
          merge2["registered"]["a"]["label_no"] == lab_a
          and merge2["registered"]["b"]["label_no"] == lab_b
          and merge2["registered"]["c"]["label_no"] == lab_c_no, merge2["registered"])
    _, st_a = call("GET", "/api/boxes/BX-1001/label")
    check("待复核期间两原箱保持退出", st_a.get("status") == "exited", st_a)

    # 17. 算不出有效净重 -> 待复核（not_unique）
    step("删除 TC-B3，使 BX-1003 的 K-A3 无法唯一算出 -> 待复核")
    status, _del = call("DELETE", f"/api/tare-records/{tc_b3['id']}")
    check("删除空称 200", status == 200, (status, _del))
    status, merge3 = call("GET", f"/api/merges/{merge['id']}")
    check("状态 pending_review / 原因 not_unique",
          merge3.get("status") == "pending_review"
          and merge3.get("review_reason") == "not_unique", merge3)
    check("该箱算不出有效净重（computed=false）",
          merge3["current_check"]["boxes"]["b"]["computed"] is False, merge3["current_check"])

    # 18. 更正空称后恢复复核
    step("补回 T-B3=300 的空称，查单应恢复 merged")
    status, _rec = call("POST", "/api/tare-records", {
        "ref": "TC-B3", "items": ["T-B3"], "total_grams": 300})
    check("补回空称 201", status == 201, (status, _rec))
    status, merge4 = call("GET", f"/api/merges/{merge['id']}")
    check("复核恢复 merged", status == 200 and merge4.get("status") == "merged", merge4)
    check("复核差异回到 0g", merge4["current_check"]["difference_grams"] == 0,
          merge4["current_check"])
    _, st_a = call("GET", "/api/boxes/BX-1001/label")
    _, st_b = call("GET", "/api/boxes/BX-1003/label")
    check("恢复后两原箱仍保持退出",
          st_a.get("status") == "exited" and st_b.get("status") == "exited", (st_a, st_b))

    # 收尾统计
    status, stats = call("GET", "/api/stats")
    print("\n===== 最终库内统计 =====")
    print(json.dumps(stats, ensure_ascii=False, indent=2))


    print("\n" + "=" * 60)
    if FAILURES:
        print(f"演示完成，但有 {len(FAILURES)} 项断言失败：{FAILURES}")
        print(f"可在 {BASE}/docs 手工复现；完整场景见本脚本。")
        return 1
    print("🎉 全部端到端断言通过：录入/出签规则、矛盾退回、更正传播、")
    print("   换签清单、待复秤、恢复换签、同箱只认新签，以及并箱登记/")
    print("   失败退回/退出留档/一次性参与/更正空称后的复核均符合预期。")
    print(f"现在打开 {BASE}/docs 可在 Swagger UI 中继续交互演示。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
