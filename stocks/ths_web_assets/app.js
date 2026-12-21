(() => {
  "use strict";

  const state = {
    groups: [],
    selectedGroupId: null,
    status: null,
    busy: false,
  };

  const elements = {
    status: document.querySelector("#connection-status"),
    statusText: document.querySelector("#status-text"),
    lastRefresh: document.querySelector("#last-refresh"),
    groupList: document.querySelector("#group-list"),
    groupCount: document.querySelector("#group-count"),
    groupForm: document.querySelector("#group-form"),
    groupName: document.querySelector("#group-name"),
    currentGroupName: document.querySelector("#current-group-name"),
    stockSummary: document.querySelector("#stock-summary"),
    copyGroup: document.querySelector("#copy-group"),
    renameGroup: document.querySelector("#rename-group"),
    deleteGroup: document.querySelector("#delete-group"),
    stockSearch: document.querySelector("#stock-search"),
    stockForm: document.querySelector("#stock-form"),
    stockSymbols: document.querySelector("#stock-symbols"),
    stockRows: document.querySelector("#stock-rows"),
    emptyState: document.querySelector("#empty-state"),
    refreshButton: document.querySelector("#refresh-button"),
    refreshTitle: document.querySelector("#refresh-button .source-card-title"),
    toastRegion: document.querySelector("#toast-region"),
    themeToggle: document.querySelector("#theme-toggle"),
  };

  async function api(path, options = {}) {
    const response = await fetch(path, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        "X-OMG-Requested-With": "omg-ths-web",
        ...(options.headers || {}),
      },
    });
    const payload = await response.json().catch(() => null);
    if (!response.ok || !payload || !payload.ok) {
      const message = payload && payload.error ? payload.error : `请求失败（${response.status}）`;
      const error = new Error(message);
      if (payload && payload.status) error.status = payload.status;
      throw error;
    }
    return payload.data;
  }

  function toast(message, kind = "success") {
    const node = document.createElement("div");
    node.className = "toast";
    node.dataset.kind = kind;
    node.textContent = message;
    elements.toastRegion.append(node);
    window.setTimeout(() => node.remove(), 4200);
  }

  function formatTime(value) {
    if (!value) return "尚未刷新";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "尚未刷新";
    return `上次刷新 ${new Intl.DateTimeFormat("zh-CN", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    }).format(date)}`;
  }

  function renderStatus() {
    const status = state.status;
    if (!status) return;
    const ready = status.configured;
    const stale = Boolean(status.cache_stale);
    elements.status.dataset.state = !ready ? "missing" : stale ? "stale" : "ready";
    elements.statusText.textContent = !ready
      ? "尚未配置 .env"
      : stale
        ? "缓存状态未知，请刷新"
        : `${status.auth_mode === "cookie" ? "Cookie" : "账号密码"}已配置`;
    elements.lastRefresh.textContent = formatTime(status.last_refresh_at);
  }

  function applyStatus(status) {
    state.status = status;
    renderStatus();
    renderStocks();
  }

  function handleError(error) {
    if (error.status) applyStatus(error.status);
    toast(error.message, "error");
  }

  function selectedGroup() {
    return state.groups.find((group) => group.id === state.selectedGroupId) || null;
  }

  function canEditCloud() {
    return !state.busy && state.status?.configured === true && !state.status.cache_stale;
  }

  function canEdit(group) {
    return !state.busy && Boolean(group) && !group.readonly &&
      (group.kind === "review" || canEditCloud());
  }

  function updateControls() {
    const group = selectedGroup();
    elements.refreshButton.disabled = state.busy;
    elements.groupForm.querySelector("button").disabled = !canEditCloud();
    elements.stockForm.querySelector("button").disabled = !canEdit(group);
    elements.copyGroup.disabled = state.busy || !group;
    elements.renameGroup.disabled = state.busy || !group || group.kind !== "review";
    elements.deleteGroup.disabled = !canEdit(group) || group.ths_id === "__selfstock__";
    elements.stockRows.querySelectorAll(".remove-symbol").forEach((button) => {
      button.disabled = !canEdit(group);
    });
  }

  function setBusy(value) {
    state.busy = value;
    updateControls();
    renderGroups();
  }

  function renderGroups() {
    elements.groupList.replaceChildren();
    elements.groupCount.textContent = `${state.groups.length} 个分组`;

    if (!state.groups.length) {
      const empty = document.createElement("p");
      empty.className = "panel-count";
      empty.textContent = "暂无分组，请先刷新同花顺数据。";
      elements.groupList.append(empty);
      return;
    }

    for (const group of state.groups) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "group-button";
      button.dataset.groupId = group.id;
      button.disabled = state.busy;
      button.setAttribute("aria-current", String(group.id === state.selectedGroupId));

      const nameCell = document.createElement("span");
      nameCell.className = "group-name-cell";
      const name = document.createElement("span");
      name.className = "group-name";
      name.textContent = group.name;
      const badges = document.createElement("span");
      badges.className = "group-badges";
      if (group.kind === "review") {
        const badge = document.createElement("span");
        badge.className = "group-badge";
        badge.dataset.kind = "review";
        badge.textContent = "复盘副本";
        badges.append(badge);
      } else if (group.readonly) {
        const badge = document.createElement("span");
        badge.className = "group-badge";
        badge.textContent = "只读";
        badges.append(badge);
      }
      nameCell.append(name, badges);

      const count = document.createElement("span");
      count.className = "group-count";
      count.textContent = String(group.symbols.length);

      button.append(nameCell, count);
      button.addEventListener("click", () => {
        state.selectedGroupId = group.id;
        renderGroups();
        renderStocks();
      });
      elements.groupList.append(button);
    }
  }

  function splitSymbol(symbol) {
    const index = symbol.lastIndexOf(".");
    return {
      code: index > 0 ? symbol.slice(0, index) : symbol,
      market: index > 0 ? symbol.slice(index + 1) : "",
    };
  }

  function renderStocks() {
    const group = selectedGroup();
    elements.currentGroupName.textContent = group ? group.name : "请选择分组";
    elements.stockSummary.textContent = group ? `${group.symbols.length} 只股票` : "0 只股票";
    elements.copyGroup.hidden = !group;
    elements.renameGroup.hidden = !group || group.kind !== "review";
    elements.deleteGroup.hidden = !group || group.readonly || group.ths_id === "__selfstock__";
    elements.deleteGroup.textContent = group?.kind === "review" ? "删除复盘副本" : "删除分组";
    updateControls();
    elements.stockRows.replaceChildren();

    if (!group) {
      elements.emptyState.hidden = false;
      elements.emptyState.querySelector(".empty-title").textContent = "先选择一个分组";
      elements.emptyState.querySelector("p:last-child").textContent = "点击“从同花顺刷新”加载云端自选。";
      return;
    }

    const query = elements.stockSearch.value.trim().toLowerCase();
    const symbols = group.symbols.filter((symbol) => symbol.toLowerCase().includes(query));

    if (!symbols.length) {
      elements.emptyState.hidden = false;
      elements.emptyState.querySelector(".empty-title").textContent = query ? "没有匹配的股票" : "还没有股票";
      elements.emptyState.querySelector("p:last-child").textContent = query
        ? "换一个代码或市场关键词试试。"
        : group.kind === "review"
          ? "复盘副本只保存到本机，可自由添加股票。"
          : "在上方输入代码添加，修改会立即保存到同花顺。";
      return;
    }

    elements.emptyState.hidden = true;
    for (const symbol of symbols) {
      const { code: symbolCode, market: symbolMarket } = splitSymbol(symbol);
      const row = document.createElement("tr");
      const codeCell = document.createElement("td");
      const code = document.createElement("span");
      code.className = "symbol-code";
      code.textContent = symbolCode;
      codeCell.append(code);

      const marketCell = document.createElement("td");
      const market = document.createElement("span");
      market.className = "market-tag";
      market.textContent = symbolMarket;
      marketCell.append(market);

      const actionCell = document.createElement("td");
      actionCell.className = "align-right";
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "remove-symbol";
      remove.textContent = "移除";
      remove.disabled = !canEdit(group);
      remove.addEventListener("click", () => removeSymbol(group.id, symbol));
      actionCell.append(remove);

      row.append(codeCell, marketCell, actionCell);
      elements.stockRows.append(row);
    }
  }

  function renderLoadingRows() {
    elements.stockRows.replaceChildren();
    for (let index = 0; index < 4; index += 1) {
      const row = document.createElement("tr");
      row.className = "loading-row";
      for (let cellIndex = 0; cellIndex < 3; cellIndex += 1) {
        const cell = document.createElement("td");
        const skeleton = document.createElement("span");
        skeleton.className = "skeleton";
        cell.append(skeleton);
        row.append(cell);
      }
      elements.stockRows.append(row);
    }
    elements.emptyState.hidden = true;
  }

  function applyData(data) {
    state.groups = data.groups;
    state.status = data.status;
    if (!state.groups.some((group) => group.id === state.selectedGroupId)) {
      state.selectedGroupId = state.groups[0] ? state.groups[0].id : null;
    }
    renderStatus();
    renderGroups();
    renderStocks();
  }

  async function refreshAll() {
    const [status, groupsData] = await Promise.all([
      api("/api/status"),
      api("/api/groups"),
    ]);
    applyData({ groups: groupsData.groups, status });
  }

  async function refresh() {
    if (state.busy) return;
    setBusy(true);
    elements.refreshButton.setAttribute("aria-busy", "true");
    elements.refreshTitle.textContent = "正在刷新…";
    try {
      const data = await api("/api/refresh", { method: "POST" });
      applyData(data);
      toast("已从同花顺刷新");
    } catch (error) {
      handleError(error);
    } finally {
      elements.refreshButton.removeAttribute("aria-busy");
      elements.refreshTitle.textContent = "从同花顺刷新";
      setBusy(false);
    }
  }

  async function addGroup(event) {
    event.preventDefault();
    if (!canEditCloud()) return;
    const name = elements.groupName.value.trim();
    if (!name) return;
    setBusy(true);
    try {
      const data = await api("/api/groups", {
        method: "POST",
        body: JSON.stringify({ name }),
      });
      applyData(data);
      state.selectedGroupId = state.groups.find((group) => group.name === name)?.id || state.selectedGroupId;
      elements.groupName.value = "";
      renderGroups();
      renderStocks();
      toast(`已添加分组 ${name} 并保存到同花顺`);
    } catch (error) {
      handleError(error);
    } finally {
      setBusy(false);
    }
  }

  async function deleteGroup() {
    const group = selectedGroup();
    if (!canEdit(group) || group.ths_id === "__selfstock__") return;
    const message = group.kind === "review"
      ? `删除复盘副本“${group.name}”？不会影响同花顺。`
      : `删除分组“${group.name}”？该操作会立即在同花顺生效。`;
    if (!window.confirm(message)) return;
    setBusy(true);
    try {
      const data = await api(`/api/groups/${encodeURIComponent(group.id)}`, { method: "DELETE" });
      applyData(data);
      toast(group.kind === "review" ? `已删除复盘副本 ${group.name}` : `已删除分组 ${group.name}`);
    } catch (error) {
      handleError(error);
    } finally {
      setBusy(false);
    }
  }

  async function copyGroup() {
    const group = selectedGroup();
    if (!group || state.busy) return;
    setBusy(true);
    try {
      const data = await api(`/api/groups/${encodeURIComponent(group.id)}/copy`, { method: "POST" });
      applyData(data);
      state.selectedGroupId = state.groups.filter((item) => item.source_name === group.name && item.kind === "review").at(-1)?.id || state.selectedGroupId;
      renderGroups();
      renderStocks();
      toast(`已创建复盘副本 ${group.name}`);
    } catch (error) {
      handleError(error);
    } finally {
      setBusy(false);
    }
  }

  async function renameGroup() {
    const group = selectedGroup();
    if (!group || state.busy || group.kind !== "review") return;
    const name = window.prompt("复盘副本名称", group.name);
    if (!name || !name.trim() || name.trim() === group.name) return;
    setBusy(true);
    try {
      const data = await api(`/api/groups/${encodeURIComponent(group.id)}/rename`, {
        method: "POST",
        body: JSON.stringify({ name: name.trim() }),
      });
      applyData(data);
      toast("已重命名复盘副本");
    } catch (error) {
      handleError(error);
    } finally {
      setBusy(false);
    }
  }

  async function addSymbols(event) {
    event.preventDefault();
    const group = selectedGroup();
    if (!group) {
      toast("请先选择分组", "error");
      return;
    }
    if (!canEdit(group)) return;
    const symbols = elements.stockSymbols.value
      .split(/[\s,，]+/)
      .map((symbol) => symbol.trim())
      .filter(Boolean);
    if (!symbols.length) return;
    setBusy(true);
    try {
      const data = await api(`/api/groups/${encodeURIComponent(group.id)}/symbols`, {
        method: "POST",
        body: JSON.stringify({ symbols }),
      });
      applyData(data);
      elements.stockSymbols.value = "";
      const added = data.added_count;
      if (!added) {
        toast("未确认到新增股票");
        return;
      }
      const suffix = group.kind === "review" ? "" : "并保存到同花顺";
      toast(`已添加 ${added} 只股票${suffix}`);
    } catch (error) {
      handleError(error);
    } finally {
      setBusy(false);
    }
  }

  async function removeSymbol(groupId, symbol) {
    const group = state.groups.find((item) => item.id === groupId);
    if (!canEdit(group)) return;
    setBusy(true);
    try {
      const data = await api(`/api/groups/${encodeURIComponent(groupId)}/symbols`, {
        method: "DELETE",
        body: JSON.stringify({ symbols: [symbol] }),
      });
      applyData(data);
      toast(group?.kind === "review" ? `已从复盘副本移除 ${symbol}` : `已从同花顺移除 ${symbol}`);
    } catch (error) {
      handleError(error);
    } finally {
      setBusy(false);
    }
  }

  function initTheme() {
    const stored = window.localStorage.getItem("omg-ths-theme");
    const theme = stored || (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
    document.documentElement.dataset.theme = theme;
    elements.themeToggle.textContent = theme === "dark" ? "浅色" : "深色";
  }

  function toggleTheme() {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    window.localStorage.setItem("omg-ths-theme", next);
    elements.themeToggle.textContent = next === "dark" ? "浅色" : "深色";
  }

  function bindEvents() {
    elements.groupForm.addEventListener("submit", addGroup);
    elements.stockForm.addEventListener("submit", addSymbols);
    elements.copyGroup.addEventListener("click", copyGroup);
    elements.renameGroup.addEventListener("click", renameGroup);
    elements.deleteGroup.addEventListener("click", deleteGroup);
    elements.stockSearch.addEventListener("input", renderStocks);
    elements.refreshButton.addEventListener("click", refresh);
    elements.themeToggle.addEventListener("click", toggleTheme);
  }

  async function init() {
    initTheme();
    bindEvents();
    setBusy(true);
    renderLoadingRows();
    try {
      await refreshAll();
    } catch (error) {
      renderStocks();
      handleError(error);
    } finally {
      setBusy(false);
    }
  }

  init();
})();
