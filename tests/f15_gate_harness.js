/*
 * saltbrine-15 · 发运扣余页写口门控纯函数的 Node 执行 harness。
 * 用法: node f15_gate_harness.js <app.js 绝对路径> <状态数组 JSON>
 * 从 app.js 的 IIFE 中取出 window.SaltbrineUI.shipGateDecision，
 * 对每组页面门控状态返回判定结果，供 tests/sb_f15_ship_ui_yi.py 断言。
 */
"use strict";

const fs = require("fs");
const vm = require("vm");

const appPath = process.argv[2];
const statesJson = process.argv[3] || "[]";

if (!appPath || !fs.existsSync(appPath)) {
  console.error("HARNESS_APP_JS_MISSING:" + appPath);
  process.exit(4);
}

const appJs = fs.readFileSync(appPath, "utf8");

const noop = function () {};
const elementShim = {
  style: {},
  classList: { add: noop, remove: noop, toggle: noop, contains: function () { return false; } },
  addEventListener: noop,
  removeEventListener: noop,
  setAttribute: noop,
  getAttribute: function () { return null; },
  appendChild: noop,
  querySelector: function () { return null; },
  querySelectorAll: function () { return []; },
  closest: function () { return null; },
  focus: noop,
  click: noop,
};

const documentShim = {
  addEventListener: noop,
  removeEventListener: noop,
  getElementById: function () { return null; },
  querySelector: function () { return null; },
  querySelectorAll: function () { return []; },
  createElement: function () { return elementShim; },
  body: { getAttribute: function () { return "ship"; } },
};

const localStorageShim = {
  _store: {},
  getItem: function (k) { return Object.prototype.hasOwnProperty.call(this._store, k) ? this._store[k] : null; },
  setItem: function (k, v) { this._store[k] = String(v); },
  removeItem: function (k) { delete this._store[k]; },
};

const sandbox = {
  console: console,
  setTimeout: setTimeout,
  clearTimeout: clearTimeout,
  setInterval: setInterval,
  clearInterval: clearInterval,
  Date: Date,
  JSON: JSON,
  Math: Math,
  Promise: Promise,
  Object: Object,
  Array: Array,
  String: String,
  Number: Number,
  Boolean: Boolean,
  Error: Error,
};
sandbox.window = sandbox;
sandbox.document = documentShim;
sandbox.localStorage = localStorageShim;
sandbox.location = { href: "", pathname: "/ship" };
sandbox.fetch = undefined;

vm.createContext(sandbox);
try {
  vm.runInContext(appJs, sandbox, { filename: "frontend/assets/app.js" });
} catch (err) {
  console.error("HARNESS_EVAL_ERROR:" + (err && err.stack ? err.stack : String(err)));
  process.exit(5);
}

const ui = sandbox.window.SaltbrineUI;
if (!ui || typeof ui.shipGateDecision !== "function") {
  console.error("NO_SHIP_GATE_DECISION");
  process.exit(3);
}

let states;
try {
  states = JSON.parse(statesJson);
} catch (err) {
  console.error("HARNESS_BAD_STATE_JSON:" + String(err));
  process.exit(6);
}

const results = states.map(function (state) {
  let decision;
  try {
    decision = ui.shipGateDecision(state);
  } catch (err) {
    decision = { threw: String(err) };
  }
  return { state: state, decision: decision };
});

process.stdout.write(JSON.stringify(results, null, 2));
