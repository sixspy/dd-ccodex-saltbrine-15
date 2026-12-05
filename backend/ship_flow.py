"""发运扣坨余盐。"""
from __future__ import annotations

import secrets
from typing import Any, Dict, List, Optional

from backend.identity import OperatorProfile
from backend.mutex import ResourceMutex
from backend.policy import BrinePolicy, PolicyViolation
from backend.bindings import StoreBindingMixin
from backend.store import SaltbrineStore
from backend.f15_interlock import InterlockService


def _ship_code() -> str:
    return "SHIP-" + secrets.token_hex(4).upper()


class ShipmentFlow(StoreBindingMixin):
    def __init__(
        self,
        store: Optional[SaltbrineStore] = None,
        policy: Optional[BrinePolicy] = None,
        mutex: Optional[ResourceMutex] = None,
    ) -> None:
        super().__init__(store)
        self._policy_override = policy
        self._mutex_override = mutex

    @property
    def policy(self) -> BrinePolicy:
        if self._policy_override is not None:
            return self._policy_override
        return BrinePolicy(self.store)

    @property
    def mutex(self) -> ResourceMutex:
        if self._mutex_override is not None:
            return self._mutex_override
        return ResourceMutex(self.store)

    def list_shipments(self, limit: int = 60) -> List[Dict[str, Any]]:
        return self.store.fetch_all(
            """
            SELECT sh.*, m.mound_code, m.remain_ton AS mound_remain, g.cert_code
            FROM sb_shipment sh
            JOIN sb_salt_mound m ON m.id=sh.mound_id
            JOIN sb_crystal_grade g ON g.id=sh.grade_cert_id
            ORDER BY sh.shipped_at DESC LIMIT ?
            """,
            (limit,),
        )

    def get_shipment(self, ship_id: int) -> Optional[Dict[str, Any]]:
        return self.store.fetch_one("SELECT * FROM sb_shipment WHERE id=?", (ship_id,))

    def dispatch_deduct(
        self,
        actor: OperatorProfile,
        mound_id: int,
        ship_ton: float,
        consignee: str,
    ) -> Dict[str, Any]:
        mound = self.policy.mound_remain_ok(mound_id, ship_ton)
        seal_id = self._seal_id_of_mound(mound_id)
        f15 = InterlockService(self.store, policy=self.policy, mutex=self._mutex_override)
        if seal_id is not None and f15.card_active(seal_id):
            # saltbrine-15：该链挂了联锁检修铜牌，发运扣余与封存撤回
            # 争用同一张 f15 卡位；资格/封存状态复核也在卡位内完成，
            # 保证每次 f15 扣余都有卡位痕，且禁半撤仍扣。
            return self._dispatch_under_f15_card(
                actor, mound_id, ship_ton, consignee, seal_id, f15
            )
        # 普通链路沿用既有顺序：先资格/封存不变量，再堆坨锁扣余。
        self.policy.assert_grade_qualified_for_ship(mound["grade_cert_id"])
        return self._dispatch_legacy(actor, mound_id, ship_ton, consignee)

    def _seal_id_of_mound(self, mound_id: int) -> Optional[int]:
        row = self.store.fetch_one(
            """
            SELECT g.brine_seal_id AS seal_id
            FROM sb_salt_mound m
            JOIN sb_crystal_grade g ON g.id=m.grade_cert_id
            WHERE m.id=?
            """,
            (mound_id,),
        )
        return int(row["seal_id"]) if row else None

    def _dispatch_legacy(
        self,
        actor: OperatorProfile,
        mound_id: int,
        ship_ton: float,
        consignee: str,
    ) -> Dict[str, Any]:
        lock_key = f"mound:{mound_id}"
        if not self.mutex.acquire(lock_key, actor.username, ttl_seconds=15):
            raise PolicyViolation("MOUND_LOCKED", "堆坨正在被其它发运占用")
        try:
            return self._deduct_locked(actor, mound_id, ship_ton, consignee)
        finally:
            self.mutex.release(lock_key, actor.username)

    def _dispatch_under_f15_card(
        self,
        actor: OperatorProfile,
        mound_id: int,
        ship_ton: float,
        consignee: str,
        seal_id: int,
        f15: InterlockService,
    ) -> Dict[str, Any]:
        with f15.card_hold(seal_id, "ship", actor) as (key, holder):
            gate = f15.evaluate(seal_id)
            try:
                self.policy.assert_ship_write_gate(gate)
            except PolicyViolation as exc:
                f15.trace(
                    card_key=key, side="ship", actor=actor.username, outcome="rejected",
                    seal_id=seal_id, mound_id=mound_id, holder=holder,
                    detail={"reason": exc.code},
                )
                raise
            try:
                out = self._deduct_locked(actor, mound_id, ship_ton, consignee)
            except PolicyViolation as exc:
                f15.trace(
                    card_key=key, side="ship", actor=actor.username, outcome="rejected",
                    seal_id=seal_id, mound_id=mound_id, holder=holder,
                    detail={"reason": exc.code},
                )
                raise
            f15.trace(
                card_key=key, side="ship", actor=actor.username, outcome="committed",
                seal_id=seal_id, mound_id=mound_id, holder=holder,
                detail={
                    "ship_code": out.get("ship_code"),
                    "ship_ton": ship_ton,
                    "remain_after": out.get("mound_remain_after"),
                },
            )
            return out

    def _deduct_locked(
        self,
        actor: OperatorProfile,
        mound_id: int,
        ship_ton: float,
        consignee: str,
    ) -> Dict[str, Any]:
        """卡位已持有后的扣余内核：新鲜复核 + 同事务更新坨余与正式发运行。"""
        fresh = self.store.fetch_one(
            "SELECT remain_ton, grade_cert_id FROM sb_salt_mound WHERE id=?",
            (mound_id,),
        )
        if not fresh or ship_ton > fresh["remain_ton"] + 1e-6:
            raise PolicyViolation("SHIP_RACE", "余盐已变化，请刷新后重试")
        self.policy.assert_grade_qualified_for_ship(fresh["grade_cert_id"])
        code = _ship_code()
        shipped_at = self.store.now_iso()
        new_remain = round(fresh["remain_ton"] - ship_ton, 4)
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE sb_salt_mound SET remain_ton=? WHERE id=?",
                (new_remain, mound_id),
            )
            cur = conn.execute(
                """
                INSERT INTO sb_shipment(
                    ship_code, mound_id, grade_cert_id, ship_ton, consignee,
                    shipped_at, dispatcher
                ) VALUES (?,?,?,?,?,?,?)
                """,
                (
                    code,
                    mound_id,
                    fresh["grade_cert_id"],
                    ship_ton,
                    consignee,
                    shipped_at,
                    actor.display_name,
                ),
            )
            ship_id = int(cur.lastrowid)
        self.store.audit(
            "ship_deduct",
            "shipment",
            ship_id,
            actor.username,
            {"ship_code": code, "ship_ton": ship_ton, "remain": new_remain},
        )
        out = self.get_shipment(ship_id) or {}
        out["mound_remain_after"] = new_remain
        return out