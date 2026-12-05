"""saltbrine-15 · 封存撤回与发运联锁服务（正确性口径：甲）。

甲写法（本仓唯一口径，不与乙的影子升正混用）：
  封存撤回与发运占用解析到同一张联锁卡位
  ``f15-card:seal:{seal_id}``，卡位内以同一事实包 ``evaluate`` 裁决，
  撤回的正式态改口与清账复核在**同一个 SQLite 事务**内完成；
  半撤未清发运 / 铜牌未重新落款（姓名+工号）/ 复位时刻未抄录 /
  红章号与发运单号校验失败 → 撤回失败，``sb_brine_seal`` 正式行零改，
  并落双席半撤拒条。

影子撤运匣（``sb_f15_revoke_box``，缺陷残留）只作只读旁证，
任何读模型都不得把它抬成正式扣余。
"""
from __future__ import annotations

import json
import secrets
from contextlib import contextmanager
from html import escape
from typing import Any, Dict, Iterator, List, Optional, Tuple

from backend.bindings import StoreBindingMixin
from backend.identity import OperatorProfile
from backend.mutex import ResourceMutex
from backend.policy import BrinePolicy, PolicyViolation
from backend.store import SaltbrineStore

CARD_KEY_PREFIX = "f15-card:seal:"
SOURCE_TAG = "backend.f15_interlock.evaluate"

COPY_DESKS: List[Dict[str, str]] = [
    {"copy_no": "1", "desk": "ship", "desk_label": "发运席联",
     "title": "半撤拒条 · 发运席一联"},
    {"copy_no": "2", "desk": "seal", "desk_label": "封存席联",
     "title": "半撤拒条 · 封存席一联"},
]


def card_key_for_seal(seal_id: int) -> str:
    return f"{CARD_KEY_PREFIX}{seal_id}"


def _code(prefix: str) -> str:
    return prefix + secrets.token_hex(4).upper()


class InterlockService(StoreBindingMixin):
    """saltbrine-15 联锁编排：落款/交接/红章/拒条/卡位痕/撤回。"""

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

    # ------------------------------------------------------------------
    # 链路解析与同源状态裁决（灯色 / 写口态 / 撤回许可的唯一来源）
    # ------------------------------------------------------------------

    def _chain(self, seal_id: int) -> Dict[str, Any]:
        seal = self.store.fetch_one(
            "SELECT * FROM sb_brine_seal WHERE id=?", (seal_id,)
        )
        if not seal:
            raise PolicyViolation("SEAL_MISSING", "卤度快照不存在")
        plaque = self.store.fetch_one(
            "SELECT * FROM sb_f15_plaque WHERE seal_id=?", (seal_id,)
        )
        stamps = self.store.fetch_all(
            "SELECT * FROM sb_f15_clearance_stamp WHERE seal_id=? ORDER BY id",
            (seal_id,),
        )
        grade = self.store.fetch_one(
            """
            SELECT * FROM sb_crystal_grade
            WHERE brine_seal_id=? AND voided=0
            ORDER BY id DESC LIMIT 1
            """,
            (seal_id,),
        )
        mound: Optional[Dict[str, Any]] = None
        shipments: List[Dict[str, Any]] = []
        if grade:
            mound = self.store.fetch_one(
                "SELECT * FROM sb_salt_mound WHERE grade_cert_id=? ORDER BY id LIMIT 1",
                (grade["id"],),
            )
            if mound:
                shipments = self.store.fetch_all(
                    "SELECT * FROM sb_shipment WHERE mound_id=? ORDER BY id",
                    (mound["id"],),
                )
        return {
            "seal": seal,
            "plaque": plaque,
            "stamps": stamps,
            "grade": grade,
            "mound": mound,
            "shipments": shipments,
        }

    def seal_id_for_mound(self, mound_id: int) -> Optional[int]:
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

    def card_active(self, seal_id: int) -> bool:
        """挂了联锁检修铜牌（无论落款是否完整）即进入 f15 联锁管控。"""
        row = self.store.fetch_one(
            "SELECT id FROM sb_f15_plaque WHERE seal_id=?", (seal_id,)
        )
        return row is not None

    def evaluate(self, seal_id: int) -> Dict[str, Any]:
        """计算联锁同源事实包。页面灯、写口灰态、撤回裁决全部消费此结构。"""
        chain = self._chain(seal_id)
        seal = chain["seal"]
        plaque = chain["plaque"]
        stamps = chain["stamps"]
        mound = chain["mound"]
        shipments = chain["shipments"]

        stamped_codes = {s["ship_code"] for s in stamps}
        unstamped_codes = [
            sh["ship_code"] for sh in shipments if sh["ship_code"] not in stamped_codes
        ]

        active = plaque is not None
        sign_name = (plaque["sign_name"] or "").strip() if plaque else ""
        sign_emp_no = (plaque["sign_emp_no"] or "").strip() if plaque else ""
        plaque_complete = bool(
            plaque
            and plaque["complete"] == 1
            and sign_name
            and sign_emp_no
            and plaque["signed_at"]
        )
        reset_confirmed = bool(plaque and (plaque["maintain_reset_at"] or "").strip())
        clearance_complete = len(unstamped_codes) == 0
        seal_sealed = seal["status"] == "sealed"

        light_green = active and plaque_complete and reset_confirmed and seal_sealed
        reasons: List[str] = []
        block: Optional[Dict[str, str]] = None

        if not active:
            reasons.append("F15_NO_PLAQUE")
            block = {
                "code": "F15_NO_PLAQUE",
                "message": "该封存未挂联锁检修铜牌，盐务规则拒绝无落款半撤策略",
            }
        elif not plaque_complete:
            if not sign_name:
                code, message = "PLAQUE_UNSIGNED", "联锁检修铜牌尚未落款（姓名缺失），禁止半撤"
            elif not sign_emp_no:
                code, message = "PLAQUE_EMP_NO_MISSING", "铜牌落款缺工号，联锁保持断开，禁止撤运"
            else:
                code, message = "PLAQUE_SIGN_INCOMPLETE", "铜牌落款要素不完整，联锁保持断开"
            reasons.append(code)
            block = {"code": code, "message": message}
        elif not reset_confirmed:
            reasons.append("LATCH_RESET_MISSING")
            block = {
                "code": "LATCH_RESET_MISSING",
                "message": "检修班交接未抄录联锁复位时刻，闩回落迟未真复位，禁止撤运",
            }
        elif not clearance_complete:
            reasons.append("CLEARANCE_PENDING")
            block = {
                "code": "CLEARANCE_PENDING",
                "message": (
                    "发运清账红章未齐（未配对发运单："
                    + (", ".join(unstamped_codes) or "无")
                    + "），半撤未清发运，禁止撤回封存"
                ),
            }
        elif not seal_sealed:
            reasons.append("F15_SEAL_NOT_SEALED")
            block = {
                "code": "F15_SEAL_NOT_SEALED",
                "message": f"封存正式态为 {seal['status']}，禁止重复撤回",
            }

        light = "green" if light_green else ("red" if active else "none")
        return {
            "source": SOURCE_TAG,
            "seal_id": seal_id,
            "seal_code": seal["seal_code"],
            "seal_status": seal["status"],
            "card_key": card_key_for_seal(seal_id),
            "active": active,
            "light": light,
            "closed": light_green,
            "plaque": dict(plaque) if plaque else None,
            "plaque_complete": plaque_complete,
            "sign_name": sign_name,
            "sign_emp_no": sign_emp_no,
            "signed_at": plaque["signed_at"] if plaque else None,
            "reset_at": plaque["maintain_reset_at"] if plaque else None,
            "reset_confirmed": reset_confirmed,
            "stamps": [dict(s) for s in stamps],
            "clearance_total": len(shipments),
            "clearance_stamped": len(shipments) - len(unstamped_codes),
            "clearance_complete": clearance_complete,
            "unstamped_ship_codes": unstamped_codes,
            "mound_id": mound["id"] if mound else None,
            "remain_ton": mound["remain_ton"] if mound else None,
            "ship_write_writable": bool(light_green and clearance_complete),
            "revoke_allowed": bool(light_green and clearance_complete),
            "reasons": reasons,
            "block": block,
        }

    def light_overview(self) -> Dict[str, Any]:
        plaques = self.store.fetch_all("SELECT DISTINCT seal_id FROM sb_f15_plaque ORDER BY id")
        items = [self.evaluate(int(row["seal_id"])) for row in plaques]
        if not items:
            return {"light": "none", "active_count": 0, "items": []}
        light = "green" if all(g["light"] == "green" for g in items) else "red"
        return {"light": light, "active_count": len(items), "items": items}

    def ship_gate_for_mound(self, mound_id: int) -> Dict[str, Any]:
        mound = self.store.fetch_one(
            "SELECT * FROM sb_salt_mound WHERE id=?", (mound_id,)
        )
        if not mound:
            raise PolicyViolation("MOUND_MISSING", "堆坨不存在")
        seal_id = self.seal_id_for_mound(mound_id)
        if seal_id is None:
            raise PolicyViolation("CHAIN_BROKEN", "堆坨未关联分级证/封存链")
        gate = self.evaluate(seal_id)
        gate["mound_id"] = mound_id
        gate["remain_ton"] = mound["remain_ton"]
        gate["writable"] = gate["ship_write_writable"]
        return gate

    # ------------------------------------------------------------------
    # 卡位争用痕与卡位持有
    # ------------------------------------------------------------------

    def trace(
        self,
        *,
        card_key: str,
        side: str,
        actor: str,
        outcome: str,
        seal_id: Optional[int] = None,
        mound_id: Optional[int] = None,
        holder: str = "",
        detail: Optional[Dict[str, Any]] = None,
    ) -> int:
        if side not in ("revoke", "ship"):
            raise ValueError(f"非法争用方 side={side!r}")
        return self.store.execute(
            """
            INSERT INTO sb_f15_card_trace(
                card_key, seal_id, mound_id, side, actor, holder, outcome,
                detail_json, event_at
            ) VALUES (?,?,?,?,?,?,?,?,?)
            """,
            (
                card_key,
                seal_id,
                mound_id,
                side,
                actor,
                holder,
                outcome,
                json.dumps(detail or {}, ensure_ascii=False),
                self.store.now_iso(),
            ),
        )

    def list_traces(self, seal_id: Optional[int] = None,
                     card_key: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM sb_f15_card_trace WHERE 1=1"
        params: List[Any] = []
        if seal_id is not None:
            sql += " AND seal_id=?"
            params.append(seal_id)
        if card_key:
            sql += " AND card_key=?"
            params.append(card_key)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        rows = self.store.fetch_all(sql, tuple(params))
        for row in rows:
            try:
                row["detail"] = json.loads(row.pop("detail_json") or "{}")
            except json.JSONDecodeError:
                row["detail"] = {}
                row.pop("detail_json", None)
        return rows

    @contextmanager
    def card_hold(self, seal_id: int, side: str, actor: OperatorProfile) -> Iterator[Tuple[str, str]]:
        """持有撤运/扣余共用卡位；holder 带 side 前缀，争用痕可区分双方。"""
        key = card_key_for_seal(seal_id)
        holder = f"{side}:{actor.username}:{secrets.token_hex(4)}"
        acquired = self.mutex.acquire(key, holder, ttl_seconds=20)
        if not acquired:
            self.trace(
                card_key=key, side=side, actor=actor.username, outcome="blocked",
                seal_id=seal_id, holder=holder, detail={"reason": "card_busy"},
            )
            raise PolicyViolation(
                "F15_CARD_BUSY", "撤运联锁卡位正被另一方占用，争用请求已被卡位挡下"
            )
        self.trace(
            card_key=key, side=side, actor=actor.username, outcome="acquired",
            seal_id=seal_id, holder=holder, detail={"holder": holder},
        )
        try:
            yield key, holder
        finally:
            self.mutex.release(key, holder)

    # ------------------------------------------------------------------
    # 铜牌挂牌 / 检修交接复位抄录 / 落款
    # ------------------------------------------------------------------

    def _get_plaque(self, seal_id: int) -> Optional[Dict[str, Any]]:
        return self.store.fetch_one(
            "SELECT * FROM sb_f15_plaque WHERE seal_id=?", (seal_id,)
        )

    def hang_plaque(self, actor: OperatorProfile, seal_id: int,
                    shift: str = "联锁检修班") -> Dict[str, Any]:
        seal = self.store.fetch_one("SELECT id FROM sb_brine_seal WHERE id=?", (seal_id,))
        if not seal:
            raise PolicyViolation("SEAL_MISSING", "卤度快照不存在")
        existing = self._get_plaque(seal_id)
        if existing:
            return existing
        code = _code("PLAQUE-F15-")
        now = self.store.now_iso()
        pid = self.store.execute(
            """
            INSERT INTO sb_f15_plaque(
                plaque_code, seal_id, card_key, shift, status, complete, created_at
            ) VALUES (?,?,?,?, 'unsigned', 0, ?)
            """,
            (code, seal_id, card_key_for_seal(seal_id), shift, now),
        )
        self.store.audit(
            "f15_plaque_hung", "f15_plaque", pid, actor.username,
            {"seal_id": seal_id, "plaque_code": code, "shift": shift},
        )
        return self._get_plaque(seal_id) or {}

    def record_handover(
        self,
        actor: OperatorProfile,
        seal_id: int,
        reset_at: str,
        shift: str = "联锁检修甲班",
        recorder_name: str = "",
    ) -> Dict[str, Any]:
        """检修班交接必须抄录联锁复位时刻（闩真复位的系统凭据），入编年。"""
        reset_at = (reset_at or "").strip()
        if not reset_at:
            raise PolicyViolation(
                "F15_RESET_TIME_REQUIRED", "检修班交接必须抄录联锁复位时刻"
            )
        try:
            parsed = reset_at[:-1] if reset_at.endswith("Z") else reset_at
            # 仅校验可解析，保留原始抄录字符串入编年。
            from datetime import datetime
            datetime.fromisoformat(parsed)
        except ValueError as exc:
            raise PolicyViolation(
                "F15_RESET_TIME_INVALID", "联锁复位时刻格式无法解析"
            ) from exc
        plaque = self._get_plaque(seal_id) or self.hang_plaque(actor, seal_id, shift)
        now = self.store.now_iso()
        self.store.execute(
            """
            UPDATE sb_f15_plaque
               SET maintain_reset_at=?, reset_recorded_by=?, handover_at=?, shift=?
             WHERE id=?
            """,
            (reset_at, recorder_name or actor.display_name, now, shift, plaque["id"]),
        )
        self.store.audit(
            "f15_handover_reset", "f15_plaque", plaque["id"], actor.username,
            {
                "seal_id": seal_id,
                "card_key": card_key_for_seal(seal_id),
                "shift": shift,
                "reset_at": reset_at,
                "recorder": recorder_name or actor.display_name,
            },
        )
        return self._get_plaque(seal_id) or {}

    def sign_plaque(
        self, actor: OperatorProfile, seal_id: int, sign_name: str, sign_emp_no: str
    ) -> Dict[str, Any]:
        """铜牌重新落款：姓名与工号双要素入编年，缺一联锁保持断开。"""
        name = (sign_name or "").strip()
        emp_no = (sign_emp_no or "").strip()
        plaque = self._get_plaque(seal_id) or self.hang_plaque(actor, seal_id)
        missing: List[str] = []
        if not name:
            missing.append("sign_name")
        if not emp_no:
            missing.append("sign_emp_no")
        if missing:
            # 残缺口令也落一行 incomplete 痕迹，但 complete 永远不为 1。
            self.store.execute(
                """
                UPDATE sb_f15_plaque
                   SET sign_name=?, sign_emp_no=?, complete=0, status='incomplete'
                 WHERE id=?
                """,
                (name, emp_no, plaque["id"]),
            )
            self.store.audit(
                "f15_plaque_sign_rejected", "f15_plaque", plaque["id"], actor.username,
                {"seal_id": seal_id, "missing": missing,
                 "sign_name": name, "sign_emp_no": emp_no},
            )
            label = "姓名" if "sign_name" in missing else ""
            label += "、工号" if "sign_emp_no" in missing else ""
            raise PolicyViolation(
                "PLAQUE_SIGN_INCOMPLETE",
                f"联锁检修铜牌落款缺少{label}，联锁保持断开，禁止撤运",
            )
        signed_at = self.store.now_iso()
        self.store.execute(
            """
            UPDATE sb_f15_plaque
               SET sign_name=?, sign_emp_no=?, signed_at=?, complete=1, status='signed'
             WHERE id=?
            """,
            (name, emp_no, signed_at, plaque["id"]),
        )
        self.store.audit(
            "f15_plaque_sign", "f15_plaque", plaque["id"], actor.username,
            {
                "seal_id": seal_id,
                "plaque_code": plaque["plaque_code"],
                "sign_name": name,
                "sign_emp_no": emp_no,
                "signed_at": signed_at,
            },
        )
        return self._get_plaque(seal_id) or {}

    # ------------------------------------------------------------------
    # 发运清账红章（红章号与发运单号同窗）
    # ------------------------------------------------------------------

    def stamp_clearance(
        self,
        actor: OperatorProfile,
        stamp_no: str,
        ship_code: str,
        seal_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        self.policy.assert_red_stamp_pair(stamp_no, ship_code)
        stamp_no = stamp_no.strip()
        ship_code = ship_code.strip()
        ship = self.store.fetch_one(
            "SELECT * FROM sb_shipment WHERE ship_code=?", (ship_code,)
        )
        if not ship:
            raise PolicyViolation(
                "CLEARANCE_SHIP_NOT_FOUND", f"发运单号 {ship_code} 不存在，红章校验失败禁撤"
            )
        mound = self.store.fetch_one(
            "SELECT * FROM sb_salt_mound WHERE id=?", (ship["mound_id"],)
        )
        grade = self.store.fetch_one(
            "SELECT brine_seal_id FROM sb_crystal_grade WHERE id=?",
            (ship["grade_cert_id"],),
        )
        chain_seal_id = int(grade["brine_seal_id"]) if grade else None
        if seal_id is not None and chain_seal_id is not None and int(seal_id) != chain_seal_id:
            raise PolicyViolation(
                "CLEARANCE_CHAIN_MISMATCH", "红章发运单与所撤封存不在同一联锁链"
            )
        if chain_seal_id is None:
            raise PolicyViolation("CHAIN_BROKEN", "发运单无法回溯到封存快照")
        dup_stamp = self.store.fetch_one(
            "SELECT id FROM sb_f15_clearance_stamp WHERE stamp_no=?", (stamp_no,)
        )
        if dup_stamp:
            raise PolicyViolation("CLEARANCE_STAMP_DUP", f"红章号 {stamp_no} 已使用")
        dup_ship = self.store.fetch_one(
            "SELECT id FROM sb_f15_clearance_stamp WHERE ship_code=?", (ship_code,)
        )
        if dup_ship:
            raise PolicyViolation(
                "CLEARANCE_SHIP_ALREADY_STAMPED", f"发运单 {ship_code} 已盖清账红章"
            )
        now = self.store.now_iso()
        sid = self.store.execute(
            """
            INSERT INTO sb_f15_clearance_stamp(
                stamp_no, ship_code, shipment_id, mound_id, seal_id,
                stamped_at, actor, created_at
            ) VALUES (?,?,?,?,?,?,?,?)
            """,
            (
                stamp_no, ship_code, ship["id"], ship["mound_id"], chain_seal_id,
                now, actor.username, now,
            ),
        )
        self.store.audit(
            "f15_clearance_stamp", "f15_clearance_stamp", sid, actor.username,
            {
                "seal_id": chain_seal_id,
                "stamp_no": stamp_no,
                "ship_code": ship_code,
                "shipment_id": ship["id"],
                "mound_id": ship["mound_id"],
                "stamped_at": now,
            },
        )
        return self.store.fetch_one(
            "SELECT * FROM sb_f15_clearance_stamp WHERE id=?", (sid,)
        ) or {}

    # ------------------------------------------------------------------
    # 影子撤运匣（缺陷残留只读旁证；固定非正式扣余）
    # ------------------------------------------------------------------

    def seed_shadow_box(
        self, actor: OperatorProfile, seal_id: int, mound_id: Optional[int], note: str = ""
    ) -> Dict[str, Any]:
        code = _code("REVBOX-F15-")
        now = self.store.now_iso()
        bid = self.store.execute(
            """
            INSERT INTO sb_f15_revoke_box(
                box_code, seal_id, mound_id, status, promoted, note, created_at
            ) VALUES (?,?,?, 'shadow', 0, ?, ?)
            """,
            (code, seal_id, mound_id,
             note or "半撤影子撤运匣残留：不得被发运页抬成正式扣余", now),
        )
        self.store.audit(
            "f15_shadow_box_seeded", "f15_revoke_box", bid, actor.username,
            {"seal_id": seal_id, "box_code": code, "note": note},
        )
        return self.store.fetch_one("SELECT * FROM sb_f15_revoke_box WHERE id=?", (bid,)) or {}

    def list_boxes(self, seal_id: Optional[int] = None) -> List[Dict[str, Any]]:
        sql = """
            SELECT b.*, s.seal_code, m.mound_code
            FROM sb_f15_revoke_box b
            JOIN sb_brine_seal s ON s.id=b.seal_id
            LEFT JOIN sb_salt_mound m ON m.id=b.mound_id
            WHERE 1=1
        """
        params: List[Any] = []
        if seal_id is not None:
            sql += " AND b.seal_id=?"
            params.append(seal_id)
        sql += " ORDER BY b.id DESC"
        rows = self.store.fetch_all(sql, tuple(params))
        for row in rows:
            # 甲口径下影子匣永远不是正式扣余，且永不自动升正。
            row["formal_deduction"] = False
            row["is_shadow"] = row["status"] == "shadow"
        return rows

    # ------------------------------------------------------------------
    # 半撤拒条（双席各一份 + 双席签收）
    # ------------------------------------------------------------------

    def _serialize_slip(self, row: Dict[str, Any]) -> Dict[str, Any]:
        slip = dict(row)
        try:
            slip["copies"] = json.loads(slip.pop("copies_json") or "[]")
        except json.JSONDecodeError:
            slip["copies"] = []
            slip.pop("copies_json", None)
        try:
            slip["snapshot"] = json.loads(slip.pop("snapshot_json") or "{}")
        except json.JSONDecodeError:
            slip["snapshot"] = {}
            slip.pop("snapshot_json", None)
        slip["closed"] = slip["status"] == "closed"
        return slip

    def create_rejection(
        self,
        actor: OperatorProfile,
        seal_id: int,
        reason_code: str,
        reason_message: str,
        gate: Dict[str, Any],
    ) -> Dict[str, Any]:
        code = _code("REJ-F15-")
        now = self.store.now_iso()
        copies = [dict(c) for c in COPY_DESKS]
        snapshot = {
            "light": gate.get("light"),
            "plaque_complete": gate.get("plaque_complete"),
            "reset_confirmed": gate.get("reset_confirmed"),
            "clearance_complete": gate.get("clearance_complete"),
            "unstamped_ship_codes": gate.get("unstamped_ship_codes"),
            "seal_status": gate.get("seal_status"),
        }
        sid = self.store.execute(
            """
            INSERT INTO sb_f15_revoke_slip(
                slip_code, seal_id, card_key, reason_code, reason_message,
                snapshot_json, copies_json, created_at, status
            ) VALUES (?,?,?,?,?,?,?,?, 'await_dual_sign')
            """,
            (
                code, seal_id, card_key_for_seal(seal_id), reason_code, reason_message,
                json.dumps(snapshot, ensure_ascii=False),
                json.dumps(copies, ensure_ascii=False), now,
            ),
        )
        self.store.audit(
            "f15_reject_slip", "f15_revoke_slip", sid, actor.username,
            {"seal_id": seal_id, "slip_code": code, "reason": reason_code,
             "copies": len(copies)},
        )
        return self.get_slip(sid) or {}

    def list_slips(self, seal_id: Optional[int] = None, limit: int = 100) -> List[Dict[str, Any]]:
        if seal_id is None:
            rows = self.store.fetch_all(
                "SELECT * FROM sb_f15_revoke_slip ORDER BY id DESC LIMIT ?", (limit,)
            )
        else:
            rows = self.store.fetch_all(
                "SELECT * FROM sb_f15_revoke_slip WHERE seal_id=? ORDER BY id DESC LIMIT ?",
                (seal_id, limit),
            )
        return [self._serialize_slip(r) for r in rows]

    def get_slip(self, slip_id: int) -> Optional[Dict[str, Any]]:
        row = self.store.fetch_one(
            "SELECT * FROM sb_f15_revoke_slip WHERE id=?", (slip_id,)
        )
        return self._serialize_slip(row) if row else None

    def sign_slip(self, actor: OperatorProfile, slip_id: int,
                  desk: str, signer_name: str) -> Dict[str, Any]:
        if desk not in ("ship", "seal"):
            raise PolicyViolation("SLIP_DESK_INVALID", "拒条签收席别必须为 ship（发运席）或 seal（封存席）")
        signer = (signer_name or "").strip()
        if not signer:
            raise PolicyViolation("SLIP_SIGNER_REQUIRED", "拒条签收人姓名必填")
        slip = self.store.fetch_one(
            "SELECT * FROM sb_f15_revoke_slip WHERE id=?", (slip_id,)
        )
        if not slip:
            raise PolicyViolation("SLIP_MISSING", "半撤拒条不存在")
        signer_col = "ship_desk_signer" if desk == "ship" else "seal_desk_signer"
        at_col = "ship_desk_signed_at" if desk == "ship" else "seal_desk_signed_at"
        existing = slip[signer_col] or ""
        if existing:
            if existing != signer:
                raise PolicyViolation(
                    "SLIP_ALREADY_SIGNED", f"该席拒条已由 {existing} 签收，不得冒签"
                )
            return self.get_slip(slip_id) or {}
        now = self.store.now_iso()
        other_signed = bool(
            (slip["seal_desk_signer"] if desk == "ship" else slip["ship_desk_signer"])
        )
        new_status = "closed" if other_signed else (
            "ship_signed" if desk == "ship" else "seal_signed"
        )
        self.store.execute(
            f"""
            UPDATE sb_f15_revoke_slip
               SET {signer_col}=?, {at_col}=?, status=?,
                   closed_at=CASE WHEN ?='closed' THEN ? ELSE closed_at END
             WHERE id=?
            """,
            (signer, now, new_status, new_status, now, slip_id),
        )
        self.store.audit(
            "f15_rejection_sign", "f15_revoke_slip", slip_id, actor.username,
            {"seal_id": slip["seal_id"], "slip_code": slip["slip_code"],
             "desk": desk, "signer": signer, "status": new_status},
        )
        if new_status == "closed":
            closed_slip = self.get_slip(slip_id) or {}
            self.store.audit(
                "f15_rejection_closed", "f15_revoke_slip", slip_id, actor.username,
                {"seal_id": slip["seal_id"], "slip_code": slip["slip_code"],
                 "ship_desk_signer": closed_slip.get("ship_desk_signer", ""),
                 "seal_desk_signer": closed_slip.get("seal_desk_signer", "")},
            )
        return self.get_slip(slip_id) or {}

    def render_print_html(self, slip: Dict[str, Any]) -> str:
        """打印页：发运席 / 封存席各一份，含签收栏。"""
        copies_html = []
        for copy in slip.get("copies", []):
            desk = copy["desk"]
            signer = slip.get(f"{desk}_desk_signer") or ""
            signed_at = slip.get(f"{desk}_desk_signed_at") or ""
            sign_block = (
                f'<p class="signed">签收人：<b>{escape(signer)}</b>'
                f"　签收时刻：{escape(signed_at)}</p>"
                if signer else
                '<p class="pending">签收人：＿＿＿＿＿＿＿＿　签收时刻：＿＿＿＿＿＿＿＿</p>'
            )
            copies_html.append(
                f"""
                <section class="sb-print-copy">
                  <div class="copy-head">
                    <h2>{escape(copy['title'])}</h2>
                    <span class="copy-no">副本 {escape(copy['copy_no'])} / 共 2 份</span>
                  </div>
                  <table class="slip-table">
                    <tr><th>拒条编号</th><td>{escape(slip['slip_code'])}</td>
                        <th>关联封存</th><td>seal_id={escape(str(slip['seal_id']))}</td></tr>
                    <tr><th>卡位</th><td colspan="3">{escape(slip['card_key'])}</td></tr>
                    <tr><th>拒因代码</th><td>{escape(slip['reason_code'])}</td>
                        <th>开条时刻</th><td>{escape(slip['created_at'])}</td></tr>
                    <tr><th>拒因说明</th><td colspan="3">{escape(slip['reason_message'])}</td></tr>
                  </table>
                  <div class="sign-line">{sign_block}</div>
                  <p class="foot">本拒条须由{escape(copy['desk_label'])}经办人签收；
                  双席签收缺一不算完成。</p>
                </section>
                """
            )
        return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8" />
<title>半撤拒条 {escape(slip['slip_code'])}</title>
<style>
  body {{ font-family: "Microsoft YaHei","PingFang SC",sans-serif; color:#1f2933; margin:24px; }}
  h1 {{ font-size:20px; color:#0c3d5c; margin:0 0 4px; }}
  .meta {{ color:#5c574f; font-size:13px; margin-bottom:16px; }}
  .no-print {{ margin:12px 0; }}
  .sb-print-copy {{ border:2px solid #0c3d5c; border-radius:8px; padding:18px 20px; margin-bottom:24px; }}
  .copy-head {{ display:flex; justify-content:space-between; align-items:baseline;
      border-bottom:1px dashed #b8a88c; padding-bottom:8px; margin-bottom:12px; }}
  .copy-head h2 {{ font-size:17px; margin:0; color:#8a2f1c; }}
  .copy-no {{ font-size:12px; color:#5c574f; }}
  table.slip-table {{ width:100%; border-collapse:collapse; font-size:14px; }}
  .slip-table th {{ background:#f0e8dc; text-align:left; width:110px; padding:8px;
      border:1px solid #d4c4a8; }}
  .slip-table td {{ padding:8px; border:1px solid #d4c4a8; }}
  .sign-line {{ margin-top:18px; font-size:15px; }}
  .signed {{ color:#1e5631; }}
  .pending {{ color:#8a4b12; }}
  .foot {{ margin-top:14px; font-size:12px; color:#5c574f; }}
  @media print {{
    .no-print {{ display:none; }}
    .sb-print-copy {{ page-break-after: always; border:1.5px solid #000; }}
    body {{ margin: 0; }}
  }}
</style></head>
<body>
  <h1>盐田晒卤结晶台 · 联锁检修半撤拒条（saltbrine-15）</h1>
  <div class="meta">主链路：封存撤回与发运联锁禁半撤（口径甲）｜落库边界可断言</div>
  <div class="no-print"><button onclick="window.print()"
     style="padding:8px 18px;font-size:14px;background:#0c3d5c;color:#fff;border:none;border-radius:6px;cursor:pointer">
     打印双席拒条</button></div>
  {''.join(copies_html)}
</body></html>"""

    # ------------------------------------------------------------------
    # 甲口径核心：同事务联锁撤回
    # ------------------------------------------------------------------

    def revoke_seal(
        self, actor: OperatorProfile, seal_id: int, reason: str = ""
    ) -> Dict[str, Any]:
        seal = self.store.fetch_one(
            "SELECT * FROM sb_brine_seal WHERE id=?", (seal_id,)
        )
        if not seal:
            raise PolicyViolation("SEAL_MISSING", "卤度快照不存在")
        if seal["status"] == "revoked":
            raise PolicyViolation("F15_ALREADY_REVOKED", "该封存已正式撤回，不得重复撤回")

        with self.card_hold(seal_id, "revoke", actor) as (key, holder):
            # 卡位内取同源事实包并由盐务规则服务裁决（拒绝无落款半撤策略）。
            gate = self.evaluate(seal_id)
            try:
                self.policy.assert_revoke_strategy(gate)
            except PolicyViolation as exc:
                slip = self.create_rejection(
                    actor, seal_id, exc.code, exc.message, gate
                )
                self.trace(
                    card_key=key, side="revoke", actor=actor.username, outcome="rejected",
                    seal_id=seal_id, holder=holder,
                    detail={"reason": exc.code, "slip_code": slip.get("slip_code")},
                )
                exc.extra["rejection"] = slip
                raise

            plaque = gate["plaque"] or {}
            stamp_nos = [s["stamp_no"] for s in gate["stamps"]]
            revoke_code = _code("RVK-F15-")
            revoked_at = self.store.now_iso()

            # 甲口径落库边界：正式撤回记录 + 封存正式态改口在同一事务，
            # 事务内对清账与封存态做新鲜复核；任一步失败整体回滚、正式态零改。
            with self.store.transaction() as conn:
                fresh = conn.execute(
                    "SELECT status FROM sb_brine_seal WHERE id=?", (seal_id,)
                ).fetchone()
                if not fresh or fresh["status"] != "sealed":
                    raise PolicyViolation(
                        "F15_SEAL_STATE_CHANGED", "卡位内复核发现封存正式态已变化，撤回中止"
                    )
                unstamped = conn.execute(
                    """
                    SELECT sh.ship_code
                    FROM sb_shipment sh
                    JOIN sb_salt_mound m ON m.id = sh.mound_id
                    JOIN sb_crystal_grade g ON g.id = m.grade_cert_id
                    WHERE g.brine_seal_id=?
                      AND sh.ship_code NOT IN (
                          SELECT ship_code FROM sb_f15_clearance_stamp WHERE seal_id=?
                      )
                    """,
                    (seal_id, seal_id),
                ).fetchall()
                if unstamped:
                    codes = [r["ship_code"] for r in unstamped]
                    raise PolicyViolation(
                        "CLEARANCE_PENDING",
                        f"事务内复核发现未清账发运单 {codes}，撤回回滚",
                    )
                cur = conn.execute(
                    """
                    INSERT INTO sb_f15_seal_revoke(
                        revoke_code, seal_id, card_key, plaque_id, plaque_code,
                        sign_name, sign_emp_no, signed_at, reset_at, stamp_nos_json,
                        reason, revoked_at, actor_username, actor_name, created_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        revoke_code, seal_id, key, plaque.get("id"),
                        plaque.get("plaque_code", ""), gate["sign_name"],
                        gate["sign_emp_no"], gate["signed_at"], gate["reset_at"],
                        json.dumps(stamp_nos, ensure_ascii=False), reason or "",
                        revoked_at, actor.username, actor.display_name, revoked_at,
                    ),
                )
                revoke_id = int(cur.lastrowid)
                conn.execute(
                    "UPDATE sb_brine_seal SET status='revoked' WHERE id=?",
                    (seal_id,),
                )

            self.store.audit(
                "f15_revoke_committed", "sb_f15_seal_revoke", revoke_id, actor.username,
                {
                    "seal_id": seal_id,
                    "revoke_code": revoke_code,
                    "card_key": key,
                    "sign_name": gate["sign_name"],
                    "sign_emp_no": gate["sign_emp_no"],
                    "signed_at": gate["signed_at"],
                    "reset_at": gate["reset_at"],
                    "stamp_nos": stamp_nos,
                },
            )
            self.trace(
                card_key=key, side="revoke", actor=actor.username, outcome="committed",
                seal_id=seal_id, holder=holder,
                detail={"revoke_code": revoke_code, "stamp_nos": stamp_nos},
            )
            row = self.store.fetch_one(
                "SELECT * FROM sb_f15_seal_revoke WHERE id=?", (revoke_id,)
            )
            out = dict(row) if row else {}
            out["stamp_nos"] = stamp_nos
            return out

    # ------------------------------------------------------------------
    # 演练场景：构造 saltbrine-15 专链（默认还原事发态）
    # ------------------------------------------------------------------

    def provision_scenario(
        self,
        actor: OperatorProfile,
        *,
        pool_code: str = "ZF-F15-01",
        stacked_ton: float = 10.0,
        seed_ship_ton: float = 2.0,
        incident: bool = True,
    ) -> Dict[str, Any]:
        # 延迟导入避免与 ship_flow 的顶层互导形成循环。
        from backend.brine_seal_flow import BrineSealFlow
        from backend.crystal_flow import CrystalGradeFlow
        from backend.mound_flow import SaltMoundFlow
        from backend.ship_flow import ShipmentFlow

        sampled_at = self.store.now_iso()
        evap_id = self.store.execute(
            """
            INSERT INTO sb_evap_reading(
                pool_code, sampled_at, brix_value, surface_temp_c, humidity_pct,
                refract_source, operator_name, humidity_source
            ) VALUES (?,?,20.6,30.0,55.0,'manual',?,'manual')
            """,
            (pool_code, sampled_at, actor.display_name),
        )
        seal = BrineSealFlow(self.store).seal_reading(
            actor, evap_id, "saltbrine-15 联锁演练见证"
        )
        seal_id = int(seal["id"])
        cert = CrystalGradeFlow(self.store).issue_formal_grade(
            actor, seal_id, "一级", stacked_ton, 0.22
        )
        yard_slot = f"YK-F15-{secrets.token_hex(3).upper()}"
        mound = SaltMoundFlow(self.store).stack_into_yard(
            actor, int(cert["id"]), yard_slot, stacked_ton
        )
        mound_id = int(mound["id"])
        ship = ShipmentFlow(self.store).dispatch_deduct(
            actor, mound_id, seed_ship_ton, "F15演练收货席"
        )
        plaque = None
        box = None
        if incident:
            plaque = self.hang_plaque(
                actor, seal_id, shift="联锁检修班（铜牌未落款·事发态）"
            )
            box = self.seed_shadow_box(
                actor, seal_id, mound_id,
                note="缺陷残留：半撤影子撤运匣，编号不得被发运页抬成正式扣余",
            )
        return {
            "seal_id": seal_id,
            "seal_code": seal["seal_code"],
            "evap_id": evap_id,
            "cert_id": int(cert["id"]),
            "cert_code": cert["cert_code"],
            "mound_id": mound_id,
            "mound_code": mound["mound_code"],
            "yard_slot": mound["yard_slot"],
            "shipment_id": int(ship["id"]),
            "ship_code": ship["ship_code"],
            "ship_ton": seed_ship_ton,
            "stacked_ton": stacked_ton,
            "remain_ton": round(stacked_ton - seed_ship_ton, 4),
            "plaque_id": plaque["id"] if plaque else None,
            "plaque_code": plaque["plaque_code"] if plaque else None,
            "shadow_box": (
                {"box_id": box["id"], "box_code": box["box_code"]} if box else None
            ),
            "card_key": card_key_for_seal(seal_id),
        }
