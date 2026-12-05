/*
 * saltbrine-15 · 发运扣余页 DOM 接线 harness（最小 DOM + fetch 桩）。
 * 用法: node f15_page_dom_harness.js <app.js 路径> <mode: incident|green>
 * 实际执行 app.js 的 DOMContentLoaded → pageShip()，
 * 断言写口按钮 disabled、同源灯色 class、横幅 class 与影子匣独立渲染。
 */
"use strict";

const fs = require("fs");
const vm = require("vm");

const appPath = process.argv[2];
const mode = process.argv[3] || "incident";

function makeElement(id) {
  return {
    id: id,
    value: "",
    textContent: "",
    innerHTML: "",
    className: "",
    disabled: false,
    dataset: {},
    style: {},
    _attrs: {},
    _listeners: {},
    classList: {
      add: function () {},
      remove: function () {},
      toggle: function () {},
      contains: function () { return false; },
    },
    setAttribute: function (k, v) { this._attrs[k] = String(v); },
    getAttribute: function (k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; },
    addEventListener: function (t, fn) { this._listeners[t] = fn; },
    removeEventListener: function () {},
    focus: function () {},
    click: function () {},
    appendChild: function () {},
    querySelector: function () { return null; },
    querySelectorAll: function () { return []; },
    closest: function () { return null; },
  };
}

const registry = {};
const documentShim = {
  _ready: null,
  addEventListener: function (type, fn) {
    if (type === "DOMContentLoaded") this._ready = fn;
  },
  removeEventListener: function () {},
  getElementById: function (id) {
    if (!registry[id]) registry[id] = makeElement(id);
    return registry[id];
  },
  querySelector: function () { return null; },
  querySelectorAll: function () { return []; },
  createElement: function () { return makeElement("created"); },
  body: { getAttribute: function () { return "ship"; } },
};

const localStorageShim = {
  _store: {
    saltbrine_session_token: "test-token",
    saltbrine_session_user: JSON.stringify({ username: "salter", role: "writer", display_name: "韩潮" }),
  },
  getItem: function (k) { return Object.prototype.hasOwnProperty.call(this._store, k) ? this._store[k] : null; },
  setItem: function (k, v) { this._store[k] = String(v); },
  removeItem: function (k) { delete this._store[k]; },
};

const incidentGate = {
  active: true, source: "backend.f15_interlock.evaluate",
  seal_id: 3, seal_code: "SEAL-DOM", seal_status: "sealed",
  card_key: "f15-card:seal:3", light: "red", closed: false,
  plaque_complete: false, sign_name: "", sign_emp_no: "",
  reset_confirmed: false, clearance_complete: false,
  unstamped_ship_codes: ["SHIP-DOM-1"], clearance_total: 1, clearance_stamped: 0,
  mound_id: 7, remain_ton: 8.0, ship_write_writable: false, revoke_allowed: false,
  reasons: ["PLAQUE_UNSIGNED"], block: { code: "PLAQUE_UNSIGNED", message: "铜牌未落款" },
  writable: false,
};
const greenGate = Object.assign({}, incidentGate, {
  light: "green", closed: true, plaque_complete: true,
  sign_name: "沈砚", sign_emp_no: "EMP-DOM-1", signed_at: "2026-12-05T01:40:00Z",
  reset_at: "2026-12-05T01:30:00Z", reset_confirmed: true,
  clearance_complete: true, unstamped_ship_codes: [], clearance_stamped: 1,
  ship_write_writable: true, revoke_allowed: true,
  reasons: [], block: null, writable: true,
});
const gate = mode === "green" ? greenGate : incidentGate;

function jsonResponse(payload) {
  return {
    ok: true, status: 200,
    headers: { get: function () { return "application/json"; } },
    json: async function () { return payload; },
    text: async function () { return JSON.stringify(payload); },
  };
}

async function fetchStub(url) {
  const path = String(url || "").split("?")[0];
  if (path === "/api/ship/list") {
    return jsonResponse({ items: [{ ship_code: "SHIP-FORMAL-1", mound_code: "MOUND-1", ship_ton: 2, consignee: "甲", shipped_at: "t" }] });
  }
  if (path === "/api/f15/boxes") {
    return jsonResponse({ items: [{ box_code: "REVBOX-DOM-1", seal_code: "SEAL-DOM", mound_code: "MOUND-7", status: "shadow", promoted: 0, formal_deduction: false, note: "影子匣不得抬成正式扣余" }] });
  }
  if (path === "/api/f15/light") {
    return jsonResponse({ light: gate.light, active_count: 1, items: [gate] });
  }
  if (path.startsWith("/api/f15/ship-gate/")) {
    return jsonResponse({ item: gate });
  }
  return jsonResponse({});
}

const sandbox = {
  console: console,
  setTimeout: setTimeout,
  clearTimeout: clearTimeout,
  setInterval: setInterval,
  clearInterval: clearInterval,
  Date: Date, JSON: JSON, Math: Math, Promise: Promise, Object: Object,
  Array: Array, String: String, Number: Number, Boolean: Boolean, Error: Error,
  parseInt: parseInt, parseFloat: parseFloat, isNaN: isNaN, encodeURIComponent: encodeURIComponent,
};
sandbox.window = sandbox;
sandbox.document = documentShim;
sandbox.localStorage = localStorageShim;
sandbox.location = { href: "", pathname: "/ship" };
sandbox.fetch = function (url, opts) { return fetchStub(url, opts); };

vm.createContext(sandbox);
const appJs = fs.readFileSync(appPath, "utf8");
vm.runInContext(appJs, sandbox, { filename: "frontend/assets/app.js" });

(async function main() {
  if (typeof documentShim._ready !== "function") {
    console.log(JSON.stringify({ mode: mode, ok: false, error: "NO_DOMCONTENTLOADED_HANDLER" }));
    process.exit(3);
  }
  try {
    const maybePromise = documentShim._ready();
    if (maybePromise && typeof maybePromise.then === "function") {
      await maybePromise.catch(function () { /* page catches internally */ });
    }
    // 等待 pageShip 内连续 await（fetch 桩为微任务）落完 DOM。
    await new Promise(function (resolve) { setTimeout(resolve, 300); });

    const submit = registry["sb-ship-submit"];
    const light = registry["sb-ship-light"];
    const banner = registry["sb-ship-gate"];
    const gateText = registry["sb-ship-gate-text"];
    const shadowTb = registry["sb-shadow-box-tbody"];
    const shipTb = registry["sb-ship-tbody"];

    const checks = {
      submit_disabled: !!(submit && submit.disabled),
      submit_enabled: !!(submit && !submit.disabled),
      light_class: light ? light.className : null,
      banner_class: banner ? banner.className : null,
      gate_text: gateText ? gateText.textContent : null,
      shadow_rendered: shadowTb ? shadowTb.innerHTML.indexOf("REVBOX-DOM-1") !== -1 : false,
      shadow_marked_nonformal: shadowTb ? shadowTb.innerHTML.indexOf("非正式扣余") !== -1 : false,
      formal_table_has_formal_ship: shipTb ? shipTb.innerHTML.indexOf("SHIP-FORMAL-1") !== -1 : false,
      formal_table_excludes_shadow: shipTb ? shipTb.innerHTML.indexOf("REVBOX-DOM-1") === -1 : true,
    };

    let ok;
    if (mode === "incident") {
      ok = checks.submit_disabled === true &&
        /sb-light-red/.test(checks.light_class || "") &&
        /sb-gate-(red|gray)/.test(checks.banner_class || "") &&
        checks.shadow_rendered && checks.shadow_marked_nonformal &&
        checks.formal_table_has_formal_ship && checks.formal_table_excludes_shadow;
    } else {
      ok = checks.submit_enabled === true &&
        /sb-light-green/.test(checks.light_class || "") &&
        /sb-gate-green/.test(checks.banner_class || "");
    }
    console.log(JSON.stringify({ mode: mode, ok: ok, checks: checks }, null, 2));
    process.exit(ok ? 0 : 4);
  } catch (err) {
    console.log(JSON.stringify({ mode: mode, ok: false, error: String(err && err.stack || err) }, null, 2));
    process.exit(5);
  }
})();
