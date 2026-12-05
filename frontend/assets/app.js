/**
 * 盐田晒卤结晶台 — 前端共用脚本（Vue3 CDN + 原生 DOM）
 */
(function () {
  const TOKEN_KEY = "saltbrine_session_token";
  const USER_KEY = "saltbrine_session_user";

  function getToken() {
    return localStorage.getItem(TOKEN_KEY) || "";
  }

  function setSession(token, profile) {
    localStorage.setItem(TOKEN_KEY, token);
    localStorage.setItem(USER_KEY, JSON.stringify(profile || {}));
  }

  function clearSession() {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USER_KEY);
  }

  function getUser() {
    try {
      return JSON.parse(localStorage.getItem(USER_KEY) || "{}");
    } catch (_e) {
      return {};
    }
  }

  async function api(path, options) {
    const opts = Object.assign({ headers: {} }, options || {});
    const token = getToken();
    if (token) {
      opts.headers["X-Saltbrine-Token"] = token;
    }
    if (opts.body && typeof opts.body === "object" && !(opts.body instanceof FormData)) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    const res = await fetch(path, opts);
    let data = null;
    const ct = res.headers.get("content-type") || "";
    if (ct.includes("application/json")) {
      data = await res.json();
    } else {
      data = { raw: await res.text() };
    }
    if (!res.ok) {
      const msg =
        (data && data.detail && (data.detail.message || data.detail)) ||
        (data && data.message) ||
        "请求失败";
      const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
      err.status = res.status;
      err.payload = data;
      throw err;
    }
    return data;
  }

  function requireAuth(redirectLogin) {
    if (!getToken()) {
      if (redirectLogin !== false) {
        window.location.href = "/login";
      }
      return false;
    }
    return true;
  }

  function mountTopbar(active) {
    const el = document.getElementById("sb-topbar-mount");
    if (!el) return;
    const user = getUser();
    const links = [
      { href: "/index", label: "总览", key: "index" },
      { href: "/ponds", label: "纳潮池账", key: "ponds" },
      { href: "/evaporate", label: "蒸发卤度", key: "evaporate" },
      { href: "/seal", label: "卤度封存", key: "seal" },
      { href: "/crystal", label: "结晶分级", key: "crystal" },
      { href: "/mounds", label: "堆坨入库", key: "mounds" },
      { href: "/ship", label: "发运扣坨", key: "ship" },
      { href: "/stubs", label: "外置空桩", key: "stubs" },
    ];
    const nav = links
      .map(function (l) {
        const cls = l.key === active ? "sb-active" : "";
        return '<a class="' + cls + '" href="' + l.href + '">' + l.label + "</a>";
      })
      .join("");
    el.innerHTML =
      '<header class="sb-topbar">' +
      '<span class="sb-brand">盐田晒卤结晶台</span>' +
      '<nav class="sb-nav">' +
      nav +
      "</nav>" +
      '<div class="sb-user">' +
      (user.display_name || user.username || "未命名") +
      " · " +
      (user.role === "writer" ? "写权限" : "只读") +
      '<br><button type="button" class="sb-btn sb-btn-secondary" id="sb-logout-btn" style="margin-top:4px;padding:2px 8px;font-size:12px">退出</button>' +
      "</div>" +
      "</header>";
    const logout = document.getElementById("sb-logout-btn");
    if (logout) {
      logout.addEventListener("click", async function () {
        try {
          await api("/api/auth/logout", { method: "POST" });
        } catch (_e) {
          /* 忽略 */
        }
        clearSession();
        window.location.href = "/login";
      });
    }
  }

  function showAlert(containerId, message, isError) {
    const box = document.getElementById(containerId);
    if (!box) return;
    box.className = "sb-alert " + (isError ? "sb-alert-error" : "sb-alert-ok");
    box.textContent = message;
    box.classList.remove("sb-hidden");
  }

  function formatTon(v) {
    const n = Number(v);
    if (Number.isNaN(n)) return "—";
    return n.toFixed(2) + " 吨";
  }

  function renderTable(tbodyId, rows, columns) {
    const tb = document.getElementById(tbodyId);
    if (!tb) return;
    if (!rows || !rows.length) {
      tb.innerHTML = '<tr><td colspan="' + columns.length + '">暂无数据</td></tr>';
      return;
    }
    tb.innerHTML = rows
      .map(function (row) {
        const tds = columns
          .map(function (col) {
            let val = row[col.key];
            if (col.format) val = col.format(val, row);
            return "<td>" + (val == null ? "—" : val) + "</td>";
          })
          .join("");
        return "<tr>" + tds + "</tr>";
      })
      .join("");
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  /**
   * saltbrine-15 发运扣余页写口门控纯函数（可被 Node harness 直接执行）。
   * 入参 gate 为 /api/f15/ship-gate 或 /api/f15/interlock 的同源事实包。
   * 规则（口径甲）：灯色与铜牌落款/复位/封存正式态同源；串色立即失败闭合；
   * 红章未齐（clearance_complete=false）写口灰。active===false 的普通链路不接管。
   */
  function shipGateDecision(gate) {
    const g = gate || {};
    if (g.active === false) {
      return {
        writable: true,
        light: "none",
        mismatch: false,
        disableWrite: false,
        gated: false,
        reasonCodes: [],
      };
    }
    const plaqueOk = g.plaque_complete === true;
    const resetOk = g.reset_confirmed === true;
    const clearanceOk = g.clearance_complete === true;
    const sealSealed = g.seal_status === undefined ? true : g.seal_status === "sealed";
    const derivedLight = plaqueOk && resetOk && sealSealed ? "green" : "red";
    const serverLight = g.light === "green" ? "green" : "red";
    const mismatch = !!g.light && g.light !== derivedLight;
    const writable =
      !mismatch && serverLight === "green" && plaqueOk && resetOk &&
      clearanceOk && sealSealed;
    const reasonCodes = [];
    if (!plaqueOk) reasonCodes.push("PLAQUE_INCOMPLETE");
    if (!resetOk) reasonCodes.push("LATCH_RESET_MISSING");
    if (!clearanceOk) reasonCodes.push("CLEARANCE_PENDING");
    if (!sealSealed) reasonCodes.push("SEAL_NOT_SEALED");
    if (mismatch) reasonCodes.push("LIGHT_SOURCE_MISMATCH");
    return {
      writable: writable,
      light: writable ? "green" : "red",
      mismatch: mismatch,
      disableWrite: !writable,
      gated: true,
      reasonCodes: reasonCodes,
    };
  }

  function applyLightDot(el, light) {
    if (!el) return;
    const cls =
      light === "green" ? "sb-light-green" :
      light === "red" ? "sb-light-red" : "sb-light-gray";
    el.className = "sb-light " + cls;
    el.setAttribute("data-sb-light", light || "none");
  }

  function gateBannerClass(decision) {
    if (decision.mismatch) return "sb-gate sb-gate-red";
    if (decision.writable) return "sb-gate sb-gate-green";
    return "sb-gate sb-gate-gray";
  }

  async function pageIndex() {
    requireAuth();
    mountTopbar("index");
    const data = await api("/api/dashboard/summary");
    const meta = await api("/api/meta");
    document.getElementById("sb-meta-name").textContent = meta.name;
    document.getElementById("sb-meta-chain").textContent = meta.main_chain;
    document.getElementById("sb-stat-ponds").textContent = (data.ponds || []).length;
    document.getElementById("sb-stat-unsealed").textContent = data.unsealed_evap_count || 0;
    document.getElementById("sb-stat-yards").textContent = (data.yards || []).length;
    document.getElementById("sb-stat-ships").textContent = (data.recent_shipments || []).length;
    renderTable("sb-ship-tbody", data.recent_shipments, [
      { key: "ship_code" },
      { key: "consignee" },
      { key: "ship_ton", format: formatTon },
      { key: "shipped_at" },
    ]);
    // saltbrine-15：盐田首页只核联锁灯色（与铜牌落款状态同源），不代通读双侧。
    try {
      const light = await api("/api/f15/light");
      applyLightDot(document.getElementById("sb-index-light"), light.light);
      const txt = document.getElementById("sb-index-light-text");
      if (txt) {
        txt.textContent =
          light.light === "green" ? "联锁闭合 · 铜牌落款齐备" :
          light.light === "red" ? "联锁断开/串色 · 立即红" :
          "未挂联锁铜牌";
      }
    } catch (_e) {
      applyLightDot(document.getElementById("sb-index-light"), "none");
    }
  }

  async function pageLogin() {
    const form = document.getElementById("sb-login-form");
    if (!form) return;
    form.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      const fd = new FormData(form);
      try {
        const res = await api("/api/auth/login", {
          method: "POST",
          body: {
            username: fd.get("username"),
            password: fd.get("password"),
          },
        });
        setSession(res.token, {
          username: res.username,
          role: res.role,
          display_name: res.display_name,
        });
        window.location.href = "/index";
      } catch (err) {
        showAlert("sb-login-alert", err.message || "登录失败", true);
      }
    });
  }

  async function pagePonds() {
    requireAuth();
    mountTopbar("ponds");
    const list = await api("/api/tide/ledgers");
    renderTable("sb-tide-tbody", list.items, [
      { key: "pond_code" },
      { key: "tide_date" },
      { key: "inflow_cubic" },
      { key: "salinity_start" },
      { key: "salinity_end" },
      { key: "recorder" },
    ]);
    const user = getUser();
  const form = document.getElementById("sb-tide-form");
    if (form && user.role === "writer") {
      form.classList.remove("sb-hidden");
      form.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const fd = new FormData(form);
        try {
          await api("/api/tide/ledgers", {
            method: "POST",
            body: {
              pond_code: fd.get("pond_code"),
              tide_date: fd.get("tide_date"),
              inflow_cubic: parseFloat(fd.get("inflow_cubic")),
              salinity_start: parseFloat(fd.get("salinity_start")),
              salinity_end: parseFloat(fd.get("salinity_end")),
              note: fd.get("note") || "",
            },
          });
          showAlert("sb-ponds-alert", "纳潮账已登记", false);
          pagePonds();
        } catch (err) {
          showAlert("sb-ponds-alert", err.message, true);
        }
      });
    }
  }

  async function pageEvaporate() {
    requireAuth();
    mountTopbar("evaporate");
    const list = await api("/api/evap/readings");
    renderTable("sb-evap-tbody", list.items, [
      { key: "pool_code" },
      { key: "sampled_at" },
      { key: "brix_value" },
      { key: "refract_source" },
      { key: "operator_name" },
    ]);
    const form = document.getElementById("sb-evap-form");
    const user = getUser();
    if (form && user.role === "writer") {
      form.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const fd = new FormData(form);
        try {
          await api("/api/evap/readings/manual", {
            method: "POST",
            body: {
              pool_code: fd.get("pool_code"),
              brix_value: parseFloat(fd.get("brix_value")),
              surface_temp_c: parseFloat(fd.get("surface_temp_c")),
              tide_ledger_id: fd.get("tide_ledger_id")
                ? parseInt(fd.get("tide_ledger_id"), 10)
                : null,
            },
          });
          showAlert("sb-evap-alert", "卤度采集已保存", false);
          pageEvaporate();
        } catch (err) {
          showAlert("sb-evap-alert", err.message, true);
        }
      });
    }
  }

  async function pageSeal() {
    requireAuth();
    mountTopbar("seal");
    const sealed = await api("/api/seal/list");
    renderTable("sb-seal-tbody", sealed.items, [
      { key: "seal_code" },
      { key: "pool_code" },
      { key: "sealed_brix" },
      { key: "witness" },
      { key: "status" },
    ]);
    const unsealed = await api("/api/evap/unsealed");
    const tb = document.getElementById("sb-unsealed-tbody");
    const user = getUser();
    if (tb) {
      if (!unsealed.items || !unsealed.items.length) {
        tb.innerHTML = '<tr><td colspan="5">全部采集已封存</td></tr>';
      } else {
        tb.innerHTML = unsealed.items
          .map(function (row) {
            const btn =
              user.role === "writer"
                ? '<button type="button" class="sb-btn" data-seal-id="' +
                  row.id +
                  '">封存快照</button>'
                : "—";
            return (
              "<tr><td>" +
              row.id +
              "</td><td>" +
              row.pool_code +
              "</td><td>" +
              row.brix_value +
              "</td><td>" +
              row.sampled_at +
              "</td><td>" +
              btn +
              "</td></tr>"
            );
          })
          .join("");
      }
      tb.querySelectorAll("[data-seal-id]").forEach(function (btn) {
        btn.addEventListener("click", async function () {
          const id = parseInt(btn.getAttribute("data-seal-id"), 10);
          try {
            await api("/api/seal/create", {
              method: "POST",
              body: { evap_reading_id: id, witness: "" },
            });
            showAlert("sb-seal-alert", "快照已封存", false);
            pageSeal();
          } catch (err) {
            showAlert("sb-seal-alert", err.message, true);
          }
        });
      });
    }
    initF15Panel();
  }

  // ------------------------------------------------------------------
  // saltbrine-15 · 卤度封存页联锁控制台（口径甲）
  // ------------------------------------------------------------------
  let f15CurrentSealId = null;
  let f15CurrentSlipId = null;

  function renderF15Light(gate) {
    const dot = document.getElementById("sb-f15-light");
    const text = document.getElementById("sb-f15-light-text");
    const banner = document.getElementById("sb-f15-gate");
    if (!gate) {
      applyLightDot(dot, "none");
      if (text) text.textContent = "未查询联锁状态";
      return;
    }
    applyLightDot(dot, gate.light);
    if (banner) {
      banner.className =
        "sb-gate " +
        (gate.light === "green" ? "sb-gate-green" : gate.active ? "sb-gate-red" : "sb-gate-gray");
    }
    if (text) {
      text.textContent =
        gate.light === "green"
          ? "联锁灯绿：铜牌姓名+工号落款、复位时刻、清账红章均齐备"
          : gate.active
            ? "联锁灯红：" + (gate.block ? gate.block.code + " " + gate.block.message : (gate.reasons || []).join(","))
            : "该封存未挂联锁检修铜牌";
    }
    const detail = document.getElementById("sb-f15-detail");
    if (detail) {
      const plaque = gate.plaque || {};
      const rows = [
        ["铜牌编号", plaque.plaque_code || "—"],
        ["落款姓名", gate.sign_name || "（未落款）"],
        ["落款工号", gate.sign_emp_no || "（缺工号联锁断开）"],
        ["落款时刻", gate.signed_at || "—"],
        ["复位时刻", gate.reset_at || "（交接未抄录）"],
        ["清账", gate.clearance_stamped + "/" + gate.clearance_total + " 单已配对红章"],
        ["未清发运单", (gate.unstamped_ship_codes || []).join("、") || "无"],
        ["封存正式态", gate.seal_status],
      ];
      detail.innerHTML =
        '<dl class="sb-f15-dl">' +
        rows
          .map(function (r) {
            return (
              "<dt>" + escapeHtml(r[0]) + "</dt><dd>" + escapeHtml(r[1]) + "</dd>"
            );
          })
          .join("") +
        "</dl>";
    }
  }

  async function loadF15Slips(sealId) {
    const tb = document.getElementById("sb-f15-slip-tbody");
    if (!tb) return;
    const res = await api("/api/f15/rejections?seal_id=" + encodeURIComponent(sealId));
    const rows = res.items || [];
    if (!rows.length) {
      tb.innerHTML = '<tr><td colspan="6">暂无半撤拒条</td></tr>';
      return;
    }
    tb.innerHTML = rows
      .map(function (s) {
        const printUrl = "/api/f15/rejections/" + s.id + "/print";
        return (
          "<tr><td>" + escapeHtml(s.slip_code) +
          '</td><td><span class="sb-badge sb-badge-warn">' + escapeHtml(s.reason_code) +
          "</span> " + escapeHtml(s.reason_message) +
          "</td><td>" + escapeHtml(s.status) + (s.closed ? "（双席齐）" : "（待双签）") +
          "</td><td>" + escapeHtml(s.ship_desk_signer || "—") +
          "</td><td>" + escapeHtml(s.seal_desk_signer || "—") +
          '</td><td><a class="sb-btn sb-btn-secondary sb-btn-mini" target="_blank" rel="noopener" href="' +
          printUrl + '">打印双席拒条</a> ' +
          '<button type="button" class="sb-btn sb-btn-mini" data-slip-sign="' + s.id +
          '">双席签收</button></td></tr>'
        );
      })
      .join("");
    tb.querySelectorAll("[data-slip-sign]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        f15CurrentSlipId = parseInt(btn.getAttribute("data-slip-sign"), 10);
        const bar = document.getElementById("sb-f15-slip-sign-bar");
        bar.classList.remove("sb-hidden");
        const current = document.getElementById("sb-f15-slip-current");
        const slip = rows.filter(function (r) { return r.id === f15CurrentSlipId; })[0];
        if (current) current.textContent = "当前拒条：" + (slip ? slip.slip_code : f15CurrentSlipId);
        document.getElementById("sb-f15-slip-signer").focus();
      });
    });
  }

  function initF15Panel() {
    const idInput = document.getElementById("sb-f15-seal-id");
    if (!idInput) return;
    const panel = document.getElementById("sb-f15-panel");
    // 静态面板控件只绑定一次；pageSeal 重入（封存/撤回后刷新）不得叠加监听器。
    if (panel && panel.dataset.f15Bound === "1") return;
    if (panel) panel.dataset.f15Bound = "1";
    const user = getUser();
    const writeZone = document.getElementById("sb-f15-write-zone");
    if (writeZone && user.role !== "writer") writeZone.classList.add("sb-hidden");

    async function queryGate() {
      const id = parseInt(idInput.value, 10);
      if (!Number.isFinite(id)) {
        showAlert("sb-seal-alert", "请填写封存快照ID", true);
        return;
      }
      f15CurrentSealId = id;
      try {
        const g = await api("/api/f15/interlock/" + id);
        renderF15Light(g.item);
        await loadF15Slips(id);
      } catch (err) {
        showAlert("sb-seal-alert", err.message, true);
      }
    }

    const queryBtn = document.getElementById("sb-f15-query-btn");
    if (queryBtn) queryBtn.addEventListener("click", queryGate);

    function sealIdFromForm(form) {
      const raw = idInput.value || (form && form.elements.seal_id && form.elements.seal_id.value) || "";
      return parseInt(raw, 10);
    }

    function bindForm(formId, buildBody, okMessage) {
      const form = document.getElementById(formId);
      if (!form || user.role !== "writer") return;
      form.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const sealId = sealIdFromForm(form);
        if (!Number.isFinite(sealId)) {
          showAlert("sb-seal-alert", "请先在顶部填写封存快照ID", true);
          return;
        }
        try {
          await api(form.dataset.f15Endpoint, {
            method: "POST",
            body: Object.assign({ seal_id: sealId }, buildBody(new FormData(form))),
          });
          showAlert("sb-seal-alert", okMessage, false);
          await queryGate();
        } catch (err) {
          showAlert("sb-seal-alert", err.message, true);
          await queryGate();
        }
      });
    }

    const handoverForm = document.getElementById("sb-f15-handover-form");
    if (handoverForm) handoverForm.dataset.f15Endpoint = "/api/f15/handover";
    bindForm(
      "sb-f15-handover-form",
      function (fd) {
        return {
          shift: fd.get("shift") || "联锁检修甲班",
          reset_at: fd.get("reset_at") || "",
          recorder_name: fd.get("recorder_name") || "",
        };
      },
      "检修交接复位时刻已抄录入编年",
    );

    const signForm = document.getElementById("sb-f15-sign-form");
    if (signForm) signForm.dataset.f15Endpoint = "/api/f15/plaque/sign";
    bindForm(
      "sb-f15-sign-form",
      function (fd) {
        return { sign_name: fd.get("sign_name") || "", sign_emp_no: fd.get("sign_emp_no") || "" };
      },
      "铜牌已重新落款（姓名+工号入编年）",
    );

    const stampForm = document.getElementById("sb-f15-stamp-form");
    if (stampForm) stampForm.dataset.f15Endpoint = "/api/f15/clearance/stamp";
    bindForm(
      "sb-f15-stamp-form",
      function (fd) {
        return { stamp_no: fd.get("stamp_no") || "", ship_code: fd.get("ship_code") || "" };
      },
      "清账红章已盖（红章号与发运单号同窗入编年）",
    );

    const revokeBtn = document.getElementById("sb-f15-revoke-btn");
    if (revokeBtn && user.role === "writer") {
      revokeBtn.addEventListener("click", async function () {
        const sealId = parseInt(idInput.value, 10);
        if (!Number.isFinite(sealId)) {
          showAlert("sb-seal-alert", "请先填写封存快照ID", true);
          return;
        }
        if (!window.confirm("确认按口径甲执行封存撤回？任一联锁要素缺失将整体失败且正式态零改。")) return;
        try {
          const res = await api("/api/f15/revoke", {
            method: "POST",
            body: { seal_id: sealId, reason: "卤度封存页发起撤回" },
          });
          showAlert("sb-seal-alert", "封存撤回已同事务原子完成：" + res.item.revoke_code, false);
          await queryGate();
          pageSeal();
        } catch (err) {
          const rejection = err.payload && err.payload.detail && err.payload.detail.rejection;
          showAlert(
            "sb-seal-alert",
            err.message + (rejection ? "（已开半撤拒条 " + rejection.slip_code + "，请双席签收打印）" : ""),
            true,
          );
          await queryGate();
        }
      });
    }

    function signSlip(desk) {
      const signer = (document.getElementById("sb-f15-slip-signer").value || "").trim();
      if (!f15CurrentSlipId) {
        showAlert("sb-seal-alert", "请先在拒条列表选择一张拒条", true);
        return;
      }
      if (!signer) {
        showAlert("sb-seal-alert", "请填写签收人姓名", true);
        return;
      }
      api("/api/f15/rejections/" + f15CurrentSlipId + "/sign", {
        method: "POST",
        body: { desk: desk, signer_name: signer },
      })
        .then(function () {
          showAlert("sb-seal-alert", desk === "ship" ? "发运席签收完成" : "封存席签收完成", false);
          document.getElementById("sb-f15-slip-signer").value = "";
          if (f15CurrentSealId) return loadF15Slips(f15CurrentSealId);
        })
        .catch(function (err) { showAlert("sb-seal-alert", err.message, true); });
    }
    const shipSignBtn = document.getElementById("sb-f15-slip-sign-ship");
    const sealSignBtn = document.getElementById("sb-f15-slip-sign-seal");
    if (shipSignBtn) shipSignBtn.addEventListener("click", function () { signSlip("ship"); });
    if (sealSignBtn) sealSignBtn.addEventListener("click", function () { signSlip("seal"); });

    // 进入页面若已有活动联锁卡位，自动定位并点亮同源灯。
    api("/api/f15/light")
      .then(function (light) {
        if (light && light.active_count > 0 && light.items && light.items[0]) {
          idInput.value = light.items[0].seal_id;
          return queryGate();
        }
        renderF15Light(null);
      })
      .catch(function () { renderF15Light(null); });
  }

  async function pageCrystal() {
    requireAuth();
    mountTopbar("crystal");
    const certs = await api("/api/crystal/certs");
    renderTable("sb-cert-tbody", certs.items, [
      { key: "cert_code" },
      { key: "seal_code" },
      { key: "grade_class" },
      { key: "net_ton", format: formatTon },
      { key: "qualified", format: function (v) {
          return v ? "合格" : "不合格";
        } },
    ]);
    const form = document.getElementById("sb-grade-form");
    const user = getUser();
    if (form && user.role === "writer") {
      form.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const fd = new FormData(form);
        try {
          await api("/api/crystal/issue", {
            method: "POST",
            body: {
              brine_seal_id: parseInt(fd.get("brine_seal_id"), 10),
              grade_class: fd.get("grade_class"),
              net_ton: parseFloat(fd.get("net_ton")),
              moisture_pct: parseFloat(fd.get("moisture_pct")),
            },
          });
          showAlert("sb-crystal-alert", "正式分级证已签发", false);
          pageCrystal();
        } catch (err) {
          showAlert("sb-crystal-alert", err.message, true);
        }
      });
    }
  }

  async function pageMounds() {
    requireAuth();
    mountTopbar("mounds");
    const mounds = await api("/api/mound/list");
    renderTable("sb-mound-tbody", mounds.items, [
      { key: "mound_code" },
      { key: "yard_slot" },
      { key: "cert_code" },
      { key: "stacked_ton", format: formatTon },
      { key: "remain_ton", format: formatTon },
    ]);
    const form = document.getElementById("sb-mound-form");
    const user = getUser();
    if (form && user.role === "writer") {
      form.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const fd = new FormData(form);
        try {
          await api("/api/mound/stack", {
            method: "POST",
            body: {
              grade_cert_id: parseInt(fd.get("grade_cert_id"), 10),
              yard_slot: fd.get("yard_slot"),
              stacked_ton: parseFloat(fd.get("stacked_ton")),
            },
          });
          showAlert("sb-mound-alert", "堆坨入库完成", false);
          pageMounds();
        } catch (err) {
          showAlert("sb-mound-alert", err.message, true);
        }
      });
    }
  }

  let shipControlsBound = false;

  async function loadShipGate(moundId) {
    const banner = document.getElementById("sb-ship-gate");
    const dot = document.getElementById("sb-ship-light");
    const text = document.getElementById("sb-ship-gate-text");
    const btn = document.getElementById("sb-ship-submit");
    const form = document.getElementById("sb-ship-form");
    if (!Number.isFinite(moundId)) {
      applyLightDot(dot, "gray");
      if (text) text.textContent = "请填写堆坨ID以查询联锁写口态";
      return null;
    }
    try {
      const res = await api("/api/f15/ship-gate/" + encodeURIComponent(moundId));
      const gate = res.item;
      const decision = shipGateDecision(gate);
      if (banner) banner.className = gateBannerClass(decision);
      applyLightDot(dot, decision.light);
      if (text) {
        text.textContent = !decision.gated
          ? "该坨未挂 saltbrine-15 联锁铜牌，沿用常规发运规则"
          : decision.writable
            ? "联锁闭合、清账齐备：发运扣余写口开放（可扣）"
            : "联锁写口灰态/断开，禁止扣余：" + decision.reasonCodes.join("、");
      }
      if (btn) btn.disabled = decision.gated ? !decision.writable : false;
      if (form) form.classList.toggle("sb-write-locked", decision.gated && !decision.writable);
      return decision;
    } catch (err) {
      applyLightDot(dot, "red");
      if (banner) banner.className = "sb-gate sb-gate-red";
      if (text) text.textContent = "联锁写口态查询失败，写口失败闭合：" + err.message;
      if (btn) btn.disabled = true;
      if (form) form.classList.add("sb-write-locked");
      return null;
    }
  }

  function renderShadowBoxes(rows) {
    const tb = document.getElementById("sb-shadow-box-tbody");
    if (!tb) return;
    if (!rows || !rows.length) {
      tb.innerHTML = '<tr><td colspan="6">暂无影子撤运匣</td></tr>';
      return;
    }
    tb.innerHTML = rows
      .map(function (b) {
        return (
          "<tr><td>" + escapeHtml(b.box_code) +
          "</td><td>" + escapeHtml(b.seal_code || ("seal-" + b.seal_id)) +
          "</td><td>" + escapeHtml(b.mound_code || "—") +
          '</td><td><span class="sb-badge sb-badge-warn">影子·' + escapeHtml(b.status) +
          "</span></td><td><b>否</b>（非正式扣余）</td>" +
          "<td>" + escapeHtml(b.note || "") + "</td></tr>"
        );
      })
      .join("");
  }

  async function pageShip() {
    requireAuth();
    mountTopbar("ship");
    const ships = await api("/api/ship/list");
    renderTable("sb-ship-tbody", ships.items, [
      { key: "ship_code" },
      { key: "mound_code" },
      { key: "ship_ton", format: formatTon },
      { key: "consignee" },
      { key: "shipped_at" },
    ]);
    try {
      const boxes = await api("/api/f15/boxes");
      renderShadowBoxes(boxes.items);
    } catch (_e) {
      renderShadowBoxes([]);
    }

    const user = getUser();
    const form = document.getElementById("sb-ship-form");
    const moundInput = document.getElementById("sb-ship-mound-id");
    const refreshBtn = document.getElementById("sb-ship-gate-refresh");

    // 静态控件只绑定一次：pageShip 在提交成功后会重入刷新数据，
    // 重复绑定会导致一次提交发出多笔扣余请求。
    if (!shipControlsBound) {
      shipControlsBound = true;
      if (refreshBtn) {
        refreshBtn.addEventListener("click", function () {
          const id = moundInput && moundInput.value ? parseInt(moundInput.value, 10) : NaN;
          loadShipGate(id);
        });
      }
      if (moundInput) {
        moundInput.addEventListener("change", function () {
          const id = parseInt(moundInput.value, 10);
          if (Number.isFinite(id)) loadShipGate(id);
        });
      }
      if (form && user.role === "writer") {
        form.addEventListener("submit", async function (ev) {
          ev.preventDefault();
          const fd = new FormData(form);
          const moundId = parseInt(fd.get("mound_id"), 10);
          // 提交前再以服务端同源裁决校验一次（页面门控只是第一道）。
          const decision = await loadShipGate(moundId);
          if (decision && decision.gated && !decision.writable) {
            showAlert(
              "sb-ship-alert",
              "联锁未放行，发运扣余写口保持灰态：" + decision.reasonCodes.join("、"),
              true,
            );
            return;
          }
          try {
            await api("/api/ship/dispatch", {
              method: "POST",
              body: {
                mound_id: moundId,
                ship_ton: parseFloat(fd.get("ship_ton")),
                consignee: fd.get("consignee"),
              },
            });
            showAlert("sb-ship-alert", "发运扣坨已记账", false);
            pageShip();
          } catch (err) {
            showAlert("sb-ship-alert", err.message, true);
          }
        });
      } else if (form) {
        const btn = document.getElementById("sb-ship-submit");
        if (btn) btn.disabled = true;
      }
    }

    // 每次进入/刷新都重新拉同源灯态并定位活动卡位。
    try {
      const light = await api("/api/f15/light");
      if (light && light.active_count > 0 && light.items && light.items[0] && light.items[0].mound_id) {
        if (moundInput && !moundInput.value) moundInput.value = light.items[0].mound_id;
        await loadShipGate(light.items[0].mound_id);
      } else {
        applyLightDot(document.getElementById("sb-ship-light"), "none");
        const text = document.getElementById("sb-ship-gate-text");
        if (text) text.textContent = "暂无 saltbrine-15 联锁卡位；常规发运写口可用";
      }
    } catch (_e) {
      /* 灯面旁证失败不阻断正式发运表 */
    }
  }

  async function pageStubs() {
    requireAuth();
    mountTopbar("stubs");
    async function refresh() {
      const r = await api("/api/stubs/refract/status");
      const h = await api("/api/stubs/humidity/status");
      document.getElementById("sb-refract-status").textContent = JSON.stringify(r, null, 2);
      document.getElementById("sb-humidity-status").textContent = JSON.stringify(h, null, 2);
    }
    await refresh();
    const user = getUser();
    if (user.role === "writer") {
      document.getElementById("sb-stub-actions").classList.remove("sb-hidden");
    }
    document.getElementById("sb-refract-connect").addEventListener("click", async function () {
      const cable = document.getElementById("sb-cable-id").value;
      await api("/api/stubs/refract/connect", { method: "POST", body: { cable_id: cable } });
      await refresh();
    });
    document.getElementById("sb-humidity-pair").addEventListener("click", async function () {
      const sn = document.getElementById("sb-sensor-sn").value;
      await api("/api/stubs/humidity/pair", { method: "POST", body: { sensor_sn: sn } });
      await refresh();
    });
  }

  /** 页面入口由 body[data-sb-page] 决定 */
  document.addEventListener("DOMContentLoaded", function () {
    const page = document.body.getAttribute("data-sb-page");
    const map = {
      login: pageLogin,
      index: pageIndex,
      ponds: pagePonds,
      evaporate: pageEvaporate,
      seal: pageSeal,
      crystal: pageCrystal,
      mounds: pageMounds,
      ship: pageShip,
      stubs: pageStubs,
    };
    if (page && map[page]) {
      map[page]().catch(function (err) {
        console.error(err);
        if (page !== "login") {
          showAlert("sb-global-alert", err.message || "加载失败", true);
        }
      });
    }
  });

  window.SaltbrineUI = {
    api: api,
    getToken: getToken,
    requireAuth: requireAuth,
    mountTopbar: mountTopbar,
    showAlert: showAlert,
    renderTable: renderTable,
    shipGateDecision: shipGateDecision,
    applyLightDot: applyLightDot,
  };
})();