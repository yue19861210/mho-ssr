(function () {
  "use strict";

  const raw = window.SILVER_DATA || {};
  const rawCatalog = Array.isArray(raw.catalog) ? raw.catalog : [];
  const catalog = rawCatalog.filter(item => item && item.code && item.name);
  const regions = catalog.filter(item => item.category === "区服");
  const roles = catalog.filter(item => item.category !== "区服");
  const roleByCode = new Map(roles.map(item => [item.code, item]));

  function normalizeAccounts(list) {
    return (Array.isArray(list) ? list : []).map((item, index) => {
      const code = String(item && item.code != null ? item.code : "未编号-" + (index + 1));
      const entries = item && Array.isArray(item.role_images) ? item.role_images : [];
      const mapped = entries.map(entry => {
        const known = roleByCode.get(String(entry.code || ""));
        return {
          code: String(entry.code || ""),
          name: String(entry.name || (known ? known.name : "未命名条目")),
          img: String(entry.img || (known ? known.img : "assets/placeholder.svg")),
          level: String(entry.level || (known ? known.level : "")),
          element: String(entry.element || "")
        };
      });
      return Object.assign({}, item, { code, role_images: mapped, expanded: false });
    });
  }

  let accounts = normalizeAccounts(raw.accounts);
  let rawUpdated = String(raw.updated || "");
  const THEMES = {
    "default": { name: "默认", colors: "linear-gradient(135deg,#667eea,#764ba2)" },
    "dark": { name: "深色", colors: "linear-gradient(135deg,#1a1a2e,#16213e)" },
    "blue": { name: "蓝色", colors: "linear-gradient(135deg,#2196f3,#1976d2)" },
    "green": { name: "绿色", colors: "linear-gradient(135deg,#4caf50,#388e3c)" },
    "purple": { name: "紫色", colors: "linear-gradient(135deg,#9c27b0,#7b1fa2)" },
    "pink": { name: "粉色", colors: "linear-gradient(135deg,#e91e63,#c2185b)" },
    "orange": { name: "橙色", colors: "linear-gradient(135deg,#ff9800,#f57c00)" }
  };
  const STORAGE_KEY = "silver-city-state-v1";

  const state = {
    code: "",
    number: "",
    operator: "=",
    dedupe: false,
    regionMode: "single",
    selectedDistricts: [],
    selectedRoles: [],
    roleOrder: [],
    page: 1,
    limit: 10,
    searched: false,
    matched: [],
    applied: null,
    theme: "default",
    toastTimer: null
  };

  const $ = id => document.getElementById(id);
  const esc = value => String(value == null ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");

  function safeAssetUrl(value) {
    const url = String(value || "").trim().replace(/\\/g, "/");
    if (/^(assets\/|\.\/)/.test(url) && !url.includes("..")) return url;
    if (/^\/?[A-Za-z0-9._-]+\.(png|jpe?g|webp|gif|svg)$/i.test(url)) return url;
    if (/^data:image\/(png|jpe?g|webp|gif|svg\+xml);/i.test(url)) return url;
    if (/^https?:\/\//i.test(url)) return url;
    return "assets/placeholder.svg";
  }

  function imageError(event) {
    const image = event.currentTarget;
    if (!image || image.dataset.fallbackApplied === "1") return;
    image.dataset.fallbackApplied = "1";
    image.src = "assets/placeholder.svg";
  }

  function toast(message) {
    const box = $("toast");
    box.textContent = message;
    box.hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => { box.hidden = true; }, 2200);
  }

  function selectedRoleGroups(selection = state.selectedRoles, order = state.roleOrder) {
    const counts = new Map();
    (selection || []).forEach(code => counts.set(code, (counts.get(code) || 0) + 1));
    return (order || []).filter(code => counts.has(code)).map(code => {
      const role = roleByCode.get(code) || { code, name: code, img: "assets/placeholder.svg" };
      return { code, name: role.name, img: role.img, count: counts.get(code) };
    });
  }

  function buildThemes() {
    $("themeOptions").innerHTML = Object.keys(THEMES).map(key =>
      '<button type="button" class="theme-option' + (key === state.theme ? " on" : "") +
      '" data-theme="' + key + '" aria-pressed="' + (key === state.theme ? "true" : "false") + '">' +
      '<span class="theme-swatch" style="background:' + THEMES[key].colors + '"></span>' +
      '<span>' + THEMES[key].name + "</span></button>"
    ).join("");
  }

  function applyTheme(key) {
    state.theme = Object.prototype.hasOwnProperty.call(THEMES, key) ? key : "default";
    document.documentElement.setAttribute("data-theme", state.theme);
    try { localStorage.setItem("silver-city-theme", state.theme); } catch (error) {}
    buildThemes();
  }

  function buildRegions() {
    $("regionButtons").innerHTML = regions.map(region => {
      const selected = state.selectedDistricts.includes(region.name);
      return '<button type="button" class="region-btn' + (selected ? " on" : "") +
        '" data-region="' + esc(region.name) + '" aria-pressed="' + selected + '">' +
        esc(region.name) + "</button>";
    }).join("") || '<span class="hint">暂无区服资料</span>';
    document.querySelectorAll("[data-region-mode]").forEach(button => {
      const active = button.dataset.regionMode === state.regionMode;
      button.classList.toggle("on", active);
      button.setAttribute("aria-pressed", String(active));
    });
  }

  function toggleRegion(name) {
    if (state.regionMode === "single") {
      state.selectedDistricts = state.selectedDistricts[0] === name ? [] : [name];
    } else {
      const index = state.selectedDistricts.indexOf(name);
      if (index >= 0) state.selectedDistricts.splice(index, 1);
      else state.selectedDistricts.push(name);
    }
    buildRegions();
  }

  function setRegionMode(mode) {
    if (mode !== "single" && mode !== "multiple") return;
    state.regionMode = mode;
    if (mode === "single" && state.selectedDistricts.length > 1) {
      state.selectedDistricts = [state.selectedDistricts[0]];
    }
    buildRegions();
  }

  function buildRoles() {
    $("roleGrid").innerHTML = roles.map(role => {
      const count = state.selectedRoles.filter(code => code === role.code).length;
      const title = role.name + (role.level ? "（" + role.level + "）" : "") +
        "；已要求 " + count + " 个，点击可继续累加";
      return '<button type="button" class="role-tile' + (count ? " on" : "") + '" data-role="' + esc(role.code) +
        '" title="' + esc(title) + '" aria-label="' + esc(title) + '">' +
        (count ? '<span class="role-picked">×' + count + "</span>" : "") +
        '<img src="' + esc(safeAssetUrl(role.img)) + '" alt="' + esc(role.name) + '" loading="lazy">' +
        '<span class="role-name">' + esc(role.name) + "</span>" +
        '<span class="role-note">' + esc(role.level || "角色") + "</span></button>";
    }).join("") || '<p class="hint">暂无角色资料</p>';
    $("roleGrid").querySelectorAll("img").forEach(img => img.addEventListener("error", imageError));
  }

  function buildSelected() {
    const groups = selectedRoleGroups();
    $("pickedCount").textContent = state.selectedRoles.length;
    $("selectedList").innerHTML = groups.map(group =>
      '<div class="selected-item"><button type="button" class="thumb-remove" data-remove="' + esc(group.code) +
      '" aria-label="移除一个要求的' + esc(group.name) + '" title="点击移除一个要求">' +
      '<img class="mini-img" src="' + esc(safeAssetUrl(group.img)) + '" alt="' + esc(group.name) + '" data-preview="' + esc(group.code) + '" loading="lazy">' +
      '<span class="badge">数量: ' + group.count + "</span></button>" +
      '<button type="button" class="x" data-remove="' + esc(group.code) + '" aria-label="移除一个' + esc(group.name) + '">×</button></div>'
    ).join("");
    $("selectedList").querySelectorAll("img").forEach(img => img.addEventListener("error", imageError));
    $("selectedActions").hidden = groups.length === 0;
  }

  function toggleRole(code) {
    if (!roleByCode.has(code)) return;
    state.selectedRoles.push(code);
    if (!state.roleOrder.includes(code)) state.roleOrder.push(code);
    buildRoles();
    buildSelected();
  }

  function removeRole(code) {
    const index = state.selectedRoles.indexOf(code);
    if (index < 0) return;
    state.selectedRoles.splice(index, 1);
    if (!state.selectedRoles.includes(code)) state.roleOrder = state.roleOrder.filter(entry => entry !== code);
    buildRoles();
    buildSelected();
  }

  function clearRoles() {
    state.selectedRoles = [];
    state.roleOrder = [];
    buildRoles();
    buildSelected();
  }

  function resetFilters() {
    state.code = "";
    state.number = "";
    state.operator = "=";
    state.dedupe = false;
    state.regionMode = "single";
    state.selectedDistricts = [];
    clearRoles();
    $("codeInput").value = "";
    $("roleNumber").value = "";
    $("dedupeInput").checked = false;
    document.querySelectorAll("[data-operator]").forEach(button => {
      const active = button.dataset.operator === "=";
      button.classList.toggle("on", active);
      button.setAttribute("aria-pressed", String(active));
    });
    buildRegions();
  }

  function normalizeNumber(text) {
    if (String(text).trim() === "") return null;
    const value = Number(text);
    return Number.isInteger(value) && value >= 0 ? value : NaN;
  }

  function accountRoleCount(account, dedupe) {
    return dedupe
      ? new Set(account.role_images.map(role => role.code || role.name)).size
      : account.role_images.length;
  }

  function matches(account, query) {
    const active = query || state;
    if (active.code && !account.code.toLowerCase().includes(active.code.trim().toLowerCase())) return false;
    if (active.selectedDistricts.length && !active.selectedDistricts.includes(String(account.district || ""))) return false;
    const need = normalizeNumber(active.number);
    if (need !== null) {
      const count = accountRoleCount(account, active.dedupe);
      if (active.operator === "=" ? count !== need : count < need) return false;
    }
    if (active.selectedRoles.length) {
      const owned = new Map();
      account.role_images.forEach(role => owned.set(role.code, (owned.get(role.code) || 0) + 1));
      const required = new Map();
      active.selectedRoles.forEach(code => required.set(code, (required.get(code) || 0) + 1));
      for (const [code, amount] of required.entries()) {
        if ((owned.get(code) || 0) < amount) return false;
      }
    }
    return true;
  }

  function snapshotQuery() {
    return {
      code: state.code,
      number: state.number,
      operator: state.operator,
      dedupe: state.dedupe,
      selectedDistricts: state.selectedDistricts.slice(),
      selectedRoles: state.selectedRoles.slice(),
      roleOrder: state.roleOrder.slice()
    };
  }

  function querySummary(query) {
    const active = query || state.applied;
    if (!active) return "";
    const empty = !active.code && !active.number && !active.selectedDistricts.length && !active.selectedRoles.length;
    if (empty) return accounts.length ? "当前显示全部 " + accounts.length + " 个账号" : "当前没有账号数据";
    const pieces = [];
    if (active.code) pieces.push("编号包含“" + active.code.trim() + "”");
    if (active.number !== "") pieces.push("角色数量" + (active.operator === "=" ? "等于 " : "不少于 ") + normalizeNumber(active.number));
    if (active.selectedDistricts.length) pieces.push("区服：" + active.selectedDistricts.join(" / "));
    const groups = selectedRoleGroups(active.selectedRoles, active.roleOrder);
    if (groups.length) pieces.push("需要：" + groups.map(group => group.name + (group.count > 1 ? " ×" + group.count : "")).join(" + "));
    return "当前查询条件：" + pieces.join("；");
  }

  function showNoAccounts() {
    $("resultsBody").innerHTML = '<div class="empty-box"><div class="glyph">□</div><h3>当前没有账号数据</h3><p>请在 data.js 中填写自己的库存后重新打开页面。</p></div>';
    $("pagination").hidden = true;
    $("pagination").innerHTML = "";
    $("resultCount").textContent = "共找到 0 个账号";
    $("resultSummary").textContent = "";
  }

  function startSearch() {
    const need = normalizeNumber($("roleNumber").value);
    if (Number.isNaN(need)) {
      toast("角色数量只能填写非负整数");
      $("roleNumber").focus();
      return;
    }
    state.code = $("codeInput").value;
    state.number = $("roleNumber").value;
    state.searched = true;
    state.page = 1;
    state.applied = snapshotQuery();
    state.matched = accounts.filter(account => matches(account, state.applied));
    renderResults();
    saveState();
    const results = $("results");
    if (results && results.scrollIntoView) results.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function highlightCounts(account, query) {
    const need = new Map();
    ((query && query.selectedRoles) || []).forEach(code => need.set(code, (need.get(code) || 0) + 1));
    const seen = new Map();
    return account.role_images.map(role => {
      const position = (seen.get(role.code) || 0) + 1;
      seen.set(role.code, position);
      return position <= (need.get(role.code) || 0);
    });
  }

  function renderAccount(account) {
    const highlights = highlightCounts(account, state.applied);
    const allRoles = account.role_images.map((role, index) => {
      const meta = [role.level, role.element].filter(Boolean).join(" · ");
      return '<div class="account-role-card' + (highlights[index] ? " matched" : "") + '">' +
        (highlights[index] ? '<span class="unit-mark">命中</span>' : "") +
        '<button type="button" class="thumb" data-preview-img="' + esc(safeAssetUrl(role.img)) + '" data-preview-name="' + esc(role.name) +
        '" data-preview-meta="' + esc(meta) + '" aria-label="查看' + esc(role.name) + '大图">' +
        '<img src="' + esc(safeAssetUrl(role.img)) + '" alt="' + esc(role.name) + '" loading="lazy"></button>' +
        '<div class="role-caption">' + esc(role.name) + "</div>" +
        '<div class="role-note">' + esc(meta) + "</div></div>";
    }).join("");
    const count = accountRoleCount(account, Boolean(state.applied && state.applied.dedupe));
    const imageUrl = /^https?:\/\//i.test(String(account.user_imgurl || "")) ? String(account.user_imgurl) : "";
    const times = "上传时间：" + esc(account.add_time || "未记录") +
      (account.update_time ? "　更新时间：" + esc(account.update_time) : "");
    return '<article class="account-card" data-code="' + esc(account.code) + '">' +
      '<div class="account-head"><div class="account-id">' +
      '<strong><span class="account-district">' + esc(account.district || "未分区") + "</span>编号：" + esc(account.code) + "</strong>" +
      "<span>角色数量：" + count + (state.applied && state.applied.dedupe ? "（去重）" : "（条目）") + "</span></div>" +
      '<div class="account-btns"><button type="button" class="small-btn" data-copy="' + esc(account.code) + '">复制编号</button>' +
      (imageUrl ? '<button type="button" class="small-btn" data-account-image="' + esc(imageUrl) + '">查看账号图片</button>' : "") +
      "</div></div>" +
      (allRoles ? '<div class="account-role-wrap"><div class="account-role-scroll' + (account.expanded ? "" : " collapsed") +
        '" data-scroll="' + esc(account.code) + '">' + allRoles + "</div>" +
        '<div class="expand-row" data-expand-row hidden><button type="button" class="text-btn" data-expand="' + esc(account.code) + '">' +
        (account.expanded ? "收起角色" : "展开全部角色") + "</button></div></div>"
        : '<p class="hint" style="margin:14px 0 2px">该账号暂无角色资料</p>') +
      '<div class="role-note" style="margin-top:13px">' +
      (account.text ? "其他：" + esc(account.text) + "　" : "") + times + "</div></article>";
  }

  function renderPagination(total) {
    const pageBox = $("pagination");
    if (!state.searched || total === 0) {
      pageBox.hidden = true;
      pageBox.innerHTML = "";
      return;
    }
    const pages = state.limit === 0 ? 1 : Math.max(1, Math.ceil(total / state.limit));
    state.page = Math.max(1, Math.min(state.page, pages));
    const options = [[10, "10 条/页"], [20, "20 条/页"], [50, "50 条/页"], [0, "全部显示"]];
    const numbers = new Set([1, pages, state.page]);
    for (let offset = -2; offset <= 2; offset += 1) {
      const number = state.page + offset;
      if (number >= 1 && number <= pages) numbers.add(number);
    }
    const ordered = Array.from(numbers).sort((a, b) => a - b);
    let last = 0;
    let buttons = "";
    ordered.forEach(number => {
      if (number - last > 1) buttons += '<span class="page-info">…</span>';
      buttons += '<button type="button" class="page-btn' + (number === state.page ? " on" : "") +
        '" data-page="' + number + '" aria-label="第 ' + number + ' 页"' + (number === state.page ? ' aria-current="page"' : "") + ">" + number + "</button>";
      last = number;
    });
    pageBox.innerHTML = '<button type="button" class="page-btn" data-page="' + (state.page - 1) + '"' +
      (state.page === 1 ? " disabled" : "") + ' aria-label="上一页">‹</button>' + buttons +
      '<button type="button" class="page-btn" data-page="' + (state.page + 1) + '"' +
      (state.page === pages ? " disabled" : "") + ' aria-label="下一页">›</button>' +
      '<span class="page-info">第 ' + state.page + " / " + pages + " 页</span>" +
      '<select id="pageSize" aria-label="每页显示数量">' +
      options.map(option => '<option value="' + option[0] + '"' + (option[0] === state.limit ? " selected" : "") + ">" + option[1] + "</option>").join("") +
      "</select>";
    pageBox.hidden = false;
  }

  // 收起时只显示前两行。按实际布局的行位置隐藏，不做固定高度裁切。
  function applyCollapsedRows() {
    document.querySelectorAll(".account-role-scroll").forEach(scroll => {
      const cards = Array.from(scroll.querySelectorAll(".account-role-card"));
      cards.forEach(card => { card.hidden = false; });
      const account = accounts.find(item => item.code === scroll.dataset.scroll);
      if (!account) return;
      const baseTop = scroll.getBoundingClientRect().top;
      const rowTops = [];
      const tops = cards.map(card => {
        const top = Math.round(card.getBoundingClientRect().top - baseTop);
        if (!rowTops.some(value => Math.abs(value - top) <= 3)) rowTops.push(top);
        return top;
      });
      const hasMoreRows = rowTops.length > 2;
      if (!account.expanded && hasMoreRows) {
        const secondRowTop = rowTops[1];
        cards.forEach((card, index) => { card.hidden = tops[index] > secondRowTop + 3; });
      }
      const row = scroll.parentElement && scroll.parentElement.querySelector("[data-expand-row]");
      if (row) row.hidden = !hasMoreRows;
    });
  }

  function accountSignature(list) {
    return JSON.stringify(list.map(account => [
      account.code, account.district || "", account.text || "", account.add_time || "",
      account.update_time || "", account.user_imgurl || "", account.role_images
    ]));
  }

  let resizeFrame = 0;
  function scheduleCollapsedRows() {
    if (resizeFrame) return;
    resizeFrame = requestAnimationFrame(() => {
      resizeFrame = 0;
      applyCollapsedRows();
    });
  }

  function renderResults() {
    if (!accounts.length) {
      showNoAccounts();
      return;
    }
    const pageBox = $("pagination");
    $("resultCount").textContent = state.searched ? "共找到 " + state.matched.length + " 个账号" : "";
    $("resultSummary").textContent = state.searched ? querySummary(state.applied) : "点击“搜索账号”开始筛选";
    const body = $("resultsBody");
    if (!state.searched) {
      body.innerHTML = '<div class="empty-box"><div class="glyph">◇</div><h3>选择条件后开始查找</h3><p>可以按编号、区服、角色数量和角色组合筛选。</p></div>';
      pageBox.hidden = true;
      return;
    }
    if (!state.matched.length) {
      body.innerHTML = '<div class="empty-box"><div class="glyph">□</div><h3>暂无符合条件的账号</h3><p>试试减少已选角色、放宽角色数量或清空筛选条件。</p>' +
        '<button type="button" class="secondary-btn" id="emptyReset">清空筛选</button></div>';
      pageBox.hidden = true;
      pageBox.innerHTML = "";
      return;
    }
    const pages = state.limit === 0 ? 1 : Math.max(1, Math.ceil(state.matched.length / state.limit));
    state.page = Math.max(1, Math.min(state.page, pages));
    const pageRecords = state.limit === 0 ? state.matched : state.matched.slice((state.page - 1) * state.limit, state.page * state.limit);
    body.innerHTML = '<div class="account-list">' + pageRecords.map(renderAccount).join("") + "</div>";
    body.querySelectorAll("img").forEach(image => image.addEventListener("error", imageError));
    renderPagination(state.matched.length);
    applyCollapsedRows();
    scheduleCollapsedRows();
  }

  function toggleExpand(code) {
    const account = accounts.find(item => item.code === code);
    if (!account) return;
    account.expanded = !account.expanded;
    const cards = Array.from(document.querySelectorAll("[data-code]"));
    const card = cards.find(element => element.dataset.code === code);
    if (!card) return;
    const scroll = card.querySelector(".account-role-scroll");
    if (scroll) scroll.classList.toggle("collapsed", !account.expanded);
    const button = card.querySelector("[data-expand]");
    if (button) button.textContent = account.expanded ? "收起角色" : "展开全部角色";
    applyCollapsedRows();
  }

  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      try { await navigator.clipboard.writeText(text); return true; } catch (error) {}
    }
    const field = document.createElement("textarea");
    field.value = text;
    field.setAttribute("readonly", "");
    field.style.position = "fixed";
    field.style.left = "-9999px";
    field.style.opacity = "0";
    document.body.appendChild(field);
    field.select();
    let success = false;
    try { success = document.execCommand("copy"); } catch (error) { success = false; }
    field.remove();
    return success;
  }

  async function copyAccount(code, button) {
    const success = await copyText(code);
    if (!success) {
      toast("复制失败，请手动复制编号：" + code);
      return;
    }
    button.textContent = "已复制";
    button.classList.add("copied");
    toast("编号 " + code + " 已复制");
    setTimeout(() => {
      if (button.isConnected) { button.textContent = "复制编号"; button.classList.remove("copied"); }
    }, 1800);
  }

  function showPreview(source) {
    const dialog = $("preview");
    dialog.dataset.src = source.img || "assets/placeholder.svg";
    dialog.dataset.name = source.name || "";
    dialog.dataset.meta = source.meta || "";
    $("previewImage").src = safeAssetUrl(dialog.dataset.src);
    $("previewImage").alt = dialog.dataset.name || "角色预览";
    $("previewTitle").textContent = dialog.dataset.name || "角色预览";
    $("previewCaption").textContent = dialog.dataset.meta || "";
    $("previewCaption").hidden = !dialog.dataset.meta;
    dialog.hidden = false;
    document.body.style.overflow = "hidden";
    $("previewClose").focus();
  }

  function closePreview() {
    $("preview").hidden = true;
    $("previewImage").src = "";
    document.body.style.overflow = "";
  }

  function setEmptySelects(value) {
    document.querySelectorAll("[data-operator]").forEach(button => {
      const active = button.dataset.operator === value;
      button.classList.toggle("on", active);
      button.setAttribute("aria-pressed", String(active));
    });
  }

  function fillFilterControls() {
    $("codeInput").value = state.code || "";
    $("roleNumber").value = state.number || "";
    $("dedupeInput").checked = Boolean(state.dedupe);
    setEmptySelects(state.operator || "=");
    buildRegions();
    buildRoles();
    buildSelected();
  }

  function saveState() {
    try {
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify({
        code: state.code, number: state.number, operator: state.operator, dedupe: state.dedupe,
        regionMode: state.regionMode, selectedDistricts: state.selectedDistricts, selectedRoles: state.selectedRoles,
        roleOrder: state.roleOrder, page: state.page, limit: state.limit, searched: state.searched,
        applied: state.applied
      }));
    } catch (error) {}
  }

  function restoreState() {
    try {
      const saved = JSON.parse(sessionStorage.getItem(STORAGE_KEY) || "null");
      if (!saved || typeof saved !== "object") return false;
      state.code = typeof saved.code === "string" ? saved.code : "";
      state.number = typeof saved.number === "string" ? saved.number : "";
      state.operator = saved.operator === ">=" ? ">=" : "=";
      state.dedupe = Boolean(saved.dedupe);
      state.regionMode = saved.regionMode === "multiple" ? "multiple" : "single";
      state.selectedDistricts = Array.isArray(saved.selectedDistricts) ? saved.selectedDistricts.filter(name => regions.some(region => region.name === name)) : [];
      state.selectedRoles = Array.isArray(saved.selectedRoles) ? saved.selectedRoles.filter(code => roleByCode.has(code)) : [];
      const selectedUnique = state.selectedRoles.filter((code, index, array) => array.indexOf(code) === index);
      const savedOrder = Array.isArray(saved.roleOrder) ? saved.roleOrder : [];
      state.roleOrder = savedOrder.filter((code, index, array) => selectedUnique.includes(code) && array.indexOf(code) === index);
      selectedUnique.forEach(code => { if (!state.roleOrder.includes(code)) state.roleOrder.push(code); });
      state.page = Number.isInteger(saved.page) && saved.page > 0 ? saved.page : 1;
      state.limit = [0, 10, 20, 50].includes(saved.limit) ? saved.limit : 10;
      state.searched = Boolean(saved.searched);
      state.applied = saved.applied && typeof saved.applied === "object" ? saved.applied : null;
      return true;
    } catch (error) {
      return false;
    }
  }

  function refreshData() {
    if (document.hidden || typeof fetch !== "function") return;
    fetch("data.js?t=" + Date.now(), { cache: "no-store" })
      .then(response => response.ok ? response.text() : Promise.reject(new Error("HTTP " + response.status)))
      .then(text => {
        const fn = new Function("window", "var SILVER_DATA;" + text + "; return window.SILVER_DATA;");
        const holder = {};
        const next = fn(holder);
        if (!next || !Array.isArray(next.accounts)) return;
        const nextAccounts = normalizeAccounts(next.accounts);
        const nextUpdated = String(next.updated || "");
        if (accountSignature(nextAccounts) !== accountSignature(accounts) || nextUpdated !== rawUpdated) {
          const expanded = new Set(accounts.filter(item => item.expanded).map(item => item.code));
          nextAccounts.forEach(item => { if (expanded.has(item.code)) item.expanded = true; });
          accounts = nextAccounts;
          rawUpdated = nextUpdated;
          $("totalNumber").textContent = accounts.length;
          $("updatedTime").textContent = rawUpdated ? "更新于 " + rawUpdated : "本地数据";
          if (state.searched) {
            if (!state.applied) state.applied = snapshotQuery();
            state.matched = accounts.filter(account => matches(account, state.applied));
          }
          renderResults();
        }
      })
      .catch(() => {});
  }

  function bindEvents() {
    $("themeToggle").addEventListener("click", event => {
      event.stopPropagation();
      const menu = $("themeMenu");
      menu.hidden = !menu.hidden;
      $("themeToggle").setAttribute("aria-expanded", String(!menu.hidden));
    });
    $("themeMenu").addEventListener("click", event => {
      event.stopPropagation();
      const button = event.target.closest("[data-theme]");
      if (!button) return;
      applyTheme(button.dataset.theme);
      $("themeMenu").hidden = true;
      $("themeToggle").setAttribute("aria-expanded", "false");
    });
    document.addEventListener("click", event => {
      if (!event.target.closest(".theme-wrap")) $("themeMenu").hidden = true;
    });
    $("topBtn").addEventListener("click", () => $("searchPanel").scrollIntoView({ behavior: "smooth", block: "start" }));
    $("regionButtons").addEventListener("click", event => {
      const button = event.target.closest("[data-region]");
      if (button) { toggleRegion(button.dataset.region); saveState(); }
    });
    $("clearRegions").addEventListener("click", () => { state.selectedDistricts = []; buildRegions(); saveState(); });
    document.querySelectorAll("[data-region-mode]").forEach(button =>
      button.addEventListener("click", () => { setRegionMode(button.dataset.regionMode); saveState(); })
    );
    document.querySelectorAll("[data-operator]").forEach(button =>
      button.addEventListener("click", () => { state.operator = button.dataset.operator; setEmptySelects(state.operator); saveState(); })
    );
    $("roleGrid").addEventListener("click", event => {
      const button = event.target.closest("[data-role]");
      if (button) { toggleRole(button.dataset.role); saveState(); }
    });
    $("selectedList").addEventListener("click", event => {
      const remove = event.target.closest("[data-remove]");
      if (remove) { removeRole(remove.dataset.remove); saveState(); return; }
      const image = event.target.closest(".mini-img");
      if (image) {
        const role = roleByCode.get(image.dataset.preview);
        if (role) showPreview({ img: role.img, name: role.name, meta: role.level });
      }
    });
    $("clearAll").addEventListener("click", () => { resetFilters(); state.searched = true; state.applied = snapshotQuery(); state.matched = accounts.filter(account => matches(account, state.applied)); state.page = 1; renderResults(); saveState(); toast("已清空全部筛选条件，显示全部账号"); });
    $("resetButton").addEventListener("click", () => { resetFilters(); state.searched = true; state.applied = snapshotQuery(); state.matched = accounts.filter(account => matches(account, state.applied)); state.page = 1; renderResults(); saveState(); toast("已重置筛选条件，显示全部账号"); });
    $("searchButton").addEventListener("click", startSearch);
    $("searchSelected").addEventListener("click", startSearch);
    $("codeInput").addEventListener("keydown", event => { if (event.key === "Enter") startSearch(); });
    $("codeInput").addEventListener("input", saveState);
    $("roleNumber").addEventListener("keydown", event => { if (event.key === "Enter") startSearch(); });
    $("roleNumber").addEventListener("input", saveState);
    $("dedupeInput").addEventListener("change", () => { state.dedupe = $("dedupeInput").checked; saveState(); });

    $("resultsBody").addEventListener("click", event => {
      const copy = event.target.closest("[data-copy]");
      if (copy) { copyAccount(copy.dataset.copy, copy); return; }
      const expand = event.target.closest("[data-expand]");
      if (expand) { toggleExpand(expand.dataset.expand); saveState(); return; }
      const accountImage = event.target.closest("[data-account-image]");
      if (accountImage) { window.open(accountImage.dataset.accountImage, "_blank", "noopener,noreferrer"); return; }
      const thumb = event.target.closest("[data-preview-img]");
      if (thumb) { showPreview({ img: thumb.dataset.previewImg, name: thumb.dataset.previewName, meta: thumb.dataset.previewMeta }); return; }
      if (event.target.closest("#emptyReset")) { resetFilters(); state.searched = true; state.applied = snapshotQuery(); state.matched = accounts.filter(account => matches(account, state.applied)); state.page = 1; renderResults(); saveState(); return; }
    });
    $("pagination").addEventListener("click", event => {
      const button = event.target.closest("[data-page]");
      if (!button || button.disabled) return;
      state.page = Number(button.dataset.page);
      renderResults();
      saveState();
      $("results").scrollIntoView({ behavior: "smooth", block: "start" });
    });
    $("pagination").addEventListener("change", event => {
      if (event.target.id !== "pageSize") return;
      state.limit = Number(event.target.value) || 0;
      state.page = 1;
      renderResults();
      saveState();
    });
    $("previewClose").addEventListener("click", closePreview);
    $("preview").addEventListener("click", event => { if (event.target === $("preview")) closePreview(); });
    $("previewImage").addEventListener("error", imageError);
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && !$("preview").hidden) closePreview();
      if (event.key === "Escape") $("themeMenu").hidden = true;
    });
  }

  function init() {
    let savedTheme = "default";
    try { savedTheme = localStorage.getItem("silver-city-theme") || "default"; } catch (error) {}
    applyTheme(savedTheme);
    const restored = restoreState();
    fillFilterControls();
    $("totalNumber").textContent = accounts.length;
    $("updatedTime").textContent = rawUpdated ? "更新于 " + rawUpdated : "本地数据";
    if (raw.notice) {
      $("noticeText").textContent = raw.notice;
      $("notice").hidden = false;
    }
    $("dataSource").textContent = raw.source ? "当前数据：" + raw.source : "图片和角色目录已保存到本地";
    bindEvents();
    window.addEventListener("resize", scheduleCollapsedRows);
    if (!restored) {
      // 首次打开时默认展示全部账号；后续刷新保留用户明确清空/筛选后的状态。
      state.searched = true;
      state.applied = snapshotQuery();
      state.matched = accounts.filter(account => matches(account, state.applied));
    } else if (state.searched) {
      const applied = state.applied || snapshotQuery();
      state.applied = {
        code: typeof applied.code === "string" ? applied.code : "",
        number: typeof applied.number === "string" ? applied.number : "",
        operator: applied.operator === ">=" ? ">=" : "=",
        dedupe: Boolean(applied.dedupe),
        selectedDistricts: Array.isArray(applied.selectedDistricts) ? applied.selectedDistricts.slice() : [],
        selectedRoles: Array.isArray(applied.selectedRoles) ? applied.selectedRoles.filter(code => roleByCode.has(code)) : [],
        roleOrder: Array.isArray(applied.roleOrder) ? applied.roleOrder.slice() : []
      };
      state.matched = accounts.filter(account => matches(account, state.applied));
    }
    renderResults();
    if (!restored) saveState();
    setInterval(refreshData, 30000);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
