"""saltbrine-15（编号 saltbrine-15）测试侧共用构造与断言辅助。

本模块只服务于三个 sb_f15_* 测试文件，不参与业务运行。
口径选择：**甲写法** —— 封存撤回与发运占用同事务联锁，
半撤未清发运 / 铜牌无落款或缺工号 / 复位未抄录 / 红章校验失败
一律失败，且封存正式态零改。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
APP_JS = FRONTEND / "assets" / "app.js"
SHIP_HTML = FRONTEND / "ship.html"
SEAL_HTML = FRONTEND / "seal.html"
INDEX_HTML = FRONTEND / "index.html"
MOUNDS_HTML = FRONTEND / "mounds.html"
CRYSTAL_HTML = FRONTEND / "crystal.html"
NODE_HARNESS = Path(__file__).resolve().parent / "f15_gate_harness.js"

# 演练用固定时刻（2026-12-05 检修班交接）
RESET_AT = "2026-12-05T01:30:00Z"
SIGN_NAME = "铜牌落款·沈砚"
SIGN_EMP_NO = "EMP-F15-07"
STAMP_NO = "HZ-RED-F15-0001"


def create_scenario(c, **overrides: Any) -> Dict[str, Any]:
    """通过 /api/f15/scenario 构造一条 f15 专链（默认 incident 态）。"""
    body: Dict[str, Any] = {
        "pool_code": "ZF-F15-01",
        "stacked_ton": 10.0,
        "seed_ship_ton": 2.0,
        "incident": True,
    }
    body.update(overrides)
    r = c.post("/api/f15/scenario", json=body)
    assert r.status_code == 200, f"scenario 构造失败: {r.status_code} {r.text}"
    return r.json()["item"]


def get_gate(c, seal_id: int) -> Dict[str, Any]:
    r = c.get(f"/api/f15/interlock/{seal_id}")
    assert r.status_code == 200, f"联锁状态查询失败: {r.status_code} {r.text}"
    return r.json()["item"]


def remediate(c, scen: Dict[str, Any], *, stamp_no: str = STAMP_NO,
              sign_name: str = SIGN_NAME, emp_no: str = SIGN_EMP_NO,
              reset_at: str = RESET_AT) -> None:
    """按合规顺序补齐：检修交接抄复位时刻 → 铜牌双要素落款 → 红章配对发运单。"""
    r = c.post(
        "/api/f15/handover",
        json={"seal_id": scen["seal_id"], "shift": "联锁检修甲班",
              "reset_at": reset_at, "recorder_name": "检修班·雷砧"},
    )
    assert r.status_code == 200, f"交接失败: {r.status_code} {r.text}"
    r = c.post(
        "/api/f15/plaque/sign",
        json={"seal_id": scen["seal_id"], "sign_name": sign_name, "sign_emp_no": emp_no},
    )
    assert r.status_code == 200, f"落款失败: {r.status_code} {r.text}"
    r = c.post(
        "/api/f15/clearance/stamp",
        json={"stamp_no": stamp_no, "ship_code": scen["ship_code"],
              "seal_id": scen["seal_id"]},
    )
    assert r.status_code == 200, f"红章失败: {r.status_code} {r.text}"


def seal_row(store, seal_id: int) -> Optional[Dict[str, Any]]:
    row = store.fetch_one("SELECT * FROM sb_brine_seal WHERE id=?", (seal_id,))
    return dict(row) if row else None


def mound_row(store, mound_id: int) -> Optional[Dict[str, Any]]:
    row = store.fetch_one("SELECT * FROM sb_salt_mound WHERE id=?", (mound_id,))
    return dict(row) if row else None


def shipment_count(store, mound_id: int) -> int:
    return store.fetch_one(
        "SELECT COUNT(*) AS c FROM sb_shipment WHERE mound_id=?", (mound_id,)
    )["c"]


def f15_audits(store, seal_id: Optional[int] = None) -> List[Dict[str, Any]]:
    rows = store.fetch_all(
        "SELECT id, action, entity, entity_id, actor, detail_json, logged_at "
        "FROM sb_audit_trail WHERE action LIKE 'f15_%' ORDER BY id"
    )
    out: List[Dict[str, Any]] = []
    for row in rows:
        try:
            detail = json.loads(row.pop("detail_json") or "{}")
        except json.JSONDecodeError:
            detail = {}
        if seal_id is None or detail.get("seal_id") == seal_id:
            out.append({**row, "detail": detail})
    return out


def audit_actions(store) -> List[Dict[str, Any]]:
    return store.fetch_all(
        "SELECT action, actor, detail_json, logged_at FROM sb_audit_trail ORDER BY id"
    )


def traces(store, seal_id: int) -> List[Dict[str, Any]]:
    return store.fetch_all(
        "SELECT * FROM sb_f15_card_trace WHERE seal_id=? ORDER BY id", (seal_id,)
    )


def rejection_slips(c, seal_id: int) -> List[Dict[str, Any]]:
    r = c.get(f"/api/f15/rejections?seal_id={seal_id}")
    assert r.status_code == 200, r.text
    return r.json()["items"]


def sign_slip(c, slip_id: int, desk: str, signer: str) -> Dict[str, Any]:
    r = c.post(
        f"/api/f15/rejections/{slip_id}/sign",
        json={"desk": desk, "signer_name": signer},
    )
    assert r.status_code == 200, f"拒条签收失败: {r.status_code} {r.text}"
    return r.json()["item"]
