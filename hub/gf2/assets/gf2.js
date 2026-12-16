(function () {
  "use strict";
  const raw = window.SSR_DATA || {};
  const $ = id => document.getElementById(id);
  const esc = v => String(v == null ? "" : v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  const STORE = "gf2-unified-state-v1";

  let accounts = [], roleMap = new Map(), roles = [], machines = [];
  let rawUpdated = String(raw.updated || "");
  let popupRole = null;
  let popupLimit = 20;
  let popupReturnFocus = null;

  function normalizeAccounts(list) {
    return (Array.isArray(list) ? list : []).map((a, i) => ({
      account: String(a.account || "未编号-" + (i + 1)),
      machine: String(a.machine || ""),
      time: String(a.time || ""),
      openid: String(a.openid || ""),
      seg: a.seg,
      resources: a.resources || {},
      chars: (Array.isArray(a.chars) ? a.chars : []).map(c => ({
        name: String(c.name || "未命名角色"),
        avatar: String(c.avatar || ""),
        rarity: String(c.rarity || "SSR"),
        cone: Number.isInteger(c.cone) && c.cone > 0 ? c.cone : 0
      }))
    }));
  }

  function rebuildCatalog() {
    roles = [];
    roleMap = new Map();
    accounts.forEach(a => a.chars.forEach(c => {
      if (!roleMap.has(c.name)) {
        roleMap.set(c.name, { name: c.name, avatar: c.avatar, rarity: c.rarity, count: 0 });
        roles.push(roleMap.get(c.name));
      } else if (!roleMap.get(c.name).avatar && c.avatar) {
        roleMap.get(c.name).avatar = c.avatar;
      }
      roleMap.get(c.name).count++;
    }));
    roles.sort((a, b) => b.count - a.count || a.name.localeCompare(b.name, "zh-CN"));
    machines = Array.from(new Set(accounts.map(a => a.machine).filter(Boolean))).sort();
  }

  let state = {
    q: "", need: "", op: "=", machine: "", picked: [], order: [], page: 1, limit: 20,
    applied: null, matched: [], toastTimer: 0
  };

  function selectedGroups(list = state.picked, order = state.order) {
    const counts = new Map();
    list.forEach(name => counts.set(name, (counts.get(name) || 0) + 1));
    return order.filter(name => counts.has(name)).map(name => {
      const r = roleMap.get(name) || { name, avatar: "", rarity: "SSR" };
      return { name, avatar: r.avatar, count: counts.get(name) };
    });
  }

  function buildMachines() {
    const select = $("machine");
    select.innerHTML = '<option value="">全部</option>' + machines.map(m => `<option value="${esc(m)}">${esc(m)}</option>`).join("");
    select.value = machines.includes(state.machine) ? state.machine : "";
  }

  function buildRoles() {
    $("roles").innerHTML = roles.map(r => {
      const n = state.picked.filter(name => name === r.name).length;
      return `<button type="button" class="role${n ? " on" : ""}" data-role="${esc(r.name)}" title="${esc(r.name)} · 已要求 ${n} 次；点击可累加">
        ${n ? `<span class="qty-badge">×${n}</span>` : ""}
        <img src="${esc(r.avatar)}" alt="${esc(r.name)}" loading="lazy">
        <span class="rarity">${esc(r.rarity)}</span><span class="name">${esc(r.name)}</span></button>`;
    }).join("");
    $("picked").textContent = `已选 ${state.picked.length} 个`;
    $("clearRoles").hidden = state.picked.length === 0;
    $("selected").innerHTML = selectedGroups().map(g =>
      `<button type="button" data-remove="${esc(g.name)}" title="点击移除一个要求"><img src="${esc(g.avatar)}" alt="${esc(g.name)}"><span class="n">${esc(g.name)}</span><span class="qty">×${g.count}</span><span class="x">×</span></button>`
    ).join("");
  }

  function matches(a, q) {
    if (q.q && !a.account.toLowerCase().includes(q.q.toLowerCase())) return false;
    if (q.machine && a.machine !== q.machine) return false;
    if (q.need !== "") {
      const n = Number(q.need);
      if (q.op === "=" ? a.chars.length !== n : a.chars.length < n) return false;
    }
    const counts = new Map();
    (q.picked || []).forEach(name => counts.set(name, (counts.get(name) || 0) + 1));
    for (const [name, need] of counts) {
      const role = a.chars.find(c => c.name === name);
      if (!role) return false;
      if (need >= 2 && role.cone < need - 1) return false;
    }
    return true;
  }

  function snapshot() {
    return { q: state.q, need: state.need, op: state.op, machine: state.machine, picked: state.picked.slice(), order: state.order.slice() };
  }

  function save() {
    try { sessionStorage.setItem(STORE, JSON.stringify({ ...state, toastTimer: 0 })); } catch (e) {}
  }

  function restore() {
    try {
      const s = JSON.parse(sessionStorage.getItem(STORE) || "null");
      if (!s || typeof s !== "object") return false;
      state.q = typeof s.q === "string" ? s.q : "";
      state.need = typeof s.need === "string" ? s.need : "";
      state.op = s.op === ">=" ? ">=" : "=";
      state.machine = machines.includes(s.machine) ? s.machine : "";
      state.picked = Array.isArray(s.picked) ? s.picked.filter(name => roleMap.has(name)) : [];
      state.order = Array.isArray(s.order) ? s.order.filter(name => state.picked.includes(name)) : Array.from(new Set(state.picked));
      state.picked.forEach(name => { if (!state.order.includes(name)) state.order.push(name); });
      state.page = Number.isInteger(s.page) && s.page > 0 ? s.page : 1;
      state.limit = [10, 20, 50, 100, 0].includes(s.limit) ? s.limit : 20;
      state.applied = s.applied && typeof s.applied === "object" ? s.applied : null;
      return true;
    } catch (e) { return false; }
  }

  function summary(q = state.applied) {
    if (!q) return "点击“搜索账号”开始筛选";
    const bits = [];
    if (q.q) bits.push(`编号包含“${q.q}”`);
    if (q.need !== "") bits.push(`角色数量${q.op === "=" ? "等于" : "不少于"} ${q.need}`);
    if (q.machine) bits.push(`机器号 ${q.machine}`);
    const groups = selectedGroups(q.picked, q.order);
    if (groups.length) bits.push("角色：" + groups.map(g => g.name + (g.count > 1 ? ` 要求 ${g.count} 次（锥数 ≥ ${g.count - 1}）` : "")).join("、"));
    return bits.length ? "当前条件：" + bits.join("；") : `当前显示全部 ${accounts.length} 个账号`;
  }

  function toast(msg) {
    const el = $("toast"); el.textContent = msg; el.hidden = false;
    clearTimeout(state.toastTimer); state.toastTimer = setTimeout(() => { el.hidden = true; }, 2200);
  }

  function accountHtml(a) {
    const meta = [];
    if (a.time) meta.push("时间：" + a.time);
    if (a.seg !== undefined && a.seg !== null) meta.push("片段：" + a.seg);
    const res = Object.entries(a.resources || {});
    if (res.length) meta.push("资源：" + res.map(([k, v]) => `${k} ${v}`).join(" · "));
    const selectedNames = new Set((state.applied && state.applied.picked) || []);
    return `<article class="account-card" data-code="${esc(a.account)}"><div class="account-head"><div class="account-id"><b>${a.machine ? `<span class="machine-tag">${esc(a.machine)}</span>` : ""}${esc(a.account)}</b><small>稀有角色 ${a.chars.length} 个</small></div><div class="account-actions"><button type="button" class="copy" data-copy="${esc(a.account)}">复制编号</button></div></div><div class="account-body"><div class="account-roles">${a.chars.map(c => `<div class="role-chip${selectedNames.has(c.name) ? " matched" : ""}"><img src="${esc(c.avatar)}" alt="${esc(c.name)}"><span class="cn">${esc(c.name)}</span>${c.cone ? `<span class="cone">${c.cone}锥</span>` : ""}</div>`).join("")}</div><div class="meta">${meta.map(esc).join(" ")}</div></div></article>`;
  }

  function renderPager(total) {
    const box = $("pager");
    if (!state.applied || total === 0) { box.hidden = true; box.innerHTML = ""; return; }
    const pages = state.limit === 0 ? 1 : Math.max(1, Math.ceil(total / state.limit));
    state.page = Math.max(1, Math.min(state.page, pages));
    const sizes = [[10,"10/页"],[20,"20/页"],[50,"50/页"],[0,"全部"]];
    const size = `<select id="size" aria-label="每页数量">${sizes.map(([v,t])=>`<option value="${v}"${v===state.limit?" selected":""}>${t}</option>`).join("")}</select>`;
    box.innerHTML = `<button type="button" data-page="${state.page-1}"${state.page===1?" disabled":""}>‹</button><button type="button" class="on">${state.page}</button><button type="button" data-page="${state.page+1}"${state.page===pages?" disabled":""}>›</button><span class="info">第 ${state.page} / ${pages} 页 · 共 ${total} 个</span>${size}`;
    box.hidden = false;
  }

  function render() {
    const q = state.applied;
    const list = state.matched;
    $("accountTotal").textContent = accounts.length;
    $("updated").textContent = rawUpdated ? "更新于 " + rawUpdated : "本地数据";
    $("count").textContent = q ? `共找到 ${list.length} 个账号` : "";
    $("current").textContent = summary(q);
    if (!q) { $("results").innerHTML = `<div class="empty"><b>选择条件后开始查找</b>可以按稀有角色、角色数量和机器号筛选。</div>`; renderPager(0); if (popupRole) renderRolePopup(); return; }
    if (!list.length) { $("results").innerHTML = `<div class="empty"><b>暂无符合条件的账号</b>试试减少角色要求、放宽数量条件或清空筛选。</div>`; renderPager(0); if (popupRole) renderRolePopup(); return; }
    const pages = state.limit === 0 ? 1 : Math.max(1, Math.ceil(list.length / state.limit));
    state.page = Math.max(1, Math.min(state.page, pages));
    const rows = state.limit === 0 ? list : list.slice((state.page - 1) * state.limit, state.page * state.limit);
    $("results").innerHTML = rows.map(accountHtml).join("");
    renderPager(list.length);
    if (popupRole) renderRolePopup();
  }

  function applySearch() {
    const need = $("need").value.trim();
    if (need !== "" && !(Number.isInteger(Number(need)) && Number(need) >= 0)) { toast("角色数量只能填写非负整数"); $("need").focus(); return; }
    state.q = $("q").value;
    state.need = need;
    state.machine = $("machine").value;
    state.applied = snapshot();
    state.matched = accounts.filter(a => matches(a, state.applied));
    state.page = 1;
    render(); if (popupRole) renderRolePopup(); save();
  }

  function resetAll() {
    closeRolePopup();
    state.q = ""; state.need = ""; state.op = "="; state.machine = ""; state.picked = []; state.order = [];
    $("q").value = ""; $("need").value = ""; $("machine").value = "";
    document.querySelectorAll("[data-op]").forEach(b => b.classList.toggle("on", b.dataset.op === "="));
    state.applied = snapshot(); state.matched = accounts.slice(); state.page = 1; buildRoles(); render(); save();
  }

  function toggleRole(name, showResults = true) {
    if (!roleMap.has(name)) return;
    state.picked.push(name);
    if (!state.order.includes(name)) state.order.push(name);
    buildRoles();
    if (showResults) {
      state.q = $("q").value;
      state.need = $("need").value.trim();
      state.machine = $("machine").value;
      state.applied = snapshot();
      state.matched = accounts.filter(a => matches(a, state.applied));
      state.page = 1;
      render();
      openRolePopup(name);
    }
    save();
  }

  function popupHtml() {
    if (!popupRole || !state.applied) return "";
    const required = state.picked.filter(name => name === popupRole).length;
    $("rolePopupTitle").textContent = popupRole + " · 角色筛选";
    $("rolePopupNote").textContent = "当前匹配 " + state.matched.length + " 个账号" +
      (required > 1 ? "；已要求 " + required + " 次（锥数 ≥ " + (required - 1) + "）" : "；点选一次表示拥有该角色");
    if (!state.matched.length) {
      return '<div class="popup-empty">暂无符合条件的账号。<br>可以再点一次累加要求，或移除该角色后重新筛选。</div>';
    }
    // 仅生成前 20 个账号卡片，大量匹配时由按钮追加，避免一次渲染数百条记录。
    const visible = state.matched.slice(0, popupLimit);
    return visible.map(a => {
      return '<article class="popup-account"><div class="popup-account-head"><b>' +
        (a.machine ? '<span class="machine-tag">' + esc(a.machine) + "</span>" : "") + esc(a.account) +
        "</b><span>稀有角色 " + a.chars.length + " 个</span></div>" +
        '<div class="account-roles">' + a.chars.map(c =>
          '<div class="role-chip' + (c.name === popupRole ? " matched" : "") + '"><img src="' + esc(c.avatar) + '" alt="' + esc(c.name) + '" loading="lazy"><span class="cn">' + esc(c.name) + '</span>' + (c.cone ? '<span class="cone">' + c.cone + '锥</span>' : "") + "</div>"
        ).join("") + "</div></article>";
    }).join("") + (state.matched.length > visible.length
      ? '<button type="button" class="popup-more" id="rolePopupMore">继续显示更多账号（已显示 ' + visible.length + ' / ' + state.matched.length + '）</button>'
      : "");
  }

  function showMoreRolePopup() {
    if (!popupRole) return;
    popupLimit += 20;
    renderRolePopup();
    const more = $("rolePopupMore");
    if (more && more.scrollIntoView) more.scrollIntoView({ block: "nearest" });
  }

  function renderRolePopup() {
    const popup = $("rolePopup");
    if (popup.hidden || !popupRole) return;
    $("rolePopupBody").innerHTML = popupHtml();
  }

  function openRolePopup(name) {
    if (!roleMap.has(name)) return;
    const popup = $("rolePopup");
    if (popup.hidden) popupReturnFocus = document.activeElement;
    popupRole = name;
    popupLimit = 20;
    popup.hidden = false;
    renderRolePopup();
    document.body.style.overflow = "hidden";
    $("rolePopupClose").focus();
  }

  function closeRolePopup() {
    const popup = $("rolePopup");
    if (popup.hidden) return;
    popup.hidden = true;
    popupRole = null;
    document.body.style.overflow = "";
    if (popupReturnFocus && popupReturnFocus.isConnected) popupReturnFocus.focus();
    popupReturnFocus = null;
  }

  function removeRole(name) {
    const i = state.picked.indexOf(name); if (i < 0) return;
    state.picked.splice(i, 1);
    if (!state.picked.includes(name)) state.order = state.order.filter(x => x !== name);
    buildRoles(); save();
  }

  function syncRoleFilter() {
    if (!state.applied) return;
    state.applied = { ...state.applied, picked: state.picked.slice(), order: state.order.slice() };
    state.matched = accounts.filter(a => matches(a, state.applied));
    state.page = 1;
    render();
    if (popupRole) renderRolePopup();
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text).then(() => true).catch(() => fallbackCopy(text));
    return Promise.resolve(fallbackCopy(text));
  }

  function fallbackCopy(text) {
    const t = document.createElement("textarea"); t.value = text; t.setAttribute("readonly", ""); t.style.position = "fixed"; t.style.opacity = "0";
    document.body.appendChild(t); t.select(); let ok = false;
    try { ok = document.execCommand("copy"); } catch (e) {}
    t.remove(); return ok;
  }

  function dataSignature(list) {
    return JSON.stringify(list.map(a => [a.account, a.machine, a.time, a.openid, a.seg, a.resources,
      a.chars.map(c => [c.name, c.avatar, c.rarity, c.cone])]));
  }

  function refreshData() {
    if (document.hidden || typeof fetch !== "function") return;
    fetch("data.js?t=" + Date.now(), { cache: "no-store" })
      .then(r => r.ok ? r.text() : Promise.reject(new Error("HTTP " + r.status)))
      .then(text => {
        const fn = new Function("window", "var SSR_DATA;" + text + "; return window.SSR_DATA;");
        const holder = {}; const next = fn(holder);
        if (!next || !Array.isArray(next.accounts)) return;
        const nextAccounts = normalizeAccounts(next.accounts);
        const nextUpdated = String(next.updated || "");
        if (dataSignature(nextAccounts) === dataSignature(accounts) && rawUpdated === nextUpdated) return;
        accounts = nextAccounts; rawUpdated = nextUpdated; rebuildCatalog(); buildMachines();
        state.machine = machines.includes(state.machine) ? state.machine : "";
        state.picked = state.picked.filter(name => roleMap.has(name));
        state.order = state.order.filter(name => state.picked.includes(name));
        if (state.applied) {
          state.applied = { ...state.applied, machine: machines.includes(state.applied.machine) ? state.applied.machine : "",
            picked: (state.applied.picked || []).filter(name => roleMap.has(name)),
            order: (state.applied.order || []).filter(name => roleMap.has(name)) };
          state.matched = accounts.filter(a => matches(a, state.applied));
        }
        buildRoles();
        if (popupRole && !roleMap.has(popupRole)) closeRolePopup();
        render();
      })
      .catch(() => {});
  }

  function bind() {
    $("roles").addEventListener("click", e => {
      const b = e.target.closest("[data-role]");
      if (!b) return;
      toggleRole(b.dataset.role, true);
    });
    $("selected").addEventListener("click", e => {
      const b = e.target.closest("[data-remove]");
      if (!b) return;
      removeRole(b.dataset.remove);
      syncRoleFilter();
      save();
    });
    document.querySelectorAll("[data-op]").forEach(b => b.addEventListener("click", () => {
      state.op = b.dataset.op;
      document.querySelectorAll("[data-op]").forEach(x => x.classList.toggle("on", x === b));
    }));
    $("search").addEventListener("click", applySearch);
    $("reset").addEventListener("click", resetAll);
    $("clearRoles").addEventListener("click", () => { state.picked = []; state.order = []; buildRoles(); syncRoleFilter(); save(); });
    $("q").addEventListener("keydown", e => { if (e.key === "Enter") applySearch(); });
    $("need").addEventListener("keydown", e => { if (e.key === "Enter") applySearch(); });
    $("machine").addEventListener("change", save);
    $("results").addEventListener("click", e => {
      const b = e.target.closest("[data-copy]"); if (!b) return;
      copyText(b.dataset.copy).then(ok => {
        if (!ok) { toast("复制失败，请手动复制"); return; }
        b.textContent = "已复制"; b.classList.add("done"); toast("编号 " + b.dataset.copy + " 已复制");
        setTimeout(() => { if (b.isConnected) { b.textContent = "复制编号"; b.classList.remove("done"); } }, 1800);
      });
    });
    $("pager").addEventListener("click", e => { const b = e.target.closest("[data-page]"); if (!b || b.disabled) return; state.page = Number(b.dataset.page); render(); renderRolePopup(); save(); });
    $("pager").addEventListener("change", e => { if (e.target.id !== "size") return; state.limit = Number(e.target.value); state.page = 1; render(); renderRolePopup(); save(); });
    $("rolePopupBody").addEventListener("click", e => {
      if (e.target.closest("#rolePopupMore")) showMoreRolePopup();
    });
    $("rolePopupClose").addEventListener("click", closeRolePopup);
    $("rolePopup").addEventListener("click", e => { if (e.target === $("rolePopup")) closeRolePopup(); });
    $("rolePopup").addEventListener("error", e => { if (e.target && e.target.tagName === "IMG") { e.target.style.display = "none"; } }, true);
    document.addEventListener("keydown", e => { if (e.key === "Escape") closeRolePopup(); });
  }

  function init() {
    accounts = normalizeAccounts(raw.accounts); rebuildCatalog();
    buildMachines();
    const restored = restore();
    $("q").value = state.q; $("need").value = state.need; $("machine").value = state.machine;
    document.querySelectorAll("[data-op]").forEach(b => b.classList.toggle("on", b.dataset.op === state.op));
    buildRoles();
    if (!restored) { state.applied = snapshot(); state.matched = accounts.slice(); }
    else if (state.applied) state.matched = accounts.filter(a => matches(a, state.applied));
    render(); bind();
    if (!restored) save();
    setInterval(refreshData, 30000);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
