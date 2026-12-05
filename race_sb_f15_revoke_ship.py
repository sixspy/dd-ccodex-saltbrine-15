#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""saltbrine-15 · 并发双请求复现/验证脚本：封存撤回 vs 发运扣余 争用同一联锁卡位。

场景编号：saltbrine-15（主链路：封存撤回与发运联锁禁半撤 · 口径甲）

两种模式：
  默认 incident 模式：布置“铜牌未落款 + 影子撤运匣残留 + 一笔正式发运”事发态，
      齐发 撤运(/api/f15/revoke) 与 扣余(/api/ship/dispatch) 两个并发请求。
      安全裁决：双方都必须被联锁/门禁拦下（半撤仍扣即缺陷复现，退出码 2）。
  --green 模式：先补齐 检修复位抄录 → 铜牌姓名+工号落款 → 红章配对发运单，
      再齐发双请求。安全裁决：卡位串行后至多一方提交（半撤半扣皆过即退出码 2）。

用法：
  python3 race_sb_f15_revoke_ship.py [--base http://127.0.0.1:13140]
                                     [--user salter] [--password brine-demo]
                                     [--green] [--rounds 3]
环境变量：SALTBRINE_RACE_BASE / SALTBRINE_RACE_USER / SALTBRINE_RACE_PASSWORD /
          SALTBRINE_RACE_TOKEN（提供则跳过登录）

退出码：0 联锁裁决符合口径；2 复现到“半撤半扣皆过/该拦未拦”；3 环境或请求错误。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Dict, Optional, Tuple

DEFAULT_BASE = os.environ.get("SALTBRINE_RACE_BASE", "http://127.0.0.1:13140").rstrip("/")
DEFAULT_USER = os.environ.get("SALTBRINE_RACE_USER", "salter")
DEFAULT_PASSWORD = os.environ.get("SALTBRINE_RACE_PASSWORD", "brine-demo")


class RaceClient:
    def __init__(self, base: str, token: Optional[str] = None) -> None:
        self.base = base.rstrip("/")
        self.token = token or ""

    def request(self, method: str, path: str, body: Optional[Dict[str, Any]] = None,
                timeout: float = 30.0) -> Tuple[int, Any]:
        url = self.base + path
        data = None
        headers = {"Accept": "application/json"}
        if self.token:
            headers["X-Saltbrine-Token"] = self.token
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                status = resp.status
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            status = exc.code
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return 0, {"_transport_error": str(exc)}
        try:
            return status, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return status, {"raw": raw[:500]}

    def login(self, user: str, password: str) -> Optional[str]:
        status, data = self.request("POST", "/api/auth/login",
                                    {"username": user, "password": password})
        if status == 200 and isinstance(data, dict) and data.get("token"):
            self.token = data["token"]
            print(f"[登录] {user} 成功（{data.get('display_name')} / {data.get('role')}）")
            return self.token
        print(f"[登录] 失败 status={status} data={data}")
        return None


def _detail_code(resp: Tuple[int, Any]) -> str:
    _status, data = resp
    if isinstance(data, dict):
        detail = data.get("detail")
        if isinstance(detail, dict):
            return str(detail.get("code") or "")
        if isinstance(detail, str):
            return detail
    return ""


def _fire_dual(client: RaceClient, scen: Dict[str, Any], ship_ton: float) -> Dict[str, Tuple[int, Any]]:
    """Barrier 齐发双请求，保证两请求尽可能同时进入卡位。"""
    results: Dict[str, Tuple[int, Any]] = {}
    barrier = threading.Barrier(2)

    def revoke_side() -> None:
        barrier.wait()
        results["revoke"] = client.request(
            "POST", "/api/f15/revoke", {"seal_id": scen["seal_id"], "reason": "race 半撤方"}
        )

    def ship_side() -> None:
        barrier.wait()
        results["ship"] = client.request(
            "POST", "/api/ship/dispatch",
            {"mound_id": scen["mound_id"], "ship_ton": ship_ton, "consignee": "争用双席"},
        )

    t1 = threading.Thread(target=revoke_side, name="half-revoke-side")
    t2 = threading.Thread(target=ship_side, name="half-deduct-side")
    t1.start()
    t2.start()
    t1.join(timeout=60)
    t2.join(timeout=60)
    return results


def _print_trace_report(client: RaceClient, seal_id: int) -> Dict[str, int]:
    status, data = client.request("GET", f"/api/f15/card-traces?seal_id={seal_id}")
    sides = {"revoke": 0, "ship": 0}
    if status == 200 and isinstance(data, dict):
        for row in data.get("items", []):
            side = row.get("side")
            if side in sides:
                sides[side] += 1
            print(f"  [争用痕] card={row.get('card_key')} side={side} "
                  f"actor={row.get('actor')} outcome={row.get('outcome')} "
                  f"at={row.get('event_at')}")
    else:
        print(f"  [争用痕] 查询失败 status={status} data={data}")
    return sides


def run_incident_round(client: RaceClient, round_no: int) -> bool:
    print(f"\n=== 第 {round_no} 轮 · incident 事发态（铜牌未落款）===")
    status, data = client.request("POST", "/api/f15/scenario",
                                  {"incident": True, "seed_ship_ton": 2.0})
    if status != 200:
        print(f"[布置场景] 失败 status={status} data={data}")
        return False
    scen = data["item"]
    print(f"[场景] seal={scen['seal_code']} mound={scen['mound_code']} "
          f"首发单={scen['ship_code']} 余盐={scen['remain_ton']} "
          f"影子匣={scen.get('shadow_box', {}).get('box_code')}")

    results = _fire_dual(client, scen, ship_ton=1.0)
    r_status, r_data = results["revoke"]
    s_status, s_data = results["ship"]
    print(f"[半撤方] POST /api/f15/revoke -> {r_status} code={_detail_code(results['revoke'])}")
    print(f"[半扣方] POST /api/ship/dispatch -> {s_status} code={_detail_code(results['ship'])}")
    if r_status >= 400 and isinstance(r_data, dict):
        detail = r_data.get("detail")
        if isinstance(detail, dict) and detail.get("rejection"):
            slip = detail["rejection"]
            print(f"[拒条] {slip.get('slip_code')} 已生成，双席联="
                  f"{[c.get('desk_label') for c in slip.get('copies', [])]}")
    if s_status >= 400 and isinstance(s_data, dict):
        print(f"[半扣方] 拦截消息: {_extract_message(s_data)}")

    sides = _print_trace_report(client, scen["seal_id"])
    gate_status, gate = client.request("GET", f"/api/f15/interlock/{scen['seal_id']}")
    if gate_status == 200:
        g = gate["item"]
        print(f"[同源灯] light={g.get('light')} closed={g.get('closed')} "
              f"plaque_complete={g.get('plaque_complete')} "
              f"reset_confirmed={g.get('reset_confirmed')} "
              f"clearance_complete={g.get('clearance_complete')} "
              f"ship_write_writable={g.get('ship_write_writable')}")

    revoke_ok = r_status == 200
    ship_ok = s_status == 200
    traces_distinguish = sides["revoke"] > 0 and sides["ship"] > 0
    if revoke_ok or ship_ok:
        print("裁决: ❌ 复现缺陷——半撤与半扣至少一方在联锁断开时仍通过"
              f"（revoke_ok={revoke_ok}, ship_ok={ship_ok}）")
        return False
    if not traces_distinguish:
        print("裁决: ❌ 争用痕未能同时区分半撤方与半扣方")
        return False
    print("裁决: ✅ 联锁卡位生效——半撤方与半扣方均被拦，正式封存零改、正式发运零新增")
    return True


def run_green_round(client: RaceClient, round_no: int) -> bool:
    print(f"\n=== 第 {round_no} 轮 · green 合规窗口（落款+复位+红章齐备）===")
    status, data = client.request("POST", "/api/f15/scenario",
                                  {"incident": True, "seed_ship_ton": 2.0})
    if status != 200:
        print(f"[布置场景] 失败 status={status} data={data}")
        return False
    scen = data["item"]
    seal_id = scen["seal_id"]

    def must_ok(label: str, path: str, body: Dict[str, Any]) -> bool:
        st, dd = client.request("POST", path, body)
        if st != 200:
            print(f"[合规前置] {label} 失败 status={st} data={dd}")
            return False
        print(f"[合规前置] {label} OK")
        return True

    stamp_no = f"HZ-RACE-{uuid.uuid4().hex[:8].upper()}"
    if not must_ok("交接抄录复位时刻", "/api/f15/handover",
                   {"seal_id": seal_id, "shift": "争用检修班",
                    "reset_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "recorder_name": "检修班·雷砧"}):
        return False
    if not must_ok("铜牌双要素落款", "/api/f15/plaque/sign",
                   {"seal_id": seal_id, "sign_name": "铜牌落款·沈砚",
                    "sign_emp_no": f"EMP-RACE-{round_no:02d}"}):
        return False
    if not must_ok("清账红章配对发运单", "/api/f15/clearance/stamp",
                   {"stamp_no": stamp_no, "ship_code": scen["ship_code"], "seal_id": seal_id}):
        return False

    results = _fire_dual(client, scen, ship_ton=1.0)
    r_status, r_data = results["revoke"]
    s_status, s_data = results["ship"]
    revoke_ok = r_status == 200
    ship_ok = s_status == 200
    print(f"[半撤方] -> {r_status} code={_detail_code(results['revoke'])}")
    print(f"[半扣方] -> {s_status} code={_detail_code(results['ship'])}")
    _print_trace_report(client, seal_id)

    if revoke_ok and ship_ok:
        print("裁决: ❌ 半撤半扣皆过——联锁卡位未串行，必须红")
        return False
    if not (revoke_ok or ship_ok):
        print(f"裁决: ❌ 双方皆败（异常）: {r_data} | {s_data}")
        return False
    winner = "半撤方(revoke)" if revoke_ok else "半扣方(ship)"
    print(f"裁决: ✅ 卡位串行，唯一提交方={winner}；另一方被同一张卡位/事务复核挡下")
    return True


def _extract_message(data: Any) -> str:
    if isinstance(data, dict):
        detail = data.get("detail")
        if isinstance(detail, dict):
            return str(detail.get("message") or "")
        if isinstance(detail, str):
            return detail
        return str(data.get("message") or "")
    return ""


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="saltbrine-15 撤运/扣余并发双请求脚本")
    parser.add_argument("--base", default=DEFAULT_BASE, help=f"服务根地址（默认 {DEFAULT_BASE}）")
    parser.add_argument("--user", default=DEFAULT_USER)
    parser.add_argument("--password", default=DEFAULT_PASSWORD)
    parser.add_argument("--token", default=os.environ.get("SALTBRINE_RACE_TOKEN", ""))
    parser.add_argument("--green", action="store_true", help="合规窗口争用模式（恰一方提交）")
    parser.add_argument("--rounds", type=int, default=1, help="并发轮数（默认 1）")
    args = parser.parse_args(argv)

    print(f"saltbrine-15 并发争用复现 · base={args.base} · mode={'green' if args.green else 'incident'}")
    client = RaceClient(args.base, args.token or None)
    if not client.token:
        if not client.login(args.user, args.password):
            print("无法登录，退出码 3（请先起服务：uvicorn app:app --port 13140）")
            return 3

    round_fn = run_green_round if args.green else run_incident_round
    all_ok = True
    for i in range(1, max(1, args.rounds) + 1):
        try:
            ok = round_fn(client, i)
        except Exception as exc:  # noqa: BLE001 - 脚本顶层兜底
            print(f"[异常] 第 {i} 轮抛出 {type(exc).__name__}: {exc}")
            ok = False
        all_ok = all_ok and ok
        if i < args.rounds:
            time.sleep(0.2)

    if all_ok:
        print("\n总结: ✅ 全部轮次符合口径甲联锁裁决。")
        return 0
    print("\n总结: ❌ 存在不符合联锁口径的轮次（见红/复现成功）。")
    return 2


if __name__ == "__main__":
    sys.exit(main())
