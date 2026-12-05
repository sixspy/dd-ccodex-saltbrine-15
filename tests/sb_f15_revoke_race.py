"""saltbrine-15 · 争用失败测：撤运联锁卡位上半撤方与半扣方不得“皆过”。

红阶段本文件针对的缺陷：并发双请求下，封存撤回（半撤）与发运扣余（半扣）
各自成功、联锁卡位形同虚设，且争用痕无法区分双方。

修复口径（甲）：撤运与扣余解析到同一张卡位
  f15-card:seal:{seal_id}（sb_resource_lock），
卡位持有者使用带 side 前缀的一次性 holder，每次争用落 sb_f15_card_trace，
trace.side ∈ {'revoke','ship'} 可区分半撤方与半扣方；
卡位内再做同源门禁与事务内复核，保证任意一轮至多一方提交。

另有仓库根目录并发脚本 race_sb_f15_revoke_ship.py 做真实 HTTP 双请求复现。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

import app as app_module
from conftest import login_writer
from f15_support import RESET_AT, SIGN_EMP_NO, SIGN_NAME, STAMP_NO, create_scenario, traces

RACE_SCRIPT = Path(__file__).resolve().parent.parent / "race_sb_f15_revoke_ship.py"


def _async_client(token: str) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app_module.app)
    return httpx.AsyncClient(
        transport=transport,
        base_url="http://saltbrine-race",
        headers={"X-Saltbrine-Token": token},
        timeout=30.0,
    )


# 任一侧在卡位/门禁/既有不变量处被挡下的合法代码（并发调度下可能先撞卡位忙，
# 或在卡位内复核时撞上对方已提交的正式态）。
BLOCK_CODES = {
    "PLAQUE_UNSIGNED", "PLAQUE_EMP_NO_MISSING", "PLAQUE_SIGN_INCOMPLETE",
    "LATCH_RESET_MISSING", "CLEARANCE_PENDING",
    "INTERLOCK_OPEN_PLAQUE", "INTERLOCK_OPEN_EMP_NO", "INTERLOCK_OPEN_RESET",
    "SHIP_WRITE_GRAY", "F15_CARD_BUSY", "F15_SEAL_REVOKED", "F15_ALREADY_REVOKED",
    "SEAL_BROKEN", "SEAL_NOT_SEALED", "CERT_NOT_QUALIFIED", "SHIP_RACE",
    "MOUND_LOCKED",
}


async def _dual_revoke_ship(client: httpx.AsyncClient, scen: dict, ship_ton: float = 1.0):
    """齐发双请求：撤运方 vs 扣余方。"""
    revoke_task = client.post("/api/f15/revoke", json={"seal_id": scen["seal_id"]})
    ship_task = client.post(
        "/api/ship/dispatch",
        json={"mound_id": scen["mound_id"], "ship_ton": ship_ton,
              "consignee": "争用双席"},
    )
    revoke_resp, ship_resp = await asyncio.gather(revoke_task, ship_task)
    return revoke_resp, ship_resp


def test_race_01_incident_state_both_sides_blocked_and_traces_distinguished(client):
    """事发态（未落款+未清账）并发：半撤与半扣都必须被卡位/门禁拦下。"""
    c, store = client
    token = login_writer(c)
    scen = create_scenario(c)

    async def run():
        async with _async_client(token) as ac:
            return await _dual_revoke_ship(ac, scen)

    revoke_resp, ship_resp = asyncio.run(run())

    assert revoke_resp.status_code == 409, revoke_resp.text
    assert ship_resp.status_code == 409, ship_resp.text
    rj = revoke_resp.json().get("detail", {})
    sj = ship_resp.json().get("detail", {})
    assert isinstance(rj, dict) and rj.get("code") in BLOCK_CODES, rj
    assert isinstance(sj, dict) and sj.get("code") in BLOCK_CODES, sj

    # 落库边界：双方都没有产生正式提交
    assert store.fetch_one(
        "SELECT status FROM sb_brine_seal WHERE id=?", (scen["seal_id"],)
    )["status"] == "sealed"
    assert store.fetch_one(
        "SELECT COUNT(*) AS c FROM sb_shipment WHERE mound_id=?", (scen["mound_id"],)
    )["c"] == 1
    assert store.fetch_one(
        "SELECT remain_ton FROM sb_salt_mound WHERE id=?", (scen["mound_id"],)
    )["remain_ton"] == pytest.approx(8.0, abs=1e-6)
    assert store.fetch_one(
        "SELECT COUNT(*) AS c FROM sb_f15_seal_revoke WHERE seal_id=?",
        (scen["seal_id"],),
    )["c"] == 0

    # 争用痕：同一卡位上必须能区分半撤方与半扣方
    rows = traces(store, scen["seal_id"])
    sides = {r["side"] for r in rows}
    assert {"revoke", "ship"} <= sides, rows
    card_keys = {r["card_key"] for r in rows}
    assert card_keys == {f"f15-card:seal:{scen['seal_id']}"}
    revoke_traces = [r for r in rows if r["side"] == "revoke"]
    ship_traces = [r for r in rows if r["side"] == "ship"]
    assert any(r["outcome"] in ("blocked", "rejected") for r in revoke_traces)
    assert any(r["outcome"] in ("blocked", "rejected") for r in ship_traces)
    # holder 痕也带 side 前缀，便于审计区分
    holder_details = " ".join(
        r["detail_json"] for r in rows
    )
    assert "revoke:" in holder_details or any(
        r["side"] == "revoke" and r["actor"] for r in revoke_traces
    )


def test_race_02_green_window_never_both_commit_over_three_rounds(client):
    """合规窗口并发争用：每轮至多一方提交（半撤半扣皆过即红）。"""
    c, store = client
    token = login_writer(c)

    for round_idx in range(3):
        scen = create_scenario(c, pool_code=f"ZF-RACE-{round_idx:02d}")
        # 合规前置：交接复位 + 双要素落款 + 首发发运单盖红章
        assert c.post(
            "/api/f15/handover",
            json={"seal_id": scen["seal_id"], "shift": "争用检修班", "reset_at": RESET_AT},
        ).status_code == 200
        assert c.post(
            "/api/f15/plaque/sign",
            json={"seal_id": scen["seal_id"], "sign_name": SIGN_NAME,
                  "sign_emp_no": f"{SIGN_EMP_NO}-R{round_idx}"},
        ).status_code == 200
        assert c.post(
            "/api/f15/clearance/stamp",
            json={"stamp_no": f"{STAMP_NO}-R{round_idx}",
                  "ship_code": scen["ship_code"], "seal_id": scen["seal_id"]},
        ).status_code == 200

        async def run(scen=scen):
            async with _async_client(token) as ac:
                return await _dual_revoke_ship(ac, scen, ship_ton=1.0)

        revoke_resp, ship_resp = asyncio.run(run())
        revoke_ok = revoke_resp.status_code == 200
        ship_ok = ship_resp.status_code == 200
        rj = revoke_resp.json().get("detail", {})
        sj = ship_resp.json().get("detail", {})
        revoke_code = rj.get("code") if isinstance(rj, dict) else None
        ship_code = sj.get("code") if isinstance(sj, dict) else None

        # 核心断言：半撤与半扣不得皆过
        assert not (revoke_ok and ship_ok), (
            f"第{round_idx + 1}轮半撤半扣皆过: "
            f"revoke={revoke_resp.status_code} {revoke_resp.text[:200]} | "
            f"ship={ship_resp.status_code} {ship_resp.text[:200]}"
        )
        # 卡位串行后必有且仅有一方成功
        assert revoke_ok or ship_ok, (
            f"第{round_idx + 1}轮双方皆败: revoke={revoke_code}/"
            f"{ship_code} {revoke_resp.text} {ship_resp.text}"
        )

        seal_status = store.fetch_one(
            "SELECT status FROM sb_brine_seal WHERE id=?", (scen["seal_id"],)
        )["status"]
        ship_count = store.fetch_one(
            "SELECT COUNT(*) AS c FROM sb_shipment WHERE mound_id=?", (scen["mound_id"],)
        )["c"]
        remain = store.fetch_one(
            "SELECT remain_ton FROM sb_salt_mound WHERE id=?", (scen["mound_id"],)
        )["remain_ton"]
        revoke_count = store.fetch_one(
            "SELECT COUNT(*) AS c FROM sb_f15_seal_revoke WHERE seal_id=?",
            (scen["seal_id"],),
        )["c"]

        if revoke_ok:
            # 撤方赢：封存正式态原子改口；扣方被卡位/门禁挡下，无新增发运
            assert seal_status == "revoked"
            assert revoke_count == 1
            assert ship_count == 1
            assert remain == pytest.approx(8.0, abs=1e-6)
            assert ship_resp.status_code == 409
            # 扣方输法二选一：门禁拒绝（rejected 痕）或卡位忙（blocked 痕）
            assert ship_code in BLOCK_CODES, ship_code
        else:
            # 扣方赢：新增一笔正式发运（未及清账）；撤方被挡，封存正式态零改
            assert seal_status == "sealed"
            assert revoke_count == 0
            assert ship_count == 2
            assert remain == pytest.approx(7.0, abs=1e-6)  # 8 - 1
            assert revoke_resp.status_code == 409
            if revoke_code == "F15_CARD_BUSY":
                # 撤方在卡位获取阶段即被扣方持卡位挡下：只落 blocked 争用痕，无拒条
                pass
            else:
                # 撤方进入卡位后被清账门禁驳回：必须落双席拒条
                assert revoke_code in {"CLEARANCE_PENDING", "F15_SEAL_NOT_SEALED"}, revoke_code
                slips = c.get(
                    f"/api/f15/rejections?seal_id={scen['seal_id']}"
                ).json()["items"]
                assert slips, f"撤方门禁驳回但未生成拒条: {revoke_code}"

        # 卡位最终必须释放（无残留锁）
        lock = store.fetch_one(
            "SELECT holder FROM sb_resource_lock WHERE resource_key=?",
            (f"f15-card:seal:{scen['seal_id']}",),
        )
        assert lock is None, lock
        # 争用痕：直查落库边界 + API 交叉，双方都必须有可辨终态
        rows = traces(store, scen["seal_id"])
        api_traces = c.get(
            f"/api/f15/card-traces?seal_id={scen['seal_id']}"
        ).json()["items"]
        dump = [(r["side"], r["outcome"]) for r in rows]
        api_dump = [(r["side"], r["outcome"]) for r in api_traces]
        outcomes_revoke = {r["outcome"] for r in rows if r["side"] == "revoke"}
        outcomes_ship = {r["outcome"] for r in rows if r["side"] == "ship"}
        assert outcomes_revoke & {"committed", "rejected", "blocked"}, (
            f"第{round_idx + 1}轮撤方痕缺失: db={dump} api={api_dump} "
            f"codes=({revoke_code},{ship_code})"
        )
        assert outcomes_ship & {"committed", "rejected", "blocked"}, (
            f"第{round_idx + 1}轮扣方痕缺失: db={dump} api={api_dump} "
            f"codes=({revoke_code},{ship_code})"
        )

    # 上面用 asyncio.run 反复起停事件循环；保险起见验证脚本文件本身存在且含双请求契约
    assert RACE_SCRIPT.is_file()
    script_src = RACE_SCRIPT.read_text(encoding="utf-8")
    assert "Barrier" in script_src or "barrier" in script_src
    assert "/api/f15/revoke" in script_src
    assert "/api/ship/dispatch" in script_src
    assert "card-traces" in script_src


def test_race_03_standalone_script_contract_and_exit_verdict():
    """并发脚本须可独立运行（纯标准库），并输出可区分双方的裁决。"""
    assert RACE_SCRIPT.is_file()
    src = RACE_SCRIPT.read_text(encoding="utf-8")
    assert src.startswith("#!")
    # 双请求线程 + 双方侧别标签 + 安全裁决退出码
    assert "threading.Thread" in src
    assert '"revoke"' in src or "'revoke'" in src
    assert '"ship"' in src or "'ship'" in src
    assert "sys.exit" in src
    # 不依赖第三方库即可发起 HTTP
    assert "urllib.request" in src


def test_race_04_card_trace_table_records_side_actor_and_outcome(client):
    """争用痕表结构可断言：side/actor/outcome/card_key/detail 齐备。"""
    c, store = client
    login_writer(c)
    scen = create_scenario(c)
    c.post("/api/f15/revoke", json={"seal_id": scen["seal_id"]})
    rows = traces(store, scen["seal_id"])
    assert rows, "至少应有一条撤方卡位痕"
    row = rows[0]
    for col in ("card_key", "side", "actor", "outcome", "event_at", "detail_json"):
        assert col in row
    assert row["side"] == "revoke"
    assert row["actor"] == "salter"
    detail = json.loads(row["detail_json"])
    assert isinstance(detail, dict)
    # API 同样暴露争用痕
    api_rows = c.get(
        f"/api/f15/card-traces?seal_id={scen['seal_id']}"
    ).json()["items"]
    assert any(r["side"] == "revoke" for r in api_rows)
