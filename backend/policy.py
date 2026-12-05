"""晒卤业务不变量校验。"""
from __future__ import annotations

from typing import Any, Dict, Optional

from backend.bindings import StoreBindingMixin
from backend.store import SaltbrineStore

GRADE_MOISTURE_CAP = 0.35
MIN_BRIX_FOR_SEAL = 18.0
MIN_STACK_TON = 0.5


class PolicyViolation(Exception):
    def __init__(self, code: str, message: str, extra: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        # 额外落库边界负载（例如半撤拒条 slip），随 409 detail 一并返回。
        self.extra: Dict[str, Any] = extra or {}

    def as_dict(self) -> Dict[str, str]:
        payload: Dict[str, Any] = {"code": self.code, "message": self.message}
        payload.update(self.extra)
        return payload


class BrinePolicy(StoreBindingMixin):
    def __init__(self, store: Optional[SaltbrineStore] = None) -> None:
        super().__init__(store)

    def assert_evap_exists(self, evap_id: int) -> Dict[str, Any]:
        row = self.store.fetch_one("SELECT * FROM sb_evap_reading WHERE id=?", (evap_id,))
        if not row:
            raise PolicyViolation("EVAP_MISSING", "蒸发池卤度采集记录不存在")
        return row

    def assert_sealed_for_grade(self, brine_seal_id: int) -> Dict[str, Any]:
        seal = self.store.fetch_one("SELECT * FROM sb_brine_seal WHERE id=?", (brine_seal_id,))
        if not seal:
            raise PolicyViolation("SEAL_MISSING", "卤度快照不存在")
        if seal["status"] != "sealed":
            raise PolicyViolation("SEAL_NOT_SEALED", "未封存卤度快照禁止出正式分级证")
        prior = self.store.fetch_one(
            """
            SELECT id FROM sb_crystal_grade
            WHERE brine_seal_id=? AND voided=0
            """,
            (brine_seal_id,),
        )
        if prior:
            raise PolicyViolation("GRADE_DUP", "该封存快照已关联未作废分级证")
        return seal

    def assert_grade_qualified_for_stack(self, cert_id: int) -> Dict[str, Any]:
        cert = self.store.fetch_one("SELECT * FROM sb_crystal_grade WHERE id=?", (cert_id,))
        if not cert:
            raise PolicyViolation("CERT_MISSING", "分级证不存在")
        if cert["voided"]:
            raise PolicyViolation("CERT_VOID", "分级证已作废")
        if not cert["qualified"]:
            raise PolicyViolation("CERT_NOT_QUALIFIED", "未合格正式分级证禁止堆坨入库")
        return cert

    def assert_grade_qualified_for_ship(self, cert_id: int) -> Dict[str, Any]:
        cert = self.assert_grade_qualified_for_stack(cert_id)
        seal = self.store.fetch_one(
            "SELECT status FROM sb_brine_seal WHERE id=?",
            (cert["brine_seal_id"],),
        )
        if not seal or seal["status"] != "sealed":
            raise PolicyViolation("SEAL_BROKEN", "分级证关联快照未封存，禁止发运")
        return cert

    def evaluate_grade_quality(self, moisture_pct: float, net_ton: float, grade_class: str) -> bool:
        if net_ton < MIN_STACK_TON:
            return False
        if moisture_pct > GRADE_MOISTURE_CAP:
            return False
        allowed = {"优级", "一级", "工业盐", "副产盐"}
        if grade_class not in allowed:
            return False
        return True

    def can_seal_brix(self, brix: float) -> bool:
        return brix >= MIN_BRIX_FOR_SEAL

    def mound_remain_ok(self, mound_id: int, ship_ton: float) -> Dict[str, Any]:
        mound = self.store.fetch_one("SELECT * FROM sb_salt_mound WHERE id=?", (mound_id,))
        if not mound:
            raise PolicyViolation("MOUND_MISSING", "堆坨不存在")
        if ship_ton <= 0:
            raise PolicyViolation("SHIP_ZERO", "发运吨数须大于零")
        if ship_ton > mound["remain_ton"] + 1e-6:
            raise PolicyViolation("SHIP_OVER", "发运吨数超过坨内余盐")
        return mound

    def tide_salinity_monotone(self, start: float, end: float) -> None:
        if end < start:
            raise PolicyViolation("TIDE_SALINITY", "纳潮结束后盐度不应低于起始盐度")

    def evap_brix_range(self, brix: float) -> None:
        if brix < 0 or brix > 42:
            raise PolicyViolation("BRIX_RANGE", "卤度读数超出合理量程")

    def link_tide_to_evap(self, tide_id: Optional[int], pool_code: str) -> None:
        if tide_id is None:
            return
        tide = self.store.fetch_one("SELECT pond_code FROM sb_tide_ledger WHERE id=?", (tide_id,))
        if not tide:
            raise PolicyViolation("TIDE_LINK", "关联纳潮账不存在")
        if not pool_code.startswith(tide["pond_code"][:2]):
            raise PolicyViolation("TIDE_LINK", "蒸发池编码与纳潮池区段不匹配")

    # ------------------------------------------------------------------
    # saltbrine-15 · 封存撤回与发运联锁（口径甲）盐务规则
    # 规则服务是“无落款半撤策略”的明确拒绝点；灯色/写口态只认
    # InterlockService.evaluate 这一个同源事实包。
    # ------------------------------------------------------------------

    def assert_red_stamp_pair(self, stamp_no: str, ship_code: str) -> None:
        """清账红章号与发运单号必须同窗齐备，缺号写口保持灰态。"""
        if not (stamp_no or "").strip():
            raise PolicyViolation(
                "CLEARANCE_STAMP_NO_MISSING", "清账红章号缺失，发运扣余写口保持灰态"
            )
        if not (ship_code or "").strip():
            raise PolicyViolation(
                "CLEARANCE_SHIP_NO_MISSING", "发运单号缺失，红章号须与发运单号同窗"
            )

    def assert_revoke_strategy(self, gate: Dict[str, Any]) -> None:
        """甲口径：半撤策略任一联锁要素不满足即拒绝，正式封存零改。"""
        if not gate.get("active"):
            raise PolicyViolation(
                "F15_NO_PLAQUE",
                "该封存未挂联锁检修铜牌，盐务规则拒绝无落款半撤策略",
            )
        if not gate.get("plaque_complete"):
            reasons = gate.get("reasons") or []
            code = "PLAQUE_EMP_NO_MISSING" if "PLAQUE_EMP_NO_MISSING" in reasons else "PLAQUE_UNSIGNED"
            if code == "PLAQUE_EMP_NO_MISSING":
                raise PolicyViolation(
                    code, "铜牌落款缺工号，联锁保持断开，禁止撤运"
                )
            raise PolicyViolation(
                code, "联锁检修铜牌未重新落款（姓名与工号缺一不可），禁止半撤"
            )
        if not gate.get("reset_confirmed"):
            raise PolicyViolation(
                "LATCH_RESET_MISSING",
                "检修班交接未抄录联锁复位时刻，闩回落迟未真复位，禁止撤运",
            )
        if not gate.get("clearance_complete"):
            unstamped = gate.get("unstamped_ship_codes") or []
            raise PolicyViolation(
                "CLEARANCE_PENDING",
                f"发运清账红章未齐（未配对发运单：{', '.join(unstamped) or '无'}），"
                "半撤未清发运，禁止撤回封存",
            )
        if gate.get("seal_status") != "sealed":
            raise PolicyViolation(
                "F15_SEAL_NOT_SEALED",
                f"封存正式态为 {gate.get('seal_status')}，禁止重复撤回",
            )

    def assert_ship_write_gate(self, gate: Dict[str, Any]) -> None:
        """发运扣余服务写入门禁：与页面灰写口同源，失败闭合。"""
        if not gate.get("active"):
            # 未挂 f15 联锁铜牌的普通链路沿用既有发运规则。
            return
        if gate.get("seal_status") == "revoked":
            raise PolicyViolation(
                "F15_SEAL_REVOKED", "封存已正式撤回，发运扣余写口关闭"
            )
        if not gate.get("plaque_complete"):
            reasons = gate.get("reasons") or []
            code = "INTERLOCK_OPEN_EMP_NO" if "PLAQUE_EMP_NO_MISSING" in reasons else "INTERLOCK_OPEN_PLAQUE"
            raise PolicyViolation(
                code, "联锁检修铜牌落款不全（姓名/工号），联锁保持断开，禁止扣余"
            )
        if not gate.get("reset_confirmed"):
            raise PolicyViolation(
                "INTERLOCK_OPEN_RESET", "联锁复位时刻未抄录、闩未真复位，禁止扣余"
            )
        if not gate.get("clearance_complete"):
            raise PolicyViolation(
                "SHIP_WRITE_GRAY", "清账红章未盖齐，发运扣余页写口保持灰态"
            )