"""业务时间线与审计只读查询。"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from backend.bindings import StoreBindingMixin
from backend.store import SaltbrineStore


class ChronicleService(StoreBindingMixin):
    def __init__(self, store: Optional[SaltbrineStore] = None) -> None:
        super().__init__(store)

    def recent_audits(self, limit: int = 40) -> List[Dict[str, Any]]:
        rows = self.store.fetch_all(
            """
            SELECT id, action, entity, entity_id, actor, detail_json, logged_at
            FROM sb_audit_trail
            ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        )
        for row in rows:
            try:
                row["detail"] = json.loads(row.pop("detail_json", "{}"))
            except json.JSONDecodeError:
                row["detail"] = {}
        return rows

    def chain_health(self) -> Dict[str, Any]:
        stats = {
            "tide": self.store.fetch_one("SELECT COUNT(*) AS c FROM sb_tide_ledger")["c"],
            "evap": self.store.fetch_one("SELECT COUNT(*) AS c FROM sb_evap_reading")["c"],
            "sealed": self.store.fetch_one(
                "SELECT COUNT(*) AS c FROM sb_brine_seal WHERE status='sealed'"
            )["c"],
            "grades_ok": self.store.fetch_one(
                "SELECT COUNT(*) AS c FROM sb_crystal_grade WHERE qualified=1 AND voided=0"
            )["c"],
            "mounds": self.store.fetch_one("SELECT COUNT(*) AS c FROM sb_salt_mound")["c"],
            "ships": self.store.fetch_one("SELECT COUNT(*) AS c FROM sb_shipment")["c"],
        }
        violations: List[str] = []
        orphan_evap = self.store.fetch_one(
            """
            SELECT COUNT(*) AS c FROM sb_evap_reading e
            LEFT JOIN sb_brine_seal s ON s.evap_reading_id=e.id AND s.status='sealed'
            WHERE s.id IS NULL
            """
        )["c"]
        if orphan_evap:
            violations.append(f"仍有 {orphan_evap} 条蒸发采集未封存")
        unqualified_grades = self.store.fetch_one(
            "SELECT COUNT(*) AS c FROM sb_crystal_grade WHERE qualified=0 AND voided=0"
        )["c"]
        if unqualified_grades:
            violations.append(f"存在 {unqualified_grades} 张不合格分级证")
        return {"stats": stats, "violations": violations, "healthy": len(violations) == 0}

    def describe_mound(self, mound_id: int) -> Optional[Dict[str, Any]]:
        mound = self.store.fetch_one(
            """
            SELECT m.*, g.cert_code, g.grade_class, g.qualified,
                   s.seal_code, e.pool_code
            FROM sb_salt_mound m
            JOIN sb_crystal_grade g ON g.id=m.grade_cert_id
            JOIN sb_brine_seal s ON s.id=g.brine_seal_id
            JOIN sb_evap_reading e ON e.id=s.evap_reading_id
            WHERE m.id=?
            """,
            (mound_id,),
        )
        if not mound:
            return None
        ships = self.store.fetch_all(
            "SELECT ship_code, ship_ton, consignee, shipped_at FROM sb_shipment WHERE mound_id=?",
            (mound_id,),
        )
        mound["shipments"] = ships
        return mound

    # ------------------------------------------------------------------
    # saltbrine-15 · 编年审计：铜牌落款时刻 / 复位时刻 / 清账红章号
    # 缺一不得收工。
    # ------------------------------------------------------------------

    def f15_timeline(self, seal_id: Optional[int] = None, limit: int = 100) -> List[Dict[str, Any]]:
        rows = self.store.fetch_all(
            """
            SELECT id, action, entity, entity_id, actor, detail_json, logged_at
            FROM sb_audit_trail
            WHERE action LIKE 'f15_%'
            ORDER BY id ASC LIMIT ?
            """,
            (limit,),
        )
        items: List[Dict[str, Any]] = []
        for row in rows:
            try:
                detail = json.loads(row.pop("detail_json", "{}"))
            except json.JSONDecodeError:
                detail = {}
            if seal_id is not None and detail.get("seal_id") != seal_id:
                continue
            items.append({**row, "detail": detail})
        return items

    def f15_completion(self, seal_id: int) -> Dict[str, bool]:
        """收工核验：复位抄录、落款姓名+工号+时刻、红章号+发运单号、撤回 commit。"""
        timeline = self.f15_timeline(seal_id)
        actions = {item["action"]: item["detail"] for item in timeline}

        handover = actions.get("f15_handover_reset") or {}
        sign = actions.get("f15_plaque_sign") or {}
        stamps = [
            item["detail"] for item in timeline
            if item["action"] == "f15_clearance_stamp"
        ]
        revoked = "f15_revoke_committed" in actions
        return {
            "reset_recorded": bool(handover.get("reset_at")),
            "chronicle_sign_time": bool(sign.get("signed_at")),
            "plaque_name_and_emp_no": bool(sign.get("sign_name") and sign.get("sign_emp_no")),
            "chronicle_stamp_no": bool(
                any(d.get("stamp_no") and d.get("ship_code") for d in stamps)
            ),
            "clearance_pairs_complete": bool(stamps),
            "revoke_committed": revoked,
        }