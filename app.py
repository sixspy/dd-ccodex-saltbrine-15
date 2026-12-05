"""盐田晒卤结晶台 — FastAPI 入口。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.brine_seal_flow import BrineSealFlow
from backend.crystal_flow import CrystalGradeFlow
from backend.evaporate_flow import EvaporateReadingFlow
from backend.humidity_stub import get_humidity_stub
from backend.identity import IdentityService, SessionTicket
from backend.mound_flow import SaltMoundFlow
from backend.mutex import ResourceMutex
from backend.policy import PolicyViolation
from backend.refract_stub import get_refract_stub
from backend.ship_flow import ShipmentFlow
from backend.store import SaltbrineStore, get_store, set_store
from backend.chronicle import ChronicleService
from backend.tide_flow import TideLedgerFlow
from backend.f15_interlock import InterlockService

ROOT = Path(__file__).resolve().parent
FRONTEND = ROOT / "frontend"
FIXTURES = ROOT / "fixtures" / "seed.json"

app = FastAPI(title="盐田晒卤结晶台", version="1.0.0")

identity = IdentityService()
tide_flow = TideLedgerFlow()
evap_flow = EvaporateReadingFlow()
seal_flow = BrineSealFlow()
crystal_flow = CrystalGradeFlow()
mound_flow = SaltMoundFlow()
ship_flow = ShipmentFlow()
resource_mutex = ResourceMutex()
chronicle = ChronicleService()
f15_interlock = InterlockService()


def policy_to_http(exc: PolicyViolation) -> HTTPException:
    return HTTPException(status_code=409, detail=exc.as_dict())


def get_ticket(x_saltbrine_token: Optional[str] = Header(default=None)) -> Optional[SessionTicket]:
    return identity.resolve_token(x_saltbrine_token)


def require_writer(ticket: Optional[SessionTicket] = Depends(get_ticket)) -> SessionTicket:
    try:
        identity.require_writer(ticket)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e)) from e
    if not ticket:
        raise HTTPException(status_code=401, detail="未登录")
    return ticket


def require_reader(ticket: Optional[SessionTicket] = Depends(get_ticket)) -> SessionTicket:
    try:
        identity.require_any(ticket)
    except PermissionError as e:
        raise HTTPException(status_code=401, detail=str(e)) from e
    if not ticket:
        raise HTTPException(status_code=401, detail="未登录")
    return ticket


class LoginBody(BaseModel):
    username: str
    password: str


class TideBody(BaseModel):
    pond_code: str
    tide_date: str
    inflow_cubic: float
    salinity_start: float
    salinity_end: float
    note: str = ""


class EvapManualBody(BaseModel):
    pool_code: str
    brix_value: float
    surface_temp_c: float = 25.0
    humidity_pct: Optional[float] = None
    tide_ledger_id: Optional[int] = None


class EvapLiveBody(BaseModel):
    pool_code: str
    surface_temp_c: float = 28.0
    tide_ledger_id: Optional[int] = None
    include_humidity: bool = False


class SealBody(BaseModel):
    evap_reading_id: int
    witness: str = ""


class GradeBody(BaseModel):
    brine_seal_id: int
    grade_class: str
    net_ton: float
    moisture_pct: float


class MoundBody(BaseModel):
    grade_cert_id: int
    yard_slot: str
    stacked_ton: float


class ShipBody(BaseModel):
    mound_id: int
    ship_ton: float
    consignee: str


class F15ScenarioBody(BaseModel):
    pool_code: str = "ZF-F15-01"
    stacked_ton: float = 10.0
    seed_ship_ton: float = 2.0
    incident: bool = True


class F15HandoverBody(BaseModel):
    seal_id: int
    reset_at: str
    shift: str = "联锁检修甲班"
    recorder_name: str = ""


class F15PlaqueSignBody(BaseModel):
    seal_id: int
    sign_name: str
    sign_emp_no: str


class F15StampBody(BaseModel):
    stamp_no: str
    ship_code: str
    seal_id: Optional[int] = None


class F15RevokeBody(BaseModel):
    seal_id: int
    reason: str = ""


class F15SlipSignBody(BaseModel):
    desk: str
    signer_name: str


class RefractConnectBody(BaseModel):
    cable_id: str


class HumidityPairBody(BaseModel):
    sensor_sn: str


@app.on_event("startup")
def on_startup() -> None:
    store = get_store()
    if FIXTURES.is_file():
        existing = store.fetch_one("SELECT COUNT(*) AS c FROM sb_operator")
        if not existing or existing["c"] == 0:
            store.load_seed_file(FIXTURES)


@app.get("/api/health")
def health() -> Dict[str, str]:
    return {"status": "ok", "service": "saltbrine"}


@app.get("/api/meta")
def meta() -> Dict[str, Any]:
    store = get_store()
    counts = {
        "tide_ledgers": store.fetch_one("SELECT COUNT(*) AS c FROM sb_tide_ledger")["c"],
        "evap_readings": store.fetch_one("SELECT COUNT(*) AS c FROM sb_evap_reading")["c"],
        "brine_seals": store.fetch_one("SELECT COUNT(*) AS c FROM sb_brine_seal")["c"],
        "crystal_grades": store.fetch_one("SELECT COUNT(*) AS c FROM sb_crystal_grade")["c"],
        "salt_mounds": store.fetch_one("SELECT COUNT(*) AS c FROM sb_salt_mound")["c"],
        "shipments": store.fetch_one("SELECT COUNT(*) AS c FROM sb_shipment")["c"],
    }
    return {
        "name": "盐田晒卤结晶台",
        "domain": "盐业·晒卤结晶与堆坨发运",
        "port": int(os.environ.get("SALTBRINE_PORT", "13140")),
        "db_path": store.db_path,
        "schema_counts": counts,
        "main_chain": "纳潮池账登记 → 蒸发池卤度采集 → 卤度快照封存 → 结晶出盐分级 → 堆坨入库 → 发运扣坨余盐",
    }


@app.post("/api/auth/login")
def login(body: LoginBody) -> Dict[str, Any]:
    ticket = identity.authenticate(body.username.strip(), body.password)
    if not ticket:
        raise HTTPException(status_code=401, detail="账号或口令错误")
    return {
        "token": ticket.token,
        "username": ticket.operator.username,
        "role": ticket.operator.role,
        "display_name": ticket.operator.display_name,
    }


@app.post("/api/auth/logout")
def logout(ticket: SessionTicket = Depends(require_reader)) -> Dict[str, bool]:
    identity.logout(ticket.token)
    return {"ok": True}


@app.get("/api/dashboard/summary")
def dashboard_summary(_: SessionTicket = Depends(require_reader)) -> Dict[str, Any]:
    store = get_store()
    ponds = tide_flow.ponds_catalog()
    unsealed = evap_flow.pools_without_seal()
    qualified = crystal_flow.list_certs(only_qualified=True, limit=10)
    yards = mound_flow.yard_inventory()
    recent_ships = ship_flow.list_shipments(limit=8)
    locks = store.fetch_all("SELECT * FROM sb_resource_lock")
    return {
        "ponds": ponds,
        "unsealed_evap_count": len(unsealed),
        "qualified_certs": qualified,
        "yards": yards,
        "recent_shipments": recent_ships,
        "active_locks": locks,
    }


@app.get("/api/tide/ledgers")
def tide_list(pond_code: Optional[str] = None, _: SessionTicket = Depends(require_reader)):
    return {"items": tide_flow.list_ledgers(pond_code)}


@app.get("/api/tide/ponds")
def tide_ponds(_: SessionTicket = Depends(require_reader)):
    return {"items": tide_flow.ponds_catalog()}


@app.post("/api/tide/ledgers")
def tide_register(body: TideBody, ticket: SessionTicket = Depends(require_writer)):
    try:
        row = tide_flow.register_tide(
            ticket.operator,
            body.pond_code,
            body.tide_date,
            body.inflow_cubic,
            body.salinity_start,
            body.salinity_end,
            body.note,
        )
    except PolicyViolation as e:
        raise policy_to_http(e) from e
    return {"item": row}


@app.get("/api/evap/readings")
def evap_list(pool_code: Optional[str] = None, _: SessionTicket = Depends(require_reader)):
    return {"items": evap_flow.list_readings(pool_code)}


@app.get("/api/evap/unsealed")
def evap_unsealed(_: SessionTicket = Depends(require_reader)):
    return {"items": evap_flow.pools_without_seal()}


@app.post("/api/evap/readings/manual")
def evap_manual(body: EvapManualBody, ticket: SessionTicket = Depends(require_writer)):
    try:
        row = evap_flow.sample_manual(
            ticket.operator,
            body.pool_code,
            body.brix_value,
            body.surface_temp_c,
            body.humidity_pct,
            body.tide_ledger_id,
        )
    except PolicyViolation as e:
        raise policy_to_http(e) from e
    return {"item": row}


@app.post("/api/evap/readings/live")
def evap_live(body: EvapLiveBody, ticket: SessionTicket = Depends(require_writer)):
    try:
        row = evap_flow.sample_from_refract_live(
            ticket.operator,
            body.pool_code,
            body.surface_temp_c,
            body.tide_ledger_id,
            body.include_humidity,
        )
    except PolicyViolation as e:
        raise policy_to_http(e) from e
    return {"item": row}


@app.get("/api/seal/list")
def seal_list(_: SessionTicket = Depends(require_reader)):
    return {"items": seal_flow.list_seals()}


@app.post("/api/seal/create")
def seal_create(body: SealBody, ticket: SessionTicket = Depends(require_writer)):
    try:
        row = seal_flow.seal_reading(ticket.operator, body.evap_reading_id, body.witness)
    except PolicyViolation as e:
        raise policy_to_http(e) from e
    return {"item": row}


@app.get("/api/crystal/certs")
def crystal_list(qualified_only: bool = False, _: SessionTicket = Depends(require_reader)):
    return {"items": crystal_flow.list_certs(only_qualified=qualified_only)}


@app.post("/api/crystal/issue")
def crystal_issue(body: GradeBody, ticket: SessionTicket = Depends(require_writer)):
    try:
        row = crystal_flow.issue_formal_grade(
            ticket.operator,
            body.brine_seal_id,
            body.grade_class,
            body.net_ton,
            body.moisture_pct,
        )
    except PolicyViolation as e:
        raise policy_to_http(e) from e
    return {"item": row}


@app.get("/api/mound/list")
def mound_list(_: SessionTicket = Depends(require_reader)):
    return {"items": mound_flow.list_mounds()}


@app.get("/api/mound/yards")
def mound_yards(_: SessionTicket = Depends(require_reader)):
    return {"items": mound_flow.yard_inventory()}


@app.post("/api/mound/stack")
def mound_stack(body: MoundBody, ticket: SessionTicket = Depends(require_writer)):
    try:
        row = mound_flow.stack_into_yard(
            ticket.operator,
            body.grade_cert_id,
            body.yard_slot,
            body.stacked_ton,
        )
    except PolicyViolation as e:
        raise policy_to_http(e) from e
    return {"item": row}


@app.get("/api/ship/list")
def ship_list(_: SessionTicket = Depends(require_reader)):
    return {"items": ship_flow.list_shipments()}


@app.post("/api/ship/dispatch")
def ship_dispatch(body: ShipBody, ticket: SessionTicket = Depends(require_writer)):
    try:
        row = ship_flow.dispatch_deduct(
            ticket.operator,
            body.mound_id,
            body.ship_ton,
            body.consignee,
        )
    except PolicyViolation as e:
        raise policy_to_http(e) from e
    return {"item": row}


# ---------------------------------------------------------------------------
# saltbrine-15 · 封存撤回与发运联锁（口径甲）
# ---------------------------------------------------------------------------


@app.post("/api/f15/scenario")
def f15_scenario(body: F15ScenarioBody, ticket: SessionTicket = Depends(require_writer)):
    try:
        item = f15_interlock.provision_scenario(
            ticket.operator,
            pool_code=body.pool_code,
            stacked_ton=body.stacked_ton,
            seed_ship_ton=body.seed_ship_ton,
            incident=body.incident,
        )
    except PolicyViolation as e:
        raise policy_to_http(e) from e
    return {"item": item}


@app.get("/api/f15/interlock/{seal_id}")
def f15_interlock_detail(seal_id: int, _: SessionTicket = Depends(require_reader)):
    try:
        return {"item": f15_interlock.evaluate(seal_id)}
    except PolicyViolation as e:
        raise policy_to_http(e) from e


@app.get("/api/f15/light")
def f15_light(_: SessionTicket = Depends(require_reader)):
    return f15_interlock.light_overview()


@app.get("/api/f15/ship-gate/{mound_id}")
def f15_ship_gate(mound_id: int, _: SessionTicket = Depends(require_reader)):
    try:
        return {"item": f15_interlock.ship_gate_for_mound(mound_id)}
    except PolicyViolation as e:
        raise policy_to_http(e) from e


@app.post("/api/f15/handover")
def f15_handover(body: F15HandoverBody, ticket: SessionTicket = Depends(require_writer)):
    try:
        item = f15_interlock.record_handover(
            ticket.operator, body.seal_id, body.reset_at,
            shift=body.shift, recorder_name=body.recorder_name,
        )
    except PolicyViolation as e:
        raise policy_to_http(e) from e
    return {"item": item}


@app.post("/api/f15/plaque/sign")
def f15_plaque_sign(body: F15PlaqueSignBody, ticket: SessionTicket = Depends(require_writer)):
    try:
        item = f15_interlock.sign_plaque(
            ticket.operator, body.seal_id, body.sign_name, body.sign_emp_no
        )
    except PolicyViolation as e:
        raise policy_to_http(e) from e
    return {"item": item}


@app.post("/api/f15/clearance/stamp")
def f15_clearance_stamp(body: F15StampBody, ticket: SessionTicket = Depends(require_writer)):
    try:
        item = f15_interlock.stamp_clearance(
            ticket.operator, body.stamp_no, body.ship_code, seal_id=body.seal_id
        )
    except PolicyViolation as e:
        raise policy_to_http(e) from e
    return {"item": item}


@app.post("/api/f15/revoke")
def f15_revoke(body: F15RevokeBody, ticket: SessionTicket = Depends(require_writer)):
    try:
        item = seal_flow.revoke_with_interlock(
            ticket.operator, body.seal_id, body.reason
        )
    except PolicyViolation as e:
        raise policy_to_http(e) from e
    return {"item": item}


@app.get("/api/f15/rejections")
def f15_rejections(seal_id: Optional[int] = None,
                   _: SessionTicket = Depends(require_reader)):
    return {"items": f15_interlock.list_slips(seal_id)}


@app.get("/api/f15/rejections/{slip_id}")
def f15_rejection_detail(slip_id: int, _: SessionTicket = Depends(require_reader)):
    slip = f15_interlock.get_slip(slip_id)
    if not slip:
        raise HTTPException(status_code=404, detail="半撤拒条不存在")
    return {"item": slip}


@app.post("/api/f15/rejections/{slip_id}/sign")
def f15_rejection_sign(slip_id: int, body: F15SlipSignBody,
                       ticket: SessionTicket = Depends(require_writer)):
    try:
        item = f15_interlock.sign_slip(
            ticket.operator, slip_id, body.desk, body.signer_name
        )
    except PolicyViolation as e:
        raise policy_to_http(e) from e
    return {"item": item}


@app.get("/api/f15/rejections/{slip_id}/print")
def f15_rejection_print(slip_id: int, _: SessionTicket = Depends(require_reader)):
    slip = f15_interlock.get_slip(slip_id)
    if not slip:
        raise HTTPException(status_code=404, detail="半撤拒条不存在")
    return HTMLResponse(f15_interlock.render_print_html(slip))


@app.get("/api/f15/boxes")
def f15_boxes(seal_id: Optional[int] = None, _: SessionTicket = Depends(require_reader)):
    return {"items": f15_interlock.list_boxes(seal_id)}


@app.get("/api/f15/card-traces")
def f15_card_traces(seal_id: Optional[int] = None, card_key: Optional[str] = None,
                     _: SessionTicket = Depends(require_reader)):
    return {"items": f15_interlock.list_traces(seal_id=seal_id, card_key=card_key)}


@app.get("/api/f15/workflow/{seal_id}")
def f15_workflow(seal_id: int, _: SessionTicket = Depends(require_reader)):
    checks = chronicle.f15_completion(seal_id)
    gate = f15_interlock.evaluate(seal_id)
    complete = (
        all(checks.values())
        and gate["plaque_complete"]
        and gate["reset_confirmed"]
        and gate["clearance_complete"]
    )
    return {"item": {"seal_id": seal_id, "complete": complete,
                     "checks": checks, "gate_light": gate["light"]}}


@app.get("/api/stubs/refract/status")
def refract_status(_: SessionTicket = Depends(require_reader)):
    return get_refract_stub().status()


@app.post("/api/stubs/refract/connect")
def refract_connect(body: RefractConnectBody, _: SessionTicket = Depends(require_writer)):
    return get_refract_stub().connect(body.cable_id)


@app.post("/api/stubs/refract/disconnect")
def refract_disconnect(_: SessionTicket = Depends(require_writer)):
    get_refract_stub().disconnect()
    return {"ok": True}


@app.get("/api/stubs/refract/read")
def refract_read(allow_cache: bool = False, _: SessionTicket = Depends(require_reader)):
    return get_refract_stub().read_live_brix(allow_cache=allow_cache)


@app.get("/api/stubs/humidity/status")
def humidity_status(_: SessionTicket = Depends(require_reader)):
    return get_humidity_stub().status()


@app.post("/api/stubs/humidity/pair")
def humidity_pair(body: HumidityPairBody, _: SessionTicket = Depends(require_writer)):
    return get_humidity_stub().pair(body.sensor_sn)


@app.post("/api/stubs/humidity/unpair")
def humidity_unpair(_: SessionTicket = Depends(require_writer)):
    get_humidity_stub().unpair()
    return {"ok": True}


@app.get("/api/stubs/humidity/read")
def humidity_read(allow_stale: bool = False, _: SessionTicket = Depends(require_reader)):
    return get_humidity_stub().read_surface_humidity(allow_stale=allow_stale)


@app.get("/api/mutex/status/{resource_key}")
def mutex_status(resource_key: str, _: SessionTicket = Depends(require_reader)):
    st = resource_mutex.status(resource_key)
    return st or {"resource_key": resource_key, "free": True}


@app.get("/api/chronicle/audits")
def chronicle_audits(_: SessionTicket = Depends(require_reader)):
    return {"items": chronicle.recent_audits()}


@app.get("/api/chronicle/health")
def chronicle_health(_: SessionTicket = Depends(require_reader)):
    return chronicle.chain_health()


@app.get("/api/chronicle/mound/{mound_id}")
def chronicle_mound(mound_id: int, _: SessionTicket = Depends(require_reader)):
    row = chronicle.describe_mound(mound_id)
    if not row:
        raise HTTPException(status_code=404, detail="堆坨不存在")
    return {"item": row}


@app.middleware("http")
async def spa_fallback(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api"):
        return response
    return response


if FRONTEND.is_dir():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND / "assets")), name="assets")

    @app.get("/")
    async def root_page():
        return FileResponse(FRONTEND / "index.html")

    _spa_pages = (
        "index.html",
        "login.html",
        "ponds.html",
        "evaporate.html",
        "seal.html",
        "crystal.html",
        "mounds.html",
        "ship.html",
        "stubs.html",
    )

    def _register_spa_page(fname: str) -> None:
        target = FRONTEND / fname

        @app.get("/" + fname.replace(".html", ""), include_in_schema=False)
        async def _short():
            return FileResponse(target)

        @app.get("/" + fname, include_in_schema=False)
        async def _long():
            return FileResponse(target)

    for _fname in _spa_pages:
        _register_spa_page(_fname)