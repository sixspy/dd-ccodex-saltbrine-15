"""saltbrine-15 · 甲写法主链路红测：封存撤回与发运占用同事务联锁。

口径（择一，不与乙混用）：
  封存撤回与发运占用须在同一联锁卡位/同一事务边界内裁决；
  半撤未清发运、铜牌未重新落款（姓名+工号）、复位时刻未抄录、
  清账红章与发运单号校验失败 → 撤回失败，且封存正式态零改。

本文件盯的红症：**半撤之后发运正式行仍被扣除**。
所有断言同时落到 SQLite 落库边界（不只是 HTTP 状态码）。
"""
from __future__ import annotations

import copy

import pytest

from conftest import login_writer
from f15_support import (
    APP_JS,
    MOUNDS_HTML,
    SIGN_EMP_NO,
    SIGN_NAME,
    STAMP_NO,
    create_scenario,
    f15_audits,
    get_gate,
    mound_row,
    remediate,
    rejection_slips,
    seal_row,
    shipment_count,
    sign_slip,
)


def _detail(resp) -> dict:
    detail = resp.json().get("detail")
    return detail if isinstance(detail, dict) else {"raw": detail}


def test_jia_01_incident_revoke_without_plaque_sign_is_rejected_and_seal_unchanged(client):
    """复现 saltbrine-15 事发态：铜牌未落款的半撤请求必须失败，封存正式态零改。"""
    c, store = client
    login_writer(c)
    scen = create_scenario(c)  # incident=True：未落款铜牌 + 影子撤运匣 + 一笔正式发运

    before = seal_row(store, scen["seal_id"])
    assert before["status"] == "sealed"
    before_snapshot = copy.deepcopy(before)

    resp = c.post("/api/f15/revoke", json={"seal_id": scen["seal_id"]})
    assert resp.status_code == 409, resp.text
    detail = _detail(resp)
    assert detail["code"] == "PLAQUE_UNSIGNED", detail
    # 落库边界：封存行所有列与请求前完全一致（零改）
    after = seal_row(store, scen["seal_id"])
    assert after == before_snapshot, (before_snapshot, after)
    assert after["status"] == "sealed"
    # 甲口径不存在“半撤正式态”：不得产生正式撤回记录
    revoke_rows = store.fetch_all(
        "SELECT * FROM sb_f15_seal_revoke WHERE seal_id=?", (scen["seal_id"],)
    )
    assert revoke_rows == []
    # 半撤拒条：生成且双席各一份
    slips = rejection_slips(c, scen["seal_id"])
    assert len(slips) == 1
    slip = slips[0]
    assert slip["reason_code"] == "PLAQUE_UNSIGNED"
    desks = {copy_["desk"]: copy_ for copy_ in slip["copies"]}
    assert set(desks) == {"ship", "seal"}
    assert desks["ship"]["desk_label"] == "发运席联"
    assert desks["seal"]["desk_label"] == "封存席联"
    # 拒条打印页必须含两份联
    printed = c.get(f"/api/f15/rejections/{slip['id']}/print")
    assert printed.status_code == 200
    assert "发运席" in printed.text and "封存席" in printed.text
    assert slip["slip_code"] in printed.text


def test_jia_02_rejection_slip_requires_dual_desk_signoff(client):
    """半撤拒条双席签收缺一不算完成。"""
    c, store = client
    login_writer(c)
    scen = create_scenario(c)
    c.post("/api/f15/revoke", json={"seal_id": scen["seal_id"]})
    slip = rejection_slips(c, scen["seal_id"])[0]

    only_ship = sign_slip(c, slip["id"], "ship", "发运席·阿海")
    assert only_ship["status"] == "ship_signed"
    assert only_ship["closed"] is False
    assert only_ship["ship_desk_signer"] == "发运席·阿海"
    assert not only_ship["seal_desk_signer"]

    # 同席重复签收他人姓名必须被拒
    dup = c.post(
        f"/api/f15/rejections/{slip['id']}/sign",
        json={"desk": "ship", "signer_name": "冒签者"},
    )
    assert dup.status_code == 409

    both = sign_slip(c, slip["id"], "seal", "封存席·阿栓")
    assert both["status"] == "closed"
    assert both["ship_desk_signer"] and both["seal_desk_signer"]
    audits = f15_audits(store, scen["seal_id"])
    actions = [a["action"] for a in audits]
    assert "f15_rejection_sign" in actions
    assert "f15_rejection_closed" in actions


def test_jia_03_half_revoke_must_not_still_deduct_formal_ship_rows(client):
    """失败测甲核心盯防：半撤（未落款）后发运正式行不得继续被扣。"""
    c, store = client
    login_writer(c)
    scen = create_scenario(c)

    mound_before = mound_row(store, scen["mound_id"])
    count_before = shipment_count(store, scen["mound_id"])
    formal_codes_before = {
        r["ship_code"]
        for r in store.fetch_all(
            "SELECT ship_code FROM sb_shipment WHERE mound_id=?", (scen["mound_id"],)
        )
    }
    assert scen["ship_code"] in formal_codes_before
    assert abs(mound_before["remain_ton"] - 8.0) < 1e-6  # 10 - 2 演练首发

    # 事发态下的新扣余请求必须被联锁挡下
    resp = c.post(
        "/api/ship/dispatch",
        json={"mound_id": scen["mound_id"], "ship_ton": 1.5, "consignee": "半撤盯防席"},
    )
    assert resp.status_code == 409, resp.text
    code = _detail(resp)["code"]
    assert code.startswith("INTERLOCK_OPEN") or code in ("PLAQUE_UNSIGNED",), code

    # 落库边界：正式发运行零新增、坨余盐零变化
    assert shipment_count(store, scen["mound_id"]) == count_before
    mound_after = mound_row(store, scen["mound_id"])
    assert mound_after["remain_ton"] == mound_before["remain_ton"]
    assert mound_after["stacked_ton"] == mound_before["stacked_ton"]
    assert mound_after["yard_slot"] == mound_before["yard_slot"]
    leaked = store.fetch_one(
        "SELECT id FROM sb_shipment WHERE consignee=?", ("半撤盯防席",)
    )
    assert leaked is None

    # 发运正式列表不得抬入影子撤运匣编号
    ships = c.get("/api/ship/list").json()["items"]
    formal_codes_after = {s["ship_code"] for s in ships}
    assert scen["ship_code"] in formal_codes_after
    assert scen["shadow_box"]["box_code"] not in formal_codes_after
    boxes = c.get(f"/api/f15/boxes?seal_id={scen['seal_id']}").json()["items"]
    assert len(boxes) == 1
    assert boxes[0]["box_code"] == scen["shadow_box"]["box_code"]
    assert boxes[0]["formal_deduction"] is False
    box_row = store.fetch_one(
        "SELECT status, promoted FROM sb_f15_revoke_box WHERE id=?",
        (scen["shadow_box"]["box_id"],),
    )
    assert box_row["status"] == "shadow"
    assert box_row["promoted"] == 0


def test_jia_04_plaque_missing_emp_no_keeps_interlock_open(client):
    """铜牌落款缺工号 → 联锁保持断开（灯红），撤回仍失败。"""
    c, store = client
    login_writer(c)
    scen = create_scenario(c)  # incident 态：未落款铜牌 + 影子匣

    # 只落款姓名、不给工号
    resp = c.post(
        "/api/f15/plaque/sign",
        json={"seal_id": scen["seal_id"], "sign_name": SIGN_NAME, "sign_emp_no": "  "},
    )
    assert resp.status_code == 409
    assert _detail(resp)["code"] == "PLAQUE_SIGN_INCOMPLETE"

    gate = get_gate(c, scen["seal_id"])
    assert gate["light"] == "red"
    assert gate["closed"] is False
    assert gate["plaque_complete"] is False
    assert "EMP_NO" in " ".join(gate["reasons"]) or any(
        "EMP_NO" in r for r in gate["reasons"]
    )

    revoke = c.post("/api/f15/revoke", json={"seal_id": scen["seal_id"]})
    assert revoke.status_code == 409
    assert _detail(revoke)["code"] in ("PLAQUE_UNSIGNED", "PLAQUE_EMP_NO_MISSING")
    assert seal_row(store, scen["seal_id"])["status"] == "sealed"


@pytest.mark.parametrize("missing_field,payload", [
    ("sign_name", {"sign_name": "", "sign_emp_no": SIGN_EMP_NO}),
    ("sign_emp_no", {"sign_name": SIGN_NAME, "sign_emp_no": ""}),
])
def test_jia_05_plaque_sign_requires_name_and_emp_no(client, missing_field, payload):
    """姓名与工号双要素缺一不可；编年必须留有落款时刻。"""
    c, _store = client
    login_writer(c)
    scen = create_scenario(c)
    body = {"seal_id": scen["seal_id"], **payload}
    resp = c.post("/api/f15/plaque/sign", json=body)
    assert resp.status_code == 409
    assert _detail(resp)["code"] == "PLAQUE_SIGN_INCOMPLETE"
    gate = get_gate(c, scen["seal_id"])
    assert gate["plaque_complete"] is False
    assert gate["light"] == "red"
    # 补齐双要素后立即转绿（复位时刻由 incident 场景缺失，故还需交接）
    ok = c.post(
        "/api/f15/plaque/sign",
        json={"seal_id": scen["seal_id"], "sign_name": SIGN_NAME, "sign_emp_no": SIGN_EMP_NO},
    )
    assert ok.status_code == 200, ok.text
    plaque = ok.json()["item"]
    assert plaque["sign_name"] == SIGN_NAME
    assert plaque["sign_emp_no"] == SIGN_EMP_NO
    assert plaque["signed_at"]  # 落款时刻落库


def test_jia_06_handover_must_copy_latch_reset_time_into_chronicle(client):
    """检修班交接须抄录联锁复位时刻并入编年；缺时刻则闩视为未真复位。"""
    c, store = client
    login_writer(c)
    scen = create_scenario(c)
    gate0 = get_gate(c, scen["seal_id"])
    assert gate0["reset_confirmed"] is False

    bad = c.post(
        "/api/f15/handover",
        json={"seal_id": scen["seal_id"], "shift": "检修甲班", "reset_at": ""},
    )
    assert bad.status_code == 409
    assert _detail(bad)["code"] == "F15_RESET_TIME_REQUIRED"

    ok = c.post(
        "/api/f15/handover",
        json={"seal_id": scen["seal_id"], "shift": "检修甲班",
              "reset_at": "2026-12-05T01:30:00Z", "recorder_name": "检修班·雷砧"},
    )
    assert ok.status_code == 200, ok.text
    gate = get_gate(c, scen["seal_id"])
    assert gate["reset_confirmed"] is True
    audits = f15_audits(store, scen["seal_id"])
    handover = [a for a in audits if a["action"] == "f15_handover_reset"]
    assert len(handover) == 1
    assert handover[0]["detail"]["reset_at"] == "2026-12-05T01:30:00Z"
    assert handover[0]["detail"]["shift"] == "检修甲班"


def test_jia_07_red_stamp_and_ship_no_pair_validation_failure_blocks_revoke(client):
    """清账红章号与发运单号同窗；校验失败禁撤，写口保持灰态。"""
    c, store = client
    login_writer(c)
    scen = create_scenario(c)
    # 先把铜牌与复位补齐，只剩清账
    c.post(
        "/api/f15/handover",
        json={"seal_id": scen["seal_id"], "reset_at": "2026-12-05T01:30:00Z"},
    )
    c.post(
        "/api/f15/plaque/sign",
        json={"seal_id": scen["seal_id"], "sign_name": SIGN_NAME, "sign_emp_no": SIGN_EMP_NO},
    )

    # 缺红章号
    r1 = c.post("/api/f15/clearance/stamp",
                json={"stamp_no": "  ", "ship_code": scen["ship_code"]})
    assert r1.status_code == 409
    assert _detail(r1)["code"] == "CLEARANCE_STAMP_NO_MISSING"
    # 缺发运单号
    r2 = c.post("/api/f15/clearance/stamp",
                json={"stamp_no": STAMP_NO, "ship_code": ""})
    assert r2.status_code == 409
    assert _detail(r2)["code"] == "CLEARANCE_SHIP_NO_MISSING"
    # 发运单号不存在
    r3 = c.post("/api/f15/clearance/stamp",
                json={"stamp_no": STAMP_NO, "ship_code": "SHIP-NO-SUCH-ORDER"})
    assert r3.status_code == 409
    assert _detail(r3)["code"] == "CLEARANCE_SHIP_NOT_FOUND"

    gate = get_gate(c, scen["seal_id"])
    assert gate["clearance_complete"] is False
    assert gate["ship_write_writable"] is False  # 写口灰态
    revoke = c.post("/api/f15/revoke", json={"seal_id": scen["seal_id"]})
    assert revoke.status_code == 409
    assert _detail(revoke)["code"] == "CLEARANCE_PENDING"
    assert seal_row(store, scen["seal_id"])["status"] == "sealed"

    # 合法同窗配对后清账完成，编年同时留下红章号与发运单号
    ok = c.post(
        "/api/f15/clearance/stamp",
        json={"stamp_no": STAMP_NO, "ship_code": scen["ship_code"],
              "seal_id": scen["seal_id"]},
    )
    assert ok.status_code == 200, ok.text
    stamp = ok.json()["item"]
    assert stamp["stamp_no"] == STAMP_NO
    assert stamp["ship_code"] == scen["ship_code"]
    audits = f15_audits(store, scen["seal_id"])
    stamp_audit = [a for a in audits if a["action"] == "f15_clearance_stamp"][0]
    assert stamp_audit["detail"]["stamp_no"] == STAMP_NO
    assert stamp_audit["detail"]["ship_code"] == scen["ship_code"]


def test_jia_08_full_compliant_sequence_atomic_revoke_commits_with_chronicle(client):
    """合规全链：交接→落款→红章→同事务原子撤回；编年双要素齐备方可收工。"""
    c, store = client
    login_writer(c)
    scen = create_scenario(c)
    remediate(c, scen)

    gate = get_gate(c, scen["seal_id"])
    assert gate["light"] == "green"
    assert gate["revoke_allowed"] is True
    assert gate["ship_write_writable"] is True

    resp = c.post("/api/f15/revoke", json={"seal_id": scen["seal_id"], "reason": "检修复位后合规撤回"})
    assert resp.status_code == 200, resp.text
    revoke = resp.json()["item"]
    assert revoke["revoke_code"].startswith("RVK-F15-")
    assert revoke["seal_id"] == scen["seal_id"]
    assert revoke["sign_emp_no"] == SIGN_EMP_NO
    assert STAMP_NO in revoke["stamp_nos"]

    # 落库边界：正式封存态原子改口为 revoked，且正式撤回记录唯一
    seal = seal_row(store, scen["seal_id"])
    assert seal["status"] == "revoked"
    revokes = store.fetch_all(
        "SELECT * FROM sb_f15_seal_revoke WHERE seal_id=?", (scen["seal_id"],)
    )
    assert len(revokes) == 1
    # 成功撤回不产生拒条
    assert rejection_slips(c, scen["seal_id"]) == []
    # 编年：落款时刻 + 红章号 + 复位时刻 + 撤回commit 全在
    audits = f15_audits(store, scen["seal_id"])
    actions = {a["action"]: a for a in audits}
    assert "f15_handover_reset" in actions
    sign_audit = actions["f15_plaque_sign"]
    assert sign_audit["detail"]["sign_name"] == SIGN_NAME
    assert sign_audit["detail"]["sign_emp_no"] == SIGN_EMP_NO
    assert sign_audit["detail"]["signed_at"]
    assert "f15_clearance_stamp" in actions
    assert "f15_revoke_committed" in actions

    # 收工校验：缺一不可
    wf = c.get(f"/api/f15/workflow/{scen['seal_id']}").json()["item"]
    assert wf["complete"] is True, wf["checks"]
    assert wf["checks"]["chronicle_sign_time"] is True
    assert wf["checks"]["chronicle_stamp_no"] is True

    # 撤回后发运侧不得再扣（封存正式态已改口）
    ship = c.post(
        "/api/ship/dispatch",
        json={"mound_id": scen["mound_id"], "ship_ton": 0.5, "consignee": "撤回后尝试"},
    )
    assert ship.status_code == 409
    assert shipment_count(store, scen["mound_id"]) == 1
    assert mound_row(store, scen["mound_id"])["remain_ton"] == 8.0


def test_jia_09_mound_occupation_untouched_by_half_revoke_page_survey(client):
    """堆坨台账页本枪不辊压：只核半撤是否误动垛占用（页面与账本双侧）。"""
    c, store = client
    login_writer(c)
    scen = create_scenario(c)
    before = mound_row(store, scen["mound_id"])

    c.post("/api/f15/revoke", json={"seal_id": scen["seal_id"]})  # 被拒
    c.post("/api/ship/dispatch",
           json={"mound_id": scen["mound_id"], "ship_ton": 1.0, "consignee": "垛占用探针"})

    after = mound_row(store, scen["mound_id"])
    for col in ("mound_code", "yard_slot", "grade_cert_id", "stacked_ton", "remain_ton"):
        assert after[col] == before[col], col

    # 堆坨台账页原样可服务，且本枪未给它加 f15 写口控件
    html = MOUNDS_HTML.read_text(encoding="utf-8")
    assert 'data-sb-page="mounds"' in html
    assert "sb-mound-form" in html
    assert "sb-f15" not in html  # 本枪不辊压堆坨台账页

    listing = c.get("/api/mound/list").json()["items"]
    mine = [m for m in listing if m["id"] == scen["mound_id"]]
    assert len(mine) == 1
    assert abs(mine[0]["remain_ton"] - 8.0) < 1e-6


def test_jia_10_crystal_page_is_corroboration_only_not_promoted(client):
    """结晶分级页本枪不升正：撤回不改动分级证，末页仅作联锁旁证核销。"""
    c, store = client
    login_writer(c)
    scen = create_scenario(c)
    remediate(c, scen)
    c.post("/api/f15/revoke", json={"seal_id": scen["seal_id"]})

    cert = store.fetch_one(
        "SELECT qualified, voided FROM sb_crystal_grade WHERE id=?", (scen["cert_id"],)
    )
    assert cert["qualified"] == 1
    assert cert["voided"] == 0
    certs = c.get("/api/crystal/certs").json()["items"]
    assert any(x["id"] == scen["cert_id"] and x["voided"] == 0 for x in certs)
    # 结晶页与前端脚本仍可正常服务（旁证页未被改坏）
    page = c.get("/crystal")
    assert page.status_code == 200 and "结晶出盐分级证" in page.text
    assert APP_JS.read_text(encoding="utf-8").find("pageCrystal") != -1


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
