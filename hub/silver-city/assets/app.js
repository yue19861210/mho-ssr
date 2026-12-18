(function () {
  "use strict";

  const raw = window.SILVER_DATA || {};
  const rawCatalog = Array.isArray(raw.catalog) ? raw.catalog : [];
  // 有的机器是老脚本，重建 catalog 时把 code 写空 —— 这里用内置 S 码→SST 码表兜底，
  // 保证 code / 图片 永远能推导出来，条目不会被过滤掉。
  const S2CODE = {
    "1501": "SST_8", "1502": "SST_13", "1503": "SST_14", "1504": "SST_12",
    "1505": "SST_15", "1506": "SST_6", "1507": "SST_25", "1508": "SST_7",
    "1509": "SST_16",
    "12053001": "SST_27", "12056001": "SST_33", "12052001": "SST_31",
    "12051002": "SST_39", "12053003": "SST_38", "12055002": "SST_28"
  };
  const fixCatalog = list => (Array.isArray(list) ? list : []).map(item => {
    if (!item || typeof item !== "object") return item;
    const s = String(item.s || "");
    let code = String(item.code || "").trim();
    if (!code) code = S2CODE[s] || "";
    const img = (String(item.img || "").trim() && String(item.img) !== "assets/placeholder.svg")
      ? item.img
      : (code.indexOf("SST_") === 0 ? "assets/catalog/" + code + ".jpg" : "assets/placeholder.svg");
    return Object.assign({}, item, { code: code || s, img: img });
  });
  const catalog = fixCatalog(rawCatalog).filter(item => item && item.name && item.code);
  const roles = catalog.filter(item => item.category !== "区服");
  const roleByCode = new Map(roles.map(item => [item.code, item]));
  const roleByS = new Map(roles.filter(item => item.s).map(item => [String(item.s), item]));
  const ONLY_DISTRICT = "亚服";

  const esc = v => String(v == null ? "" : v)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");

  const $ = id => document.getElementById(id);

  function kindLabel(item) {
    return item && item.category === "武器" ? "武器" : "角色";
  }

  function normalizeAccounts(list) {
    return (Array.isArray(list) ? list : []).map((item, index) => {
      const entries = item && Array.isArray(item.role_images) ? item.role_images : [];
      const mapped = entries.map(entry => {
        const sKey = String(entry.s || "");
        // 精简数据里 role_images 只存 s（角色ID），code/名字/图 都从 catalog 按 s 反查
        const known = roleByCode.get(String(entry.code || "")) || roleByS.get(sKey);
        const code = String(entry.code || (known ? known.code : ""));
        return {
          code: code,
          name: String(entry.name || (known ? known.name : "未命名条目")),
          img: String(entry.img || (known ? known.img : "assets/placeholder.svg")),
          level: String(entry.level || (known ? known.level : "")),
          count: Number(entry.count) > 1 ? Number(entry.count) : 1,
          copy: Number(entry.copy) || 0,
          dup: Boolean(entry.dup || (Number(entry.count) > 1 && !entry.copy)),
          s: sKey
        };
      });
      return {
        code: String(item && item.code != null ? item.code : "未编号-" + (index + 1)),
        machine: String(item && item.machine || "").trim(),
        district: ONLY_DISTRICT,
        text: String(item && item.text || ""),
        add_time: String(item && item.add_time || ""),
        update_time: String(item && item.update_time || ""),
        role_images: mapped,
        dup: Boolean(item && item.dup),
        expanded: false
      };
    });
  }

  let accounts = normalizeAccounts(raw.accounts);
  let rawUpdated = String(raw.updated || "");

  const state = {
    code: "",
    number: "",
    operator: "=",
    kind: "all",
    picked: [],
    order: [],
    page: 1,
    limit: 10,
    searched: false,
    applied: null,
    matched: [],
    toastTimer: 0
  };

  function toast(msg) {
    const box = $("toast");
    box.textContent = msg;
    box.hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => { box.hidden = true; }, 2200);
  }

  function selectedGroups() {
    const counts = new Map();
    state.picked.forEach(code => counts.set(code, (counts.get(code) || 0) + 1));
    return state.order.filter(code => counts.has(code)).map(code => {
      const role = roleByCode.get(code) || { code, name: code, img: "assets/placeholder.svg", level: "" };
      return { code, name: role.name, img: role.img, level: role.level, count: counts.get(code) };
    });
  }

  function buildTabs() {
    document.querySelectorAll("[data-kind]").forEach(btn => {
      btn.classList.toggle("on", btn.dataset.kind === state.kind);
    });
  }

  function buildRoles() {
    const visible = roles.filter(r => state.kind === "all" || kindLabel(r) === state.kind);
    $("roleGrid").innerHTML = visible.map(role => {
      const count = state.picked.filter(code => code === role.code).length;
      const kind = kindLabel(role);
      const title = role.name + "（" + kind + (role.level ? " · " + role.level : "") + "）；已选 " + count + " 个";
      return '<button type="button" class="tile' + (count ? " on" : "") + '" data-role="' + esc(role.code) +
        '" title="' + esc(title) + '" aria-pressed="' + (count > 0) + '">' +
        '<span class="kind">' + esc(kind) + "</span>" +
        (count ? '<span class="picked">×' + count + "</span>" : "") +
        '<img src="' + esc(role.img) + '" alt="' + esc(role.name) + '" loading="lazy">' +
        '<span class="name">' + esc(role.name) + "</span>" +
        '<span class="note">' + esc(role.level || kind) + "</span></button>";
    }).join("") || '<p class="hint">暂无条目</p>';
    buildTabs();
  }

  function buildSelected() {
    const groups = selectedGroups();
    $("pickedCount").textContent = state.picked.length;
    $("selectedList").innerHTML = groups.map(g =>
      '<div class="sel-item"><button type="button" class="sel-thumb" data-remove="' + esc(g.code) + '" title="移除一个要求">' +
      '<img src="' + esc(g.img) + '" alt="' + esc(g.name) + '">' +
      '<span class="cnt">数量: ' + g.count + "</span></button>" +
      '<button type="button" class="sel-x" data-remove="' + esc(g.code) + '" aria-label="移除' + esc(g.name) + '">×</button></div>'
    ).join("");
  }

  function normalizeNumber(text) {
    if (String(text).trim() === "") return null;
    const v = Number(text);
    return Number.isInteger(v) && v >= 0 ? v : NaN;
  }

  function accountRoleCount(account) {
    return account.role_images.length;
  }

  function snapshot() {
    return {
      code: state.code,
      number: state.number,
      operator: state.operator,
      picked: state.picked.slice(),
      order: state.order.slice()
    };
  }

  function matches(account, q) {
    const active = q || state;
    if (active.code && !account.code.toLowerCase().includes(active.code.trim().toLowerCase())) return false;
    const need = normalizeNumber(active.number);
    if (need !== null) {
      const n = accountRoleCount(account);
      if (active.operator === "=" ? n !== need : n < need) return false;
    }
    if (active.picked.length) {
      const owned = new Map();
      account.role_images.forEach(r => owned.set(r.code, (owned.get(r.code) || 0) + 1));
      const required = new Map();
      active.picked.forEach(c => required.set(c, (required.get(c) || 0) + 1));
      for (const [code, amount] of required) {
        if ((owned.get(code) || 0) < amount) return false;
      }
    }
    return true;
  }

  function applySearch(scroll) {
    state.searched = true;
    state.page = 1;
    state.applied = snapshot();
    state.matched = accounts.filter(a => matches(a, state.applied));
    renderResults();
    if (scroll && $("results")) $("results").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function renderAccount(account) {
    const need = new Map();
    (state.applied && state.applied.picked || []).forEach(c => need.set(c, (need.get(c) || 0) + 1));
    const seen = new Map();
    const cards = account.role_images.map(role => {
      const pos = (seen.get(role.code) || 0) + 1;
      seen.set(role.code, pos);
      const hit = pos <= (need.get(role.code) || 0);
      const dupBadge = (role.dup && role.copy === 1)
        ? '<span class="dup-mark">重复×' + role.count + "</span>" : "";
      const copyNote = role.dup ? "第" + role.copy + "/" + role.count + "份" : "";
      return '<div class="rcard' + (hit ? " matched" : "") + (role.dup ? " dup" : "") + '">' +
        dupBadge +
        '<div class="rthumb"><img src="' + esc(role.img) + '" alt="' + esc(role.name) + '" loading="lazy"></div>' +
        '<div class="rname">' + esc(role.name) + "</div>" +
        '<div class="rnote">' + esc([copyNote, role.level].filter(Boolean).join(" · ")) + "</div></div>";
    }).join("");
    return '<article class="card' + (account.dup ? " has-dup" : "") + '" data-code="' + esc(account.code) + '">' +
      '<div class="card-head"><div class="card-id">' +
      '<strong>' +
      (account.machine ? '<span class="machine-tag">' + esc(account.machine) + "</span>" : "") +
      '<span class="district">' + esc(account.district) + "</span>编号：" + esc(account.code) + "</strong>" +
      (account.dup ? '<span class="dup-tag">含重复</span>' : "") +
      '<span class="cnt">角色数量：' + accountRoleCount(account) + "</span></div>" +
      '<button type="button" class="copy" data-copy="' + esc(account.code) + '">复制编号</button></div>' +
      '<div class="card-roles" data-roles="' + esc(account.code) + '">' + cards + "</div>" +
      '<div class="card-foot">' + (account.text ? "其他：" + esc(account.text) + "　" : "") +
      "上传时间：" + esc(account.add_time || "未记录") +
      (account.update_time ? "　更新时间：" + esc(account.update_time) : "") + "</div></article>";
  }

  function renderResults() {
    $("resultCount").textContent = state.searched ? "共找到 " + state.matched.length + " 个账号" : "";
    const groups = selectedGroups();
    const bits = [];
    if (state.applied && state.applied.code) bits.push("编号包含“" + state.applied.code.trim() + "”");
    if (state.applied && state.applied.number !== "") bits.push("角色数量" + (state.applied.operator === "=" ? "等于 " : "不少于 ") + normalizeNumber(state.applied.number));
    if (groups.length) bits.push("需要：" + groups.map(g => g.name + (g.count > 1 ? " ×" + g.count : "")).join(" + "));
    $("resultSummary").textContent = state.searched ? (bits.length ? "当前条件：" + bits.join("；") : "当前显示全部 " + accounts.length + " 个账号") : "点选条目或输入条件后搜索";

    const body = $("resultsBody");
    if (!state.searched) {
      body.innerHTML = '<div class="empty">选择角色或武器后开始查找</div>';
      $("pagination").hidden = true;
      return;
    }
    if (!state.matched.length) {
      body.innerHTML = '<div class="empty">暂无符合条件的账号</div>';
      $("pagination").hidden = true;
      return;
    }
    const pages = state.limit === 0 ? 1 : Math.max(1, Math.ceil(state.matched.length / state.limit));
    state.page = Math.max(1, Math.min(state.page, pages));
    const rows = state.limit === 0 ? state.matched : state.matched.slice((state.page - 1) * state.limit, state.page * state.limit);
    body.innerHTML = rows.map(renderAccount).join("");
    renderPager(state.matched.length);
  }

  function renderPager(total) {
    const box = $("pagination");
    const pages = state.limit === 0 ? 1 : Math.max(1, Math.ceil(total / state.limit));
    const sizes = [[10, "10 条/页"], [20, "20 条/页"], [50, "50 条/页"], [0, "全部显示"]];
    box.innerHTML = '<button type="button" data-page="' + (state.page - 1) + '"' + (state.page === 1 ? " disabled" : "") + ">‹</button>" +
      '<span class="info">第 ' + state.page + " / " + pages + " 页</span>" +
      '<button type="button" data-page="' + (state.page + 1) + '"' + (state.page === pages ? " disabled" : "") + ">›</button>" +
      '<select id="pageSize">' + sizes.map(o => '<option value="' + o[0] + '"' + (o[0] === state.limit ? " selected" : "") + ">" + o[1] + "</option>").join("") + "</select>";
    box.hidden = false;
  }

  function toggleRole(code) {
    if (!roleByCode.has(code)) return;
    state.picked.push(code);
    if (!state.order.includes(code)) state.order.push(code);
    buildRoles();
    buildSelected();
    applySearch(false);
  }

  function removeRole(code) {
    const i = state.picked.indexOf(code);
    if (i < 0) return;
    state.picked.splice(i, 1);
    if (!state.picked.includes(code)) state.order = state.order.filter(c => c !== code);
    buildRoles();
    buildSelected();
    if (state.searched) applySearch(false);
  }

  function resetAll() {
    state.code = "";
    state.number = "";
    state.operator = "=";
    state.kind = "all";
    state.picked = [];
    state.order = [];
    $("codeInput").value = "";
    $("roleNumber").value = "";
    document.querySelectorAll("[data-op]").forEach(b => b.classList.toggle("on", b.dataset.op === "="));
    buildRoles();
    buildSelected();
    applySearch(false);
  }

  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      try { await navigator.clipboard.writeText(text); return true; } catch (e) {}
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (e) {}
    ta.remove();
    return ok;
  }

  function bind() {
    $("roleGrid").addEventListener("click", e => {
      const b = e.target.closest("[data-role]");
      if (b) toggleRole(b.dataset.role);
    });
    $("selectedList").addEventListener("click", e => {
      const b = e.target.closest("[data-remove]");
      if (b) removeRole(b.dataset.remove);
    });
    $("catalogTabs").addEventListener("click", e => {
      const b = e.target.closest("[data-kind]");
      if (!b) return;
      state.kind = b.dataset.kind;
      buildRoles();
    });
    $("clearSel").addEventListener("click", () => { state.picked = []; state.order = []; buildRoles(); buildSelected(); if (state.searched) applySearch(false); });
    $("resetBtn").addEventListener("click", resetAll);
    $("searchBtn").addEventListener("click", () => {
      const need = normalizeNumber($("roleNumber").value);
      if (Number.isNaN(need)) { toast("角色数量只能填非负整数"); return; }
      state.code = $("codeInput").value;
      state.number = $("roleNumber").value;
      applySearch(true);
    });
    document.querySelectorAll("[data-op]").forEach(b => b.addEventListener("click", () => {
      state.operator = b.dataset.op;
      document.querySelectorAll("[data-op]").forEach(x => x.classList.toggle("on", x === b));
      if (state.searched) applySearch(false);
    }));
    $("codeInput").addEventListener("keydown", e => { if (e.key === "Enter") $("searchBtn").click(); });
    $("roleNumber").addEventListener("keydown", e => { if (e.key === "Enter") $("searchBtn").click(); });
    $("resultsBody").addEventListener("click", async e => {
      const c = e.target.closest("[data-copy]");
      if (!c) return;
      const ok = await copyText(c.dataset.copy);
      if (ok) { c.textContent = "已复制"; c.classList.add("copied"); toast("编号 " + c.dataset.copy + " 已复制");
        setTimeout(() => { if (c.isConnected) { c.textContent = "复制编号"; c.classList.remove("copied"); } }, 1800);
      } else toast("复制失败，请手动复制：" + c.dataset.copy);
    });
    $("pagination").addEventListener("click", e => {
      const b = e.target.closest("[data-page]");
      if (!b || b.disabled) return;
      state.page = Number(b.dataset.page);
      renderResults();
    });
    $("pagination").addEventListener("change", e => {
      if (e.target.id !== "pageSize") return;
      state.limit = Number(e.target.value) || 0;
      state.page = 1;
      renderResults();
    });
  }

  function init() {
    const tn = $("totalNumber");
    if (tn) tn.textContent = accounts.length;
    const ut = $("updatedTime");
    if (ut) ut.textContent = rawUpdated ? "更新于 " + rawUpdated : "";
    buildRoles();
    buildSelected();
    bind();
    applySearch(false);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
