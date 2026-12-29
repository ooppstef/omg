(() => {
  "use strict";

  const $ = selector => document.querySelector(selector);
  const all = selector => document.querySelectorAll(selector);
  const on = (selector, event, handler) => $(selector).addEventListener(event, handler);
  const el = (tag, cls, text) => {
    const item = document.createElement(tag);
    if (cls) item.className = cls;
    if (text != null) item.textContent = text;
    return item;
  };
  const paths = {
    sun:"M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0",
    moon:"M20.5 14A9 9 0 0 1 10 3.5a9 9 0 1 0 10.5 10.5Z",
    plus:"M5 12h14M12 5v14", close:"M6 6l12 12M18 6 6 18", check:"m4 12 5 5L20 6",
    search:"M17 10.5a6.5 6.5 0 1 1-13 0 6.5 6.5 0 1 1 13 0ZM15.5 15.5 21 21",
    refresh:"M20 10a8 8 0 1 0-1 6M20 4v6h-6",
    sync:"M3 7h17l-4-4M21 17H4l4 4",
    groups:"M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM8 13l3 3 5-5",
    more:"M4 12h.7M11.7 12h.7M19.3 12h.7",
    grip:"M8 5h.1M16 5h.1M8 12h.1M16 12h.1M8 19h.1M16 19h.1",
    info:"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 11v5m0-9v.2",
    trash:"M3 6h18M6 6l1 15h10l1-15M10 6V3h4v3M10 10v7m4-7v7",
    folder:"M3 6a2 2 0 0 1 2-2h5l2.5 3H19a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z",
    star:"m12 2 3 6.4 7 1-5 5 .9 7L12 18l-6 3.4 1-7-5-5 7-1Z",
    copy:"M8 8h13v13H8ZM4 16H3V3h13v1",
    remove:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M8 12h8",
    menu:"M3 6h18M3 12h18M3 18h18",
  };
  function draw(node, name, size = 17) {
    node.innerHTML = '<svg aria-hidden="true" width="' + size + '" height="' + size +
      '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="' +
      (name === "more" || name === "grip" ? 3.4 : 1.75) + '" stroke-linecap="round" stroke-linejoin="round"><path d="' + paths[name] + '"/></svg>';
    return node;
  }

  const state = {
    groups: [], status: {}, busy: false, syncing: false, catalog: {}, quotes: {},
    id: window.localStorage.getItem("omg-ths-group"), selected: new Set(), basket: new Set(),
    sort: "", direction: 0,
  };
  const group = () => state.groups.find(item => item.id === state.id);
  const cloudReady = () => !state.syncing && state.status.configured && !state.status.cache_stale;
  const editable = item => !!item?.ths_id && !item.readonly && cloudReady();
  const canEdit = item => !state.busy && editable(item);
  const hasOrder = g => g?.ths_id === "__selfstock__" && !g.readonly && g.symbols.length > 1;
  const manualOrder = () => !state.sort && !$("#stock-search").value.trim();
  const canReorder = g => hasOrder(g) && canEdit(g) && manualOrder();
  const groupPath = (item, action = "") => "/api/groups/" + encodeURIComponent(item.id) + action;
  const indexes = ["000001.ZS", "399001.ZS", "399006.ZS"];
  const stockName = symbol => state.quotes[symbol]?.name || state.catalog[symbol]?.[0] || "";
  const market = symbol => symbol.split(".").at(-1);
  const code = symbol => symbol.split(".")[0];
  const exchange = symbol => market(symbol).replace(/^(SH|SZ)ETF$/, "$1");
  const displayCode = symbol => code(symbol) + "." + exchange(symbol);
  const label = symbol => stockName(symbol) || (market(symbol) === "ZS" ? "同花顺指数" : "暂无名称");
  const tone = n => n > 0 ? "up" : n < 0 ? "down" : "";
  const digits = symbol => market(symbol).endsWith("ETF") ? 3 : 2;
  const fmt = (n, precision = 2) => Number.isFinite(n) ? n.toFixed(precision) : "—";
  const signed = (n, precision = 2) => (n > 0 ? "+" : "") + fmt(n, precision);
  const pct = n => n == null ? "—" : signed(n) + "%";
  const amount = n => n == null ? "—" : n >= 1e8 ? fmt(n / 1e8) + "亿" : fmt(n / 1e4, 1) + "万";
  const when = value => value ? value.slice(5, 16).replace("T", " ").replace("-", "/") : "—";
  const countLabel = n => n + " 只";

  async function api(url, method, body) {
    const response = await fetch(url, {
      method,
      headers: {"Content-Type":"application/json", "X-OMG-Requested-With":"omg-ths-web"},
      body: body ? JSON.stringify(body) : undefined,
    });
    const result = await response.json().catch(() => null);
    if (!response.ok || !result?.ok) {
      const error = new Error(result?.error || "请求失败，请检查本机服务");
      error.status = result?.status;
      throw error;
    }
    return result.data;
  }

  function toast(message, kind = "success") {
    const node = el("div", "toast", message);
    node.dataset.kind = kind;
    $("#toast-region").append(node);
    window.setTimeout(() => node.remove(), 4000);
  }

  function renderStatus() {
    const s = state.status;
    const stale = !s.configured || s.cache_stale;
    const date = s.last_refresh_at ? new Date(s.last_refresh_at) : null;
    const time = date && (date.toDateString() === new Date().toDateString()
      ? date.toLocaleTimeString("zh-CN", {hour:"2-digit", minute:"2-digit", hour12:false})
      : date.toLocaleDateString("zh-CN", {month:"2-digit", day:"2-digit"}));
    $("#connection-status").dataset.state = !stale && time ? "ready" : "waiting";
    $("#status-text").textContent = !s.configured ? "账号未配置" : s.cache_stale ? "需要同步" :
      time ? "同花顺 · " + time : "尚未同步";
    $("#connection-status").title = date ? "上次同步 " + date.toLocaleString("zh-CN") : "未同步";
    $("#notice").hidden = !stale;
    $("#notice").textContent = s.configured ? "当前仅可查看上次同步结果，请同步自选后再编辑。" :
      "请在 .env 配置同花顺账号并重启工作台。";
  }

  function drawer(open) {
    $("#sidebar").classList.toggle("open", open);
    $("#scrim").hidden = !open;
    $("#show-groups").setAttribute("aria-expanded", String(open));
  }

  function renderGroups() {
    const nav = $("#group-list");
    nav.replaceChildren();
    $("#group-count").textContent = state.groups.length;
    for (const item of state.groups) {
      const button = el("button", "group-button");
      const own = item.ths_id === "__selfstock__";
      button.dataset.groupId = item.id;
      button.disabled = state.busy;
      button.title = item.name + (item.readonly ? " · 只读" : "");
      button.setAttribute("aria-current", String(item.id === state.id));
      button.append(draw(el("span", own ? "star" : ""), own ? "star" : "folder", 16),
        el("span", "group-name", item.name), el("span", "group-count", item.symbols.length));
      button.addEventListener("click", () => {
        if (state.busy) return;
        drawer(false);
        if (item.id !== state.id) select(item.id);
      });
      nav.append(button);
    }
  }

  function controls() {
    const g = group();
    const writable = canEdit(g);
    const cloud = !state.busy && cloudReady();
    $("#refresh-button").disabled = state.busy || state.syncing || !state.status.configured;
    $("#new-group").disabled = !cloud;
    $("#save-group").disabled = !cloud;
    $("#show-add").disabled = !writable;
    $("#confirm-add").disabled = !writable;
    $("#copy-group").disabled = !cloud || !g;
    $("#delete-group").hidden = !g || g.readonly || g.ths_id === "__selfstock__";
    $("#delete-group").disabled = !writable || $("#delete-group").hidden;
    $("#more-toggle").disabled = !cloud || !g;
    $("#group-kind").textContent = !g ? "" : editable(g) ? "同花顺 · 编辑立即同步" : "同花顺 · 只读";
    $("#stock-symbols").disabled = !writable;
    $("#stock-search").disabled = state.busy;
    $("#group-name").disabled = state.busy;
    $("#batch-copy").disabled = !cloud;
    $("#batch-move").disabled = !writable;
    $("#batch-remove").disabled = !writable;
    $("#select-all").disabled = state.busy;
    const canGroup = state.groups.some(canEdit);
    $("#stock-rows").querySelectorAll(".remove-symbol").forEach(b => b.disabled = !writable);
    $("#stock-rows").querySelectorAll(".edit-groups").forEach(b => b.disabled = !canGroup);
    const reorder = canReorder(g);
    $("#stock-rows").querySelectorAll(".order-handle").forEach(b => b.disabled = !reorder);
    all("tbody input").forEach(b => b.disabled = state.busy);
  }

  function updateGroups(data) {
    state.groups = data.groups.filter(g => g.ths_id);
    state.status = data.status;
    renderStatus();
  }

  function apply(data, id = state.id) {
    updateGroups(data);
    select(state.groups.find(g => g.id === id)?.id || state.groups[0]?.id);
  }

  function select(id) {
    if (id !== state.id) {
      state.sort = "";
      state.direction = 0;
    }
    state.id = id;
    if (id) window.localStorage.setItem("omg-ths-group", id);
    $("#stock-search").value = "";
    $("#stock-symbols").value = "";
    state.selected.clear();
    state.basket.clear();
    $(".table-wrap").scrollTop = 0;
    renderGroups();
    renderStocks();
    controls();
    loadQuotes();
  }

  async function mutate(action) {
    if (state.busy) return;
    state.busy = true;
    controls();
    renderGroups();
    try {
      await action();
    } catch (error) {
      if (error.status) state.status = error.status;
      renderStatus();
      toast(error.message, "error");
    } finally {
      state.busy = false;
      controls();
      renderGroups();
    }
  }

  let marketRequestedAt = 0;
  let marketRequestNo = 0;
  async function loadMarket(force) {
    const now = Date.now();
    if (!force && now - marketRequestedAt < 60000) return;
    marketRequestedAt = now;
    const request = ++marketRequestNo;
    const data = await api("/api/market").catch(() => null);
    if (request !== marketRequestNo) return;
    const summary = $("#market-summary");
    const breadth = $("#market-breadth");
    const time = $("#market-time");
    if (!data) {
      summary.title = "全市场行情暂缺";
      breadth.replaceChildren(el("span", "", "涨 —　平 —　跌 —"));
      $("#market-amount").textContent = "—";
      time.textContent = "";
      return;
    }
    drawBreadth(breadth, data);
    const amountInYi = data.amount / 1e8;
    $("#market-amount").textContent = amountInYi >= 10000
      ? fmt(amountInYi / 10000) + " 万亿" : fmt(amountInYi, 0) + " 亿";
    const [day, clock] = when(data.as_of).split(" ");
    time.replaceChildren(day, el("span", "", " " + clock));
    summary.title = "东方财富 · 沪深京 A 股成交额 " + fmt(amountInYi) + " 亿元，行情可能延迟";
  }

  let requestNo = 0;
  async function loadQuotes(force = false) {
    const request = ++requestNo;
    loadMarket(force);
    $("#reload-quotes").setAttribute("aria-busy", "true");
    $("#quote-time").textContent = "正在更新行情…";
    const symbols = [...indexes, ...(group()?.symbols || [])];
    const rows = await api("/api/quotes?group=" + encodeURIComponent(state.id || "")).catch(() => ({}));
    if (request !== requestNo) return;
    $("#reload-quotes").removeAttribute("aria-busy");
    for (const symbol of symbols) {
      const row = rows[symbol];
      if (row?.name && !state.catalog[symbol]) state.catalog[symbol] = [row.name, ""];
      if (row) state.quotes[symbol] = row;
      else delete state.quotes[symbol];
    }
    const header = $("#indexes");
    header.replaceChildren();
    indexes.forEach((symbol, i) => {
      const q = rows[symbol];
      const box = el("div", "market-index", ["上证指数", "深证成指", "创业板指"][i]);
      box.title = when(q?.as_of);
      box.append(el("b", tone(q?.pct), fmt(q?.price)), el("span", tone(q?.pct), pct(q?.pct)));
      header.append(box);
    });
    const members = group()?.symbols || [];
    const times = members.map(s => rows[s]?.as_of).filter(Boolean).sort();
    const missing = members.filter(s => rows[s]?.price == null).length;
    const stamp = times.length ? when(times.at(-1)) : "暂无报价";
    $("#quote-time").textContent = "腾讯报价 · 新浪分时 · " + stamp + (missing ? " · " + missing + " 只缺数据" : "");
    $("#quote-time").title = "本组最新报价时间，点股票名称查看各自时点";
    renderStocks();
  }

  function matches(symbol, query) {
    const [name, short] = state.catalog[symbol] || [];
    return [symbol, name, short, stockName(symbol)].some(s => s?.toUpperCase().includes(query));
  }

  function visibleSymbols() {
    const query = $("#stock-search").value.trim().toUpperCase();
    const list = (group()?.symbols || []).filter(s => !query || matches(s, query));
    if (!state.sort) return list;
    const value = s => state.sort === "name" ? stockName(s) : state.sort === "code" ? s : state.quotes[s]?.[state.sort];
    return list.sort((a, b) => {
      const x = value(a), y = value(b);
      if (x == null || y == null) return Number(x == null) - Number(y == null);
      return state.direction * (typeof x === "string" ? x.localeCompare(y, "zh-CN") : x - y);
    });
  }

  function renderBreadth(list) {
    const values = list.map(s => state.quotes[s]?.pct).filter(Number.isFinite);
    const box = $("#breadth");
    if (!values.length) return box.replaceChildren();
    const counts = {up: 0, flat: 0, down: 0};
    for (const value of values) counts[tone(value) || "flat"]++;
    drawBreadth(box, counts);
    box.title = "本组有涨跌幅数据的 " + countLabel(values.length);
  }

  function drawBreadth(box, {up, flat, down}) {
    const bar = el("div", "breadth-bar");
    const labels = el("div", "breadth-label");
    for (const [n, text, cls] of [[up, "涨", "up"], [flat, "平", "missing"], [down, "跌", "down"]]) {
      labels.append(el("span", cls, text + " " + n));
      if (n) {
        const portion = el("i", cls);
        portion.style.flexGrow = n;
        bar.append(portion);
      }
    }
    box.replaceChildren(bar, labels);
  }

  const intraday = new Map();
  function minutePrices(symbol, q) {
    const stamp = q.as_of.slice(0, 16);
    if (intraday.get(symbol)?.stamp !== stamp) {
      const data = api("/api/intraday?symbol=" + encodeURIComponent(symbol)).catch(() => null);
      intraday.set(symbol, {stamp, data});
    }
    return intraday.get(symbol).data;
  }

  async function plot(target, symbol, large = false) {
    const q = state.quotes[symbol];
    target.textContent = large ? "加载分时…" : "—";
    const series = q?.as_of && q.price > 0 ? await minutePrices(symbol, q) : null;
    if (!target.isConnected) return;
    if (!series?.points.length || series.date !== q.as_of.slice(0, 10)) {
      target.textContent = large ? "暂无当日分时" : "—";
      return;
    }
    const w = large ? target.clientWidth : 112, h = large ? target.clientHeight - 18 : 30;
    const previous = q.previous_close > 0 ? q.previous_close : null;
    const prices = series.points.map(([, price]) => price);
    if (previous != null) prices.push(previous);
    const min = Math.min(...prices), max = Math.max(...prices);
    const x = minute => (3 + minute / 240 * (w - 6)).toFixed(1);
    const y = price => min === max ? h / 2 : (3 + (max - price) / (max - min) * (h - 6)).toFixed(1);
    const line = series.points.map(([minute, price]) => x(minute) + "," + y(price)).join(" ");
    const [last, price] = series.points.at(-1);
    const area = x(series.points[0][0]) + "," + h + " " + line + " " + x(last) + "," + h;
    const baseline = previous == null ? "" :
      '<path d="M0 ' + y(previous) + 'H' + w + '" stroke="var(--muted)" stroke-dasharray="3 3" opacity=".6"/>';
    target.innerHTML = '<svg class="spark ' + tone(q.pct) + '" viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none" aria-hidden="true">' +
      baseline + '<polygon points="' + area + '" fill="currentColor" opacity=".09"/>' +
      '<polyline points="' + line + '" fill="none" stroke="currentColor" stroke-width="' + (large ? 1.6 : 1.15) +
      '" stroke-linejoin="round"/><circle cx="' + x(last) + '" cy="' + y(price) + '" r="' + (large ? 2.6 : 1.7) + '" fill="currentColor"/></svg>';
    if (large) {
      const axis = el("div", "time-axis");
      axis.append(el("span", "", "09:30"), el("span", "", "11:30 / 13:00"), el("span", "", "15:00"));
      target.append(axis);
    }
  }

  async function plotDaily(target, symbol) {
    target.textContent = "加载日 K…";
    const data = await api("/api/daily?symbol=" + encodeURIComponent(symbol)).catch(() => null);
    if (!target.isConnected) return;
    if (!data?.bars.length) {
      target.textContent = "暂无日 K 数据";
      return;
    }
    const bars = data.bars;
    $("#chart-source").textContent = data.source + " · " + bars.length + " 个交易日";
    const periods = [5, 10, 20];
    const price = v => fmt(v, digits(symbol));
    const prices = bars.flatMap(b => [b.low, b.high, b.ma5, b.ma10, b.ma20]).filter(Number.isFinite);
    const low = Math.min(...prices), high = Math.max(...prices);
    const padding = (high - low) * .06 || high * .01;
    const top = high + padding, span = high - low + 2 * padding;
    const w = 600, h = 212, step = w / bars.length;
    const width = Math.min(step * .68, 12);
    const x = i => (i + .5) * step;
    const y = v => (top - v) / span * h;
    const plot = el("div", "daily-plot");
    const scale = el("div", "price-scale");
    let svg = "";
    for (let i = 0; i <= 4; i++) {
      svg += '<path class="grid-line" d="M0 ' + h * i / 4 + 'H' + w + '"/>';
      scale.append(el("span", "", price(top - span * i / 4)));
    }
    bars.forEach((b, i) => {
      const cls = tone(b.close - b.open) || "missing";
      const body = Math.min(y(b.open), y(b.close));
      const height = Math.max(1, Math.abs(y(b.open) - y(b.close)));
      svg += '<g class="candle ' + cls + '"><path d="M' + x(i) + ' ' + y(b.high) + 'V' + y(b.low) + '"/>' +
        '<rect x="' + (x(i) - width / 2) + '" y="' + body + '" width="' + width + '" height="' + height + '"/></g>';
    });
    for (const n of periods) {
      const points = bars.map((b, i) => b["ma" + n] == null ? "" : x(i) + "," + y(b["ma" + n])).filter(Boolean);
      if (points.length) svg += '<polyline class="ma' + n + '" points="' + points.join(" ") + '"/>';
    }
    plot.innerHTML = '<svg viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none" aria-hidden="true">' + svg + '</svg>';
    const cursor = el("i", "chart-cursor");
    plot.append(cursor);
    plot.tabIndex = 0;
    plot.setAttribute("aria-label", "日 K 线，左右方向键查看各交易日");
    const axis = el("div", "time-axis");
    for (const i of new Set([0, Math.floor(bars.length / 2), bars.length - 1])) {
      axis.append(el("span", "", bars[i].date.slice(5).replace("-", "/")));
    }
    const legend = el("div", "ma-legend");
    const detail = el("div", "candle-detail");
    const area = el("div", "daily-area");
    area.append(plot, scale, axis);
    target.replaceChildren(legend, area, detail);
    let index;
    function inspect(i) {
      i = Math.max(0, Math.min(bars.length - 1, i));
      if (index === i) return;
      index = i;
      const bar = bars[i];
      cursor.style.left = x(i) / w * 100 + "%";
      legend.replaceChildren(...periods.map(n => el("span", "ma" + n, "MA" + n + "  " + price(bar["ma" + n]))));
      detail.replaceChildren(el("time", "", bar.date), el("span", "", "开 " + price(bar.open)),
        el("span", "", "高 " + price(bar.high)), el("span", "", "低 " + price(bar.low)),
        el("span", tone(bar.close - bar.open), "收 " + price(bar.close)));
    }
    const latest = () => inspect(bars.length - 1);
    const point = event => {
      const bounds = plot.getBoundingClientRect();
      inspect(Math.floor((event.clientX - bounds.left) / bounds.width * bars.length));
    };
    plot.onpointerdown = plot.onpointermove = point;
    plot.onpointerleave = event => { if (event.pointerType === "mouse") latest(); };
    plot.onkeydown = event => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      event.preventDefault();
      inspect(index + (event.key === "ArrowLeft" ? -1 : 1));
    };
    latest();
  }

  const visibleCharts = new IntersectionObserver(entries => {
    for (const {target, isIntersecting} of entries) {
      if (!isIntersecting || !target.isConnected) continue;
      visibleCharts.unobserve(target);
      plot(target, target.dataset.symbol);
    }
  }, {root: $(".table-wrap")});

  function chartCell(symbol, q) {
    const cell = el("td", "range-col", "—");
    if (q.as_of && q.price > 0) {
      const button = el("button", "spark-link", "—");
      button.title = "查看" + label(symbol) + "分时 · 虚线为昨收";
      button.setAttribute("aria-label", button.title);
      button.dataset.symbol = symbol;
      button.addEventListener("click", () => quoteDetails(symbol));
      cell.replaceChildren(button);
      visibleCharts.observe(button);
    }
    return cell;
  }

  function selection() {
    const n = state.selected.size;
    $("#selection").hidden = !n;
    $("#selection-count").textContent = "已选 " + n + " 只";
    const visible = $("#stock-rows").children.length;
    $("#select-all").checked = n > 0 && n === visible;
    $("#select-all").indeterminate = n > 0 && n < visible;
  }

  async function moveStock(symbol, to, keyboard = false) {
    const g = group();
    if (!canReorder(g)) return;
    const previous = g.symbols;
    const from = previous.indexOf(symbol);
    if (from === to || from < 0 || to < 0 || to >= previous.length) return;
    const symbols = previous.slice();
    symbols.splice(from, 1);
    symbols.splice(to, 0, symbol);
    await mutate(async () => {
      g.symbols = symbols;
      renderStocks();
      $("#status-text").textContent = "正在同步自选顺序…";
      try {
        const data = await api(groupPath(g, "/order"), "PUT", {previous, symbols});
        updateGroups(data);
        toast("自选顺序已同步到同花顺");
      } catch (error) {
        g.symbols = previous;
        renderStocks();
        error.status = {...(error.status || state.status), cache_stale: true};
        throw error;
      }
    });
    if (keyboard) $("#stock-rows").querySelectorAll(".order-handle")[to]?.focus();
  }

  let drag = null;
  function clearDrag() {
    if (!drag) return;
    window.cancelAnimationFrame(drag.frame);
    drag.row.classList.toggle("dragging", false);
    drag.target?.removeAttribute("data-drop");
    drag = null;
  }

  function previewDrop(event) {
    if (!drag || event.pointerId !== drag.pointerId) return;
    window.cancelAnimationFrame(drag.frame);
    const {clientX: x, clientY: y} = event;
    // 避免在可视区域边缘轻触手柄时误触发滚动和云端排序。
    if (!drag.moved && Math.abs(y - drag.startY) < 5) return;
    drag.moved = true;
    const wrap = $(".table-wrap");
    const hit = document.elementFromPoint(x, y);
    let target = hit?.closest("#stock-rows tr");
    if (hit === wrap && y >= $("#stock-rows").getBoundingClientRect().bottom) {
      target = $("#stock-rows").lastElementChild;
    }
    if (target !== drag.target) {
      drag.target?.removeAttribute("data-drop");
      drag.target = target;
      if (target && target !== drag.row) {
        target.dataset.drop = target.sectionRowIndex < drag.row.sectionRowIndex ? "before" : "after";
      }
    }
    if (!target || event.type !== "pointermove") return;
    // 长列表靠近可视区域边缘时持续滚动，表头固定在顶部。
    const top = $(".table-wrap th").getBoundingClientRect().bottom;
    const bottom = wrap.getBoundingClientRect().bottom;
    const step = y < top + 26 ? -8 : y > bottom - 26 ? 8 : 0;
    if (step) {
      drag.frame = window.requestAnimationFrame(() => {
        const before = wrap.scrollTop;
        wrap.scrollTop += step;
        if (wrap.scrollTop !== before) previewDrop(event);
      });
    }
  }

  function finishDrag(event) {
    if (!drag || (event && event.pointerId !== drag.pointerId)) return;
    const drop = event?.type === "pointerup";
    if (drop) previewDrop(event);
    const {symbol, row, target} = drag;
    clearDrag();
    if (drop && target && target !== row) return moveStock(symbol, target.sectionRowIndex);
    renderStocks();
  }

  function orderHandle(symbol, row, enabled) {
    const handle = draw(el("button", "order-handle"), "grip", 16);
    handle.disabled = !enabled;
    handle.title = manualOrder() ? "拖动或用上下方向键调整顺序，自动同步到同花顺" : "清空搜索并取消列排序后可拖动";
    handle.setAttribute("aria-label", "调整 " + label(symbol) + " 的自选顺序");
    handle.setAttribute("aria-keyshortcuts", "ArrowUp ArrowDown");
    handle.addEventListener("pointerdown", event => {
      if (drag || event.button !== 0 || !event.isPrimary || !canReorder(group())) return;
      event.preventDefault();
      $("#stock-rows").setPointerCapture(event.pointerId);
      drag = {symbol, row, pointerId: event.pointerId, startY: event.clientY};
      row.classList.toggle("dragging", true);
    });
    handle.addEventListener("keydown", event => {
      if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
      event.preventDefault();
      if (event.repeat || drag) return;
      return moveStock(symbol, row.sectionRowIndex + (event.key === "ArrowUp" ? -1 : 1), true);
    });
    return handle;
  }

  function rowFor(symbol, canChangeGroups, canRemove, reorder) {
    const q = state.quotes[symbol] || {};
    const cls = tone(q.pct), precision = digits(symbol);
    const chosen = state.selected.has(symbol);
    const row = el("tr", chosen ? "selected" : "");
    const checkCell = el("td", "check-col");
    const check = el("input");
    check.type = "checkbox";
    check.checked = chosen;
    check.disabled = state.busy;
    check.setAttribute("aria-label", "选择 " + label(symbol) + " " + code(symbol));
    check.addEventListener("change", () => {
      if (check.checked) state.selected.add(symbol);
      else state.selected.delete(symbol);
      row.classList.toggle("selected", check.checked);
      selection();
    });
    if (reorder !== null) checkCell.append(orderHandle(symbol, row, reorder));
    checkCell.append(check);

    const identity = el("td", "identity");
    const button = el("button", "name-link", label(symbol));
    button.title = label(symbol) + " · " + displayCode(symbol) + " · " + when(q.as_of);
    button.append(el("small", "", displayCode(symbol)));
    button.addEventListener("click", () => quoteDetails(symbol));
    identity.append(button);
    const codeCell = el("td", "code-col");
    codeCell.append(el("span", "exchange", exchange(symbol)), el("span", "", code(symbol)));
    const actionCell = el("td", "remove-col");
    const edit = draw(el("button", "edit-groups"), "groups", 15);
    edit.title = "修改分组 · " + label(symbol);
    edit.setAttribute("aria-label", edit.title);
    edit.disabled = !canChangeGroups;
    edit.addEventListener("click", () => editGroups(symbol));
    const remove = draw(el("button", "remove-symbol"), "remove", 15);
    remove.title = "移除 " + label(symbol);
    remove.setAttribute("aria-label", remove.title);
    remove.disabled = !canRemove;
    remove.addEventListener("click", () => removeSymbols([symbol]));
    actionCell.append(edit, remove);
    row.append(checkCell, identity, codeCell, el("td", "price " + cls, fmt(q.price, precision)),
      el("td", "percent " + cls, pct(q.pct)), el("td", "change-col " + cls, signed(q.change, precision)),
      chartCell(symbol, q), el("td", "amount-col muted-value", amount(q.amount)),
      el("td", "turn-col muted-value", q.turnover == null ? "—" : fmt(q.turnover) + "%"), actionCell);
    return row;
  }

  function renderStocks() {
    const g = group();
    // 行情和证券目录可能在拖动途中返回，保留当前行，松手时再重绘。
    if (drag && canReorder(g)) return;
    clearDrag();
    const symbols = g?.symbols || [];
    const visible = visibleSymbols();
    $("#current-group-name").textContent = g?.name || "自选股";
    $("#current-group-name").title = g?.name || "";
    $("#stock-summary").textContent = (visible.length === symbols.length ? "" : visible.length + " / ") + countLabel(symbols.length);
    renderBreadth(symbols);
    for (const b of all("[data-sort]")) {
      if (state.sort === b.dataset.sort) b.parentElement.setAttribute("aria-sort", state.direction === 1 ? "ascending" : "descending");
      else b.parentElement.removeAttribute("aria-sort");
    }
    visibleCharts.disconnect();
    const canChangeGroups = state.groups.some(canEdit);
    const canRemove = canEdit(g);
    const reorder = hasOrder(g) ? canReorder(g) : null;
    $("#stock-rows").replaceChildren(...visible.map(symbol => rowFor(symbol, canChangeGroups, canRemove, reorder)));
    selection();
    $("#empty-state").hidden = visible.length > 0;
    if (!visible.length) {
      $("#empty-state .empty-title").textContent = !g ? "暂无分组" : symbols.length ? "没有匹配的股票" : "分组里还没有股票";
      $("#empty-state p").textContent = !g ? "同步自选后可查看同花顺分组" :
        symbols.length ? "换个代码、名称或拼音首字母试试" : "点击添加股票，支持批量粘贴";
    }
  }

  function detailRow(name, value) {
    const line = el("div", "panel-row");
    line.append(el("span", "", name), el("b", "", value));
    return line;
  }

  function quoteDetails(symbol) {
    const q = state.quotes[symbol] || {};
    const price = v => fmt(v, digits(symbol));
    $("#quote-title").textContent = label(symbol) + " · " + displayCode(symbol);
    $("#quote-price").className = tone(q.pct);
    $("#quote-price").textContent = price(q.price) + "  " + pct(q.pct);
    function showChart(daily) {
      $("#show-intraday").setAttribute("aria-pressed", String(!daily));
      $("#show-daily").setAttribute("aria-pressed", String(daily));
      $("#chart-source").textContent = daily ? "" : "新浪 · 分时";
      const chart = el("div", "chart-view");
      $("#quote-chart").replaceChildren(chart);
      if (daily) plotDaily(chart, symbol);
      else plot(chart, symbol, true);
    }
    $("#show-intraday").onclick = () => showChart(false);
    $("#show-daily").onclick = () => showChart(true);
    showChart(false);
    $("#detail-remove").hidden = !canEdit(group());
    $("#detail-groups").hidden = !state.groups.some(canEdit);
    $("#detail-groups").onclick = () => {
      $("#quote-dialog").close();
      editGroups(symbol);
    };
    $("#detail-remove").onclick = () => {
      $("#quote-dialog").close();
      removeSymbols([symbol]);
    };
    $("#quote-detail").replaceChildren(
      detailRow("昨收 / 今开", price(q.previous_close) + " / " + price(q.open)),
      detailRow("最高 / 最低", price(q.high) + " / " + price(q.low)),
      detailRow("成交额", amount(q.amount)), detailRow("换手率", q.turnover == null ? "—" : fmt(q.turnover) + "%"),
      detailRow("腾讯报价", when(q.as_of)));
    $("#quote-dialog").showModal();
  }

  const terms = () => $("#stock-symbols").value.trim().toUpperCase().split(/[\s,，、;；]+/).filter(Boolean);

  function resolve(query) {
    if (/\.(SH|SZ)$/.test(query)) {
      const etf = query + "ETF";
      if (state.catalog[etf] || group()?.symbols.includes(etf)) return etf;
    }
    if (/^[A-Z0-9_-]{1,20}\.[A-Z]{2,8}$/.test(query)) return query;
    const exact = Object.keys(state.catalog).filter(s => code(s) === query || stockName(s).toUpperCase() === query || state.catalog[s][1] === query);
    return exact.length === 1 ? exact[0] : null;
  }

  function toggleBasket(symbol) {
    if (state.basket.has(symbol)) state.basket.delete(symbol);
    else state.basket.add(symbol);
    $("#stock-symbols").value = "";
    candidates();
    $("#stock-symbols").focus();
  }

  function candidates() {
    const g = group();
    if (!g) return;
    const queries = terms();
    const query = queries[0];
    const box = $("#candidates");
    const basket = $("#basket");
    box.replaceChildren();
    basket.replaceChildren();
    const help = $("#add-help");
    help.textContent = "支持粘贴多只代码，用空格或逗号分隔";
    let symbols = [];
    if (queries.length > 1) {
      const resolved = queries.map(resolve);
      symbols = [...new Set(resolved.filter(Boolean))];
      if (resolved.includes(null)) help.textContent = "未识别或存在同码，请补全市场后缀或分开搜索";
    } else if (query) {
      const found = Object.keys(state.catalog).filter(s => matches(s, query));
      const exact = resolve(query);
      if (exact) found.unshift(exact);
      symbols = [...new Set(found)].slice(0, 30);
      if (!symbols.length) help.textContent = "没有匹配的标的，可输入完整代码，如 600519.SH";
    }
    for (const symbol of symbols) {
      const exists = g.symbols.includes(symbol);
      const picked = state.basket.has(symbol);
      const item = el("button", "candidate" + (picked ? " picked" : ""));
      item.type = "button";
      item.append(el("span", "truncate", label(symbol)), el("span", "", displayCode(symbol)));
      item.append(exists ? el("span", "", "已在组内") : draw(el("span"), picked ? "check" : "plus", 16));
      item.disabled = exists;
      item.addEventListener("click", () => toggleBasket(symbol));
      box.append(item);
    }
    for (const s of state.basket) {
      const chip = el("button", "", stockName(s) || displayCode(s));
      chip.type = "button";
      chip.append(draw(el("span"), "close", 12));
      chip.addEventListener("click", () => toggleBasket(s));
      basket.append(chip);
    }
    $("#confirm-add").textContent = state.basket.size ? "添加已选 " + countLabel(state.basket.size) : "确认添加";
  }

  let etfsLoaded = false;
  function showAdd() {
    if (!canEdit(group())) return;
    $("#add-title").textContent = "添加到同花顺「" + group().name + "」";
    $("#stock-symbols").value = "";
    state.basket.clear();
    candidates();
    $("#add-dialog").showModal();
    if (!etfsLoaded) {
      api("/api/etfs").then(items => {
        etfsLoaded = Object.keys(items).length > 0;
        Object.assign(state.catalog, items);
        if ($("#add-dialog").open) candidates();
        renderStocks();
      }).catch(() => toast("ETF 目录未更新，仍可输入完整代码", "error"));
    }
  }

  function addSymbols(event) {
    event.preventDefault();
    const g = group();
    if (!canEdit(g)) return;
    const symbols = [...new Set([...state.basket, ...terms().map(resolve)])];
    if (!symbols.length || symbols.includes(null)) {
      $("#add-help").textContent = "请选择搜索结果，或输入带市场后缀的代码";
      return;
    }
    $("#add-dialog").close();
    return mutate(async () => {
      const data = await api(groupPath(g, "/symbols"), "POST", {symbols});
      apply(data);
      toast(data.added_count ? "已添加 " + data.added_count + " 只股票并保存到同花顺" : "未确认到新增股票");
    });
  }

  function editGroups(symbol, stockLabel = label(symbol)) {
    if (state.busy || !cloudReady()) return;
    const changes = new Map();
    const save = $("#save-membership");
    const summary = $("#membership-summary");
    const input = $("#membership-name");
    input.value = "";
    function updateSummary() {
      const name = input.value.trim();
      if (name && state.groups.some(g => g.name === name)) {
        save.disabled = true;
        summary.textContent = "已有同名分组，请清空名称后直接勾选";
        return;
      }
      const added = [...changes.values()].filter(Boolean).length;
      const removed = changes.size - added;
      save.disabled = !changes.size && !name;
      summary.textContent = [name && "新建并加入 1 组", added && "加入 " + added + " 组",
        removed && "移出 " + removed + " 组"].filter(Boolean).join(" · ");
    }
    input.oninput = updateSummary;
    updateSummary();
    $("#membership-stock").textContent = stockLabel + " · " + displayCode(symbol);
    const list = $("#membership-list");
    list.replaceChildren();
    for (const g of state.groups) {
      const row = el("label", "membership");
      const check = el("input", "group-check");
      check.type = "checkbox";
      const selected = g.symbols.includes(symbol);
      check.checked = selected;
      check.disabled = !canEdit(g);
      check.addEventListener("change", () => {
        if (check.checked === selected) changes.delete(g.id);
        else changes.set(g.id, check.checked);
        updateSummary();
      });
      row.append(check, el("span", "truncate", g.name));
      if (g.readonly || g.id === state.id) row.append(el("small", "", g.readonly ? "只读" : "当前分组"));
      list.append(row);
    }
    $("#membership-form").onsubmit = event => {
      event.preventDefault();
      const name = input.value.trim();
      if (save.disabled || state.busy || !cloudReady()) return;
      $("#membership-dialog").close();
      return mutate(async () => {
        if (name) {
          const target = await createGroup(name);
          if (!editable(target)) return toast("未确认可编辑的新分组，未修改股票归属，请同步后核对", "error");
          changes.set(target.id, true);
        }
        const path = "/api/symbols/" + encodeURIComponent(symbol) + "/groups";
        try {
          apply(await api(path, "PATCH", {changes: Object.fromEntries(changes)}));
        } catch (error) {
          if (name) error.message = "已创建「" + name + "」，请同步后核对股票归属。" + error.message;
          throw error;
        }
        toast("已在同花顺更新 " + stockLabel + " 的分组");
      });
    };
    $("#membership-dialog").showModal();
  }

  function removeSymbols(symbols) {
    const g = group();
    if (!canEdit(g) || !symbols.length) return;
    const target = symbols.length === 1 ? label(symbols[0]) + " " + displayCode(symbols[0]) : countLabel(symbols.length) + "股票";
    if (!window.confirm("从「" + g.name + "」移除 " + target + "？\n此操作会立即同步到同花顺。")) return;
    return mutate(async () => {
      if (await removeFromCloud(g, symbols)) toast("已从「" + g.name + "」移除 " + countLabel(symbols.length));
    });
  }

  async function removeFromCloud(g, symbols) {
    apply(await api(groupPath(g, "/symbols"), "DELETE", {symbols}));
    const saved = state.groups.find(item => item.id === g.id);
    if (saved && symbols.every(s => !saved.symbols.includes(s))) return true;
    toast("同花顺未确认全部移除，请同步后核对", "error");
    return false;
  }

  function newGroup(copy) {
    if (state.busy || !cloudReady()) return;
    const from = copy ? group() : null;
    $("#group-form").dataset.sourceId = from?.id || "";
    $("#group-title").textContent = from ? "复制到新云端分组" : "新建云端分组";
    $("#group-hint").textContent = from
      ? "在同花顺新建分组，复制「" + from.name + "」中的 " + countLabel(from.symbols.length) + "股票。原分组保持不变。"
      : "新分组会同步到同花顺";
    $("#save-group").textContent = from ? "创建并复制" : "创建";
    $("#group-name").value = "";
    $("#group-dialog").showModal();
  }

  async function createGroup(name) {
    const data = await api("/api/groups", "POST", {name});
    const target = data.groups.find(g => g.name === name && !state.groups.some(old => old.id === g.id));
    apply(data, target?.id);
    return target;
  }

  function saveGroup(event) {
    event.preventDefault();
    const sourceId = $("#group-form").dataset.sourceId;
    const name = $("#group-name").value.trim();
    if (!name || state.busy || !cloudReady()) return;
    $("#group-dialog").close();
    return mutate(async () => {
      const target = await createGroup(name);
      drawer(false);
      if (!target) return toast("同花顺未返回新分组，请同步自选后核对", "error");
      if (sourceId) {
        const source = state.groups.find(g => g.id === sourceId);
        if (!source || !editable(target)) {
          return toast("已建组，无法确认来源或目标，未复制股票", "error");
        }
        if (source.symbols.length) {
          await transferSymbols(target, source.symbols);
          return;
        }
      }
      toast("已在同花顺创建「" + name + "」");
    });
  }

  function deleteGroup() {
    const g = group();
    if (!canEdit(g) || g.ths_id === "__selfstock__") return;
    if (!window.confirm("从同花顺删除「" + g.name + "」？其他设备也将同步删除该分组。")) return;
    return mutate(async () => {
      apply(await api(groupPath(g), "DELETE"));
      if (state.groups.some(item => item.id === g.id)) return toast("同花顺未确认删除，请同步后核对", "error");
      toast("已删除「" + g.name + "」");
    });
  }

  function transfer(move) {
    const options = state.groups.filter(g => g.id !== state.id && editable(g));
    if (!options.length) return toast("没有其他可编辑的分组", "error");
    const selectBox = $("#destination");
    selectBox.replaceChildren();
    for (const g of options) {
      const option = el("option", "", g.name);
      option.value = g.id;
      selectBox.append(option);
    }
    $("#transfer-form").dataset.move = move ? "1" : "";
    $("#transfer-title").textContent = (move ? "移动 " : "复制 ") + countLabel(state.selected.size) + "到其他分组";
    $("#transfer-hint").textContent = "云端分组的修改立即同步到同花顺。" + (move ? "目标组确认包含全部标的后，将从「" + group().name + "」移除。" : "");
    $("#transfer-dialog").showModal();
  }

  function submitTransfer(event) {
    event.preventDefault();
    const target = state.groups.find(g => g.id === $("#destination").value);
    const from = group();
    const move = $("#transfer-form").dataset.move;
    if (!canEdit(target) || target === from || (move && !canEdit(from))) return;
    const symbols = [...state.selected];
    if (!symbols.length) return;
    $("#transfer-dialog").close();
    return mutate(() => transferSymbols(target, symbols, move ? from : null));
  }

  async function transferSymbols(target, symbols, from) {
    const added = await api(groupPath(target, "/symbols"), "POST", {symbols});
    // 全部重复时接口只返回缓存，不能凭缓存确认复制成功或移除来源组的股票。
    const result = added.added_count === 0 ? await api("/api/refresh", "POST") : added;
    const saved = result.groups.find(g => g.id === target.id);
    apply(result);
    if (!symbols.every(s => saved?.symbols.includes(s))) {
      toast("目标组未确认全部标的，来源组已保留", "error");
      return;
    }
    if (from && !await removeFromCloud(from, symbols)) return;
    toast((from ? "已移动到" : "已复制到") + "同花顺「" + target.name + "」");
  }

  // 复盘链接只定位一只证券，分组变更始终由用户在弹窗中确认。
  let requestedSymbol = /^#groups=(\d{6}\.(?:SH|SZ|BJ))$/.exec(window.location.hash)?.[1];
  function openRequestedStock() {
    if (!requestedSymbol || !cloudReady()) return;
    const symbol = requestedSymbol;
    requestedSymbol = null;
    const aliases = {SH: ["KC", "KCB"], SZ: ["CYB"]};
    const variants = [symbol, ...(aliases[market(symbol)] || []).map(suffix => code(symbol) + "." + suffix)];
    const existing = variants.find(s => state.groups.some(g => g.symbols.includes(s)));
    const target = existing || variants.find(s => state.catalog[s]) || symbol;
    editGroups(target, stockName(symbol) || label(target));
  }

  async function refresh(initial = false) {
    if (state.busy || state.syncing || !state.status.configured) return;
    state.syncing = true;
    controls();
    $("#refresh-button").setAttribute("aria-busy", "true");
    $("#status-text").textContent = "正在同步自选…";
    try {
      const data = await api("/api/refresh", "POST");
      if (initial && JSON.stringify(data.groups) === JSON.stringify(state.groups)) {
        state.status = data.status;
      } else {
        apply(data);
      }
      if (!initial) toast("已同步同花顺自选");
    } catch (error) {
      state.status = {...(error.status || state.status), cache_stale: true};
      toast(error.message, "error");
    } finally {
      state.syncing = false;
      $("#refresh-button").removeAttribute("aria-busy");
      renderStatus();
      controls();
      openRequestedStock();
    }
  }

  function setTheme(mode) {
    document.documentElement.dataset.theme = mode;
    draw($("#theme-toggle"), mode === "dark" ? "sun" : "moon");
    $("#theme-toggle").title = mode === "dark" ? "切换浅色模式" : "切换深色模式";
  }

  function bindEvents() {
    on("#theme-toggle", "click", () => {
      const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      setTheme(theme);
      window.localStorage.setItem("omg-ths-theme", theme);
    });
    on("#refresh-button", "click", () => refresh());
    on("#reload-quotes", "click", () => { intraday.clear(); loadQuotes(true); });
    on("#new-group", "click", () => newGroup(false));
    on("#group-form", "submit", saveGroup);
    on("#copy-group", "click", () => newGroup(true));
    on("#delete-group", "click", deleteGroup);
    on("#more-toggle", "click", () => $("#group-actions").hidden = !$("#group-actions").hidden);
    on("#show-groups", "click", () => drawer(true));
    on("#scrim", "click", () => drawer(false));
    on("#show-add", "click", showAdd);
    on("#stock-symbols", "input", candidates);
    on("#stock-form", "submit", addSymbols);
    on("#stock-rows", "pointermove", previewDrop);
    on("#stock-rows", "pointerup", finishDrag);
    on("#stock-rows", "pointercancel", finishDrag);
    on("#stock-rows", "lostpointercapture", finishDrag);
    on("#stock-search", "input", () => {
      state.selected.clear();
      $(".table-wrap").scrollTop = 0;
      renderStocks();
    });
    on("#select-all", "change", () => {
      state.selected = new Set($("#select-all").checked ? visibleSymbols() : []);
      renderStocks();
    });
    on("#clear-selection", "click", () => { state.selected.clear(); renderStocks(); });
    on("#batch-copy", "click", () => transfer(false));
    on("#batch-move", "click", () => transfer(true));
    on("#transfer-form", "submit", submitTransfer);
    on("#batch-remove", "click", () => removeSymbols([...state.selected]));
    for (const btn of all("[data-sort]")) {
      btn.addEventListener("click", () => {
        const key = btn.dataset.sort;
        const first = key === "name" || key === "code" ? 1 : -1;
        state.direction = state.sort !== key ? first : state.direction === first ? -first : 0;
        state.sort = state.direction ? key : "";
        $(".table-wrap").scrollTop = 0;
        renderStocks();
      });
    }
    for (const button of all("[data-close]")) {
      button.addEventListener("click", () => button.closest("dialog").close());
    }
    document.addEventListener("click", event => {
      if (!event.target.closest("#more-toggle")) $("#group-actions").hidden = true;
    });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape") {
        finishDrag();
        if ($("#add-dialog").open) $("#add-dialog").close();
        $("#group-actions").hidden = true;
        drawer(false);
      }
      if (event.key === "/" && !event.target.closest("dialog, input, select")) {
        event.preventDefault();
        $("#stock-search").focus();
      }
    });
  }

  async function init() {
    all("[data-icon]").forEach(node => draw(node, node.dataset.icon, node.dataset.icon === "info" ? 13 : 16));
    setTheme(window.localStorage.getItem("omg-ths-theme") || "dark");
    bindEvents();
    state.busy = true;
    controls();
    try {
      const [status, data] = await Promise.all([api("/api/status"), api("/api/groups")]);
      apply({groups: status.cache_stale ? [] : data.groups, status});
      const catalog = api("/api/catalog").then(items => {
        Object.assign(state.catalog, items);
        renderStocks();
        if ($("#add-dialog").open) candidates();
      }).catch(() => toast("本地证券目录未载入", "error"));
      if (requestedSymbol) await catalog;
    } catch (error) {
      $("#status-text").textContent = "载入失败";
      toast(error.message, "error");
    } finally {
      state.busy = false;
      controls();
      renderGroups();
    }
    if (state.status.configured) await refresh(true);
  }

  init();
})();
