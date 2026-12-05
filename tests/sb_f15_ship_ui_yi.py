"""saltbrine-15 · 乙视角页面红测：发运扣余页半撤后仍示“可扣”假绿。

盯防的假绿分属三层，禁止单点救齐三红：
  1. 卤度封存服务：联锁灯色与铜牌落款状态必须同源（/api/f15/interlock）；
  2. 发运扣余服务：半撤/落款不全/红章未齐时写口态必须不可扣（/api/f15/ship-gate）；
  3. 发运扣余页：HTML 写口钩子 + app.js 纯门控函数必须失败闭合，
     影子撤运匣编号不得被抬成正式扣余。

说明：本仓正确性口径择定**甲写法**（同事务联锁、正式态零改），
本文件不实现乙的“影子草案→原子升正”，只固化乙视角所盯的页面假绿防线。
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import login_writer
from f15_support import (
    APP_JS,
    INDEX_HTML,
    NODE_HARNESS,
    SEAL_HTML,
    SHIP_HTML,
    create_scenario,
    get_gate,
    remediate,
)

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="需要 node 执行 app.js 门控 harness"
)


def _run_gate_cases(cases):
    proc = subprocess.run(
        ["node", str(NODE_HARNESS), str(APP_JS), json.dumps(cases, ensure_ascii=False)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"node harness 失败: rc={proc.returncode}\n{proc.stderr}"
    return json.loads(proc.stdout)


# ---------------------------------------------------------------------------
# 第三层：发运扣余页静态契约
# ---------------------------------------------------------------------------

def test_yi_01_ship_page_has_gray_write_gate_contract():
    """发运扣余页必须内置灯色与灰写口契约钩子（红章未盖前写口灰态）。"""
    html = SHIP_HTML.read_text(encoding="utf-8")
    assert 'data-sb-page="ship"' in html
    # 联锁灯 / 门控横幅 / 写口钩子
    assert 'id="sb-ship-gate"' in html
    assert 'id="sb-ship-light"' in html
    assert 'data-sb-write-gate="ship"' in html
    assert 'id="sb-ship-submit"' in html
    # 影子撤运匣独立区块，绝不并入正式发运表
    assert 'id="sb-shadow-box-tbody"' in html
    assert "影子撤运匣" in html

    js = APP_JS.read_text(encoding="utf-8")
    assert "shipGateDecision" in js  # 纯函数门控（可被 node 单测）
    assert "/api/f15/ship-gate/" in js  # 页面写口态来自服务端同源状态
    assert "/api/f15/boxes" in js
    assert "sb-shadow-box-tbody" in js
    # pageShip 的正式表仍只吃 /api/ship/list
    assert 'api("/api/ship/list")' in js
    # 静态表单重入不得叠加提交监听器（防一次提交多笔扣余）
    assert "shipControlsBound" in js
    assert "f15Bound" in js


def test_yi_02_seal_page_has_plaque_stamp_and_light_controls():
    """卤度封存页须承载铜牌落款、交接复位、红章配对与同源灯色控件。"""
    html = SEAL_HTML.read_text(encoding="utf-8")
    assert 'data-sb-page="seal"' in html
    for token in (
        'id="sb-f15-light"',
        'id="sb-f15-seal-id"',
        'id="sb-f15-handover-form"',
        'id="sb-f15-sign-form"',
        'id="sb-f15-stamp-form"',
        'id="sb-f15-revoke-btn"',
        'id="sb-f15-slip-tbody"',
    ):
        assert token in html, f"封存页缺少 f15 控件 {token}"
    js = APP_JS.read_text(encoding="utf-8")
    assert "/api/f15/plaque/sign" in js
    assert "/api/f15/handover" in js
    assert "/api/f15/clearance/stamp" in js
    assert "/api/f15/revoke" in js
    assert "renderF15Light" in js or "sb-f15-light" in js


def test_yi_03_index_page_only_carries_interlock_light():
    """盐田首页本枪只加联锁灯色（同源），不代通读封存与发运双侧。"""
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert 'id="sb-index-light"' in html
    assert "saltbrine-15" in html or "撤运联锁灯" in html
    js = APP_JS.read_text(encoding="utf-8")
    assert "/api/f15/light" in js
    # 首页脚本不得新增封存/发运双侧通读面板（只允许灯色一个 f15 拉取）
    page_index_src = js[js.find("async function pageIndex"):js.find("async function pageLogin")]
    assert "/api/f15/light" in page_index_src
    assert "/api/f15/interlock/" not in page_index_src
    assert "/api/f15/revoke" not in page_index_src


# ---------------------------------------------------------------------------
# 第一层 + 第二层：服务端同源状态与写口态
# ---------------------------------------------------------------------------

def test_yi_04_service_gate_is_red_and_not_writable_after_half_revoke(client):
    """半撤事发态：封存服务灯红、发运扣余服务写口不可扣（假绿不得出现）。"""
    c, _store = client
    login_writer(c)
    scen = create_scenario(c)

    gate = get_gate(c, scen["seal_id"])
    assert gate["active"] is True
    assert gate["light"] == "red"
    assert gate["plaque_complete"] is False
    assert gate["reset_confirmed"] is False
    assert gate["clearance_complete"] is False
    assert gate["ship_write_writable"] is False
    # 同源标记：灯色由 evaluate 单一来源产出
    assert gate.get("source") == "backend.f15_interlock.evaluate"

    sg = c.get(f"/api/f15/ship-gate/{scen['mound_id']}")
    assert sg.status_code == 200, sg.text
    ship_gate = sg.json()["item"]
    assert ship_gate["writable"] is False
    assert ship_gate["light"] == "red"
    assert ship_gate["remain_ton"] == pytest.approx(8.0, abs=1e-6)

    light = c.get("/api/f15/light").json()
    assert light["light"] == "red"
    assert light["active_count"] >= 1


def test_yi_05_service_gate_turns_green_only_after_full_compliance(client):
    """合规补齐后同源灯转绿、写口开放；任一要素回退立即红。"""
    c, store = client
    login_writer(c)
    scen = create_scenario(c)
    remediate(c, scen)

    gate = get_gate(c, scen["seal_id"])
    assert gate["light"] == "green"
    assert gate["ship_write_writable"] is True
    sg = c.get(f"/api/f15/ship-gate/{scen['mound_id']}").json()["item"]
    assert sg["writable"] is True
    assert c.get("/api/f15/light").json()["light"] == "green"

    # 串色/回退演练：直接把落款完整标志破坏（模拟铜牌状态与灯源不一致）
    store.execute(
        "UPDATE sb_f15_plaque SET complete=0, status='incomplete' WHERE seal_id=?",
        (scen["seal_id"],),
    )
    gate2 = get_gate(c, scen["seal_id"])
    assert gate2["light"] == "red"
    assert gate2["ship_write_writable"] is False
    assert c.get("/api/f15/light").json()["light"] == "red"


# ---------------------------------------------------------------------------
# 第三层：页面 JS 门控函数（node 实跑 app.js）
# ---------------------------------------------------------------------------

def test_yi_06_page_gate_function_matches_server_states_and_fails_closed():
    """app.js 的 shipGateDecision 对各类状态给出灰/绿判定，串色失败闭合。"""
    cases = [
        # 事发半撤态：红、落款缺、复位缺、清账缺 → 不可写
        {"name": "incident", "light": "red", "plaque_complete": False,
         "reset_confirmed": False, "clearance_complete": False, "seal_status": "sealed"},
        # 铜牌双要素齐、复位抄了，但红章未盖齐 → 写口灰
        {"name": "stamp_pending_gray", "light": "green", "plaque_complete": True,
         "reset_confirmed": True, "clearance_complete": False, "seal_status": "sealed"},
        # 全部齐备 → 可扣（绿）
        {"name": "compliant_green", "light": "green", "plaque_complete": True,
         "reset_confirmed": True, "clearance_complete": True, "seal_status": "sealed"},
        # 串色：服务端报绿但落款事实不全 → 立即红且失败闭合
        {"name": "color_crossed", "light": "green", "plaque_complete": False,
         "reset_confirmed": True, "clearance_complete": True, "seal_status": "sealed"},
        # 封存已撤回 → 即使灯绿也不可写
        {"name": "seal_revoked", "light": "green", "plaque_complete": True,
         "reset_confirmed": True, "clearance_complete": True, "seal_status": "revoked"},
        # 缺工号变体
        {"name": "missing_emp", "light": "red", "plaque_complete": False,
         "reset_confirmed": True, "clearance_complete": True, "seal_status": "sealed"},
    ]
    results = _run_gate_cases(cases)
    by_name = {r["state"]["name"]: r["decision"] for r in results}

    assert by_name["incident"]["writable"] is False
    assert by_name["incident"]["disableWrite"] is True
    assert by_name["stamp_pending_gray"]["writable"] is False
    assert by_name["stamp_pending_gray"]["light"] == "red"
    assert by_name["compliant_green"]["writable"] is True
    assert by_name["compliant_green"]["light"] == "green"
    assert by_name["color_crossed"]["writable"] is False
    assert by_name["color_crossed"]["mismatch"] is True
    assert "LIGHT_SOURCE_MISMATCH" in by_name["color_crossed"]["reasonCodes"]
    assert by_name["seal_revoked"]["writable"] is False
    assert by_name["missing_emp"]["writable"] is False


def test_yi_07_ship_page_renders_gate_banner_from_shared_endpoint(client):
    """页面实际数据通路：ship-gate 载荷字段与 JS 门控入参同名同源。"""
    c, _store = client
    login_writer(c)
    scen = create_scenario(c)
    payload = c.get(f"/api/f15/ship-gate/{scen['mound_id']}").json()["item"]
    results = _run_gate_cases([payload])
    decision = results[0]["decision"]
    assert decision["writable"] is False
    assert decision["disableWrite"] is True
    # 页面将据此把提交按钮置灰（静态确认 app.js 含 disabled 联动与灰态样式钩子）
    js = APP_JS.read_text(encoding="utf-8")
    assert "disabled" in js
    assert "sb-gate-gray" in js or "sb-write-locked" in js


def _run_dom_harness(mode: str) -> dict:
    harness = Path(__file__).resolve().parent / "f15_page_dom_harness.js"
    proc = subprocess.run(
        ["node", str(harness), str(APP_JS), mode],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, (
        f"DOM harness({mode}) 失败 rc={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"
    )
    return json.loads(proc.stdout)


def test_yi_08_ship_page_dom_grays_write_slot_on_false_green_and_greens_when_compliant():
    """实跑 pageShip DOM 接线：半撤事发态按钮灰锁+红灯；合规态开放+绿灯；影子匣不进正式表。"""
    incident = _run_dom_harness("incident")
    assert incident["ok"] is True, incident
    chk = incident["checks"]
    assert chk["submit_disabled"] is True
    assert "sb-light-red" in chk["light_class"]
    assert chk["shadow_rendered"] is True
    assert chk["shadow_marked_nonformal"] is True
    assert chk["formal_table_has_formal_ship"] is True
    assert chk["formal_table_excludes_shadow"] is True

    green = _run_dom_harness("green")
    assert green["ok"] is True, green
    gchk = green["checks"]
    assert gchk["submit_enabled"] is True
    assert "sb-light-green" in gchk["light_class"]
    assert "sb-gate-green" in gchk["banner_class"]
