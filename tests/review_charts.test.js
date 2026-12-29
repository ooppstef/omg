const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { Element } = require("./dom");

const html = fs.readFileSync(path.join(__dirname, "../stocks/templates/daily_review.html"), "utf8");
const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].find(m => m[1].includes("stock-chart-dialog"))[1];

function openChart(charts, symbol, chartKey, { document = new Element(), ...globals } = {}) {
  document.body = new Element();
  document.createElement = tag => Object.assign(new Element(), { tagName: tag });
  document.getElementById = id => id === "stock-chart-data" ? { textContent: JSON.stringify(charts) } : null;
  vm.runInNewContext(script, { document, ...globals });
  const link = { dataset: { code: symbol.split(".")[0], symbol, chartKey }, textContent: symbol };
  document.events.click({ target: { closest: () => link }, preventDefault() {} });
  return document.body.children[0];
}

test("高亮个股缺图也能去工作台，指数没有分组入口", () => {
  for (const symbol of ["000001.SZ", "300340.SZ", "688001.SH", "920001.BJ"]) {
    const link = openChart({}, symbol).querySelector(".stock-groups");
    assert.equal(link.hidden, false);
    assert.equal(link.hash, "groups=" + symbol);
  }
  const index = openChart({}, "000001.SH", "000001.SH").querySelector(".stock-groups");
  assert.equal(index.hidden, true);
  assert.equal(index.hash, "");
});

test("日 K 切换交易日时更新涨跌幅与颜色，缺失时用短横线", () => {
  const bars = [
    { date: "2026-12-22", open: 10, close: 10, low: 10, high: 10, pct: null },
    { date: "2026-12-23", open: 10, close: 10, low: 10, high: 10, pct: 0 },
    { date: "2026-12-24", open: 9.6, close: 9.74, low: 9.5, high: 9.8, pct: -2.6 },
    { date: "2026-12-25", open: 10.2, close: 10.11, low: 10, high: 10.3, pct: 3.8 },
  ];
  const entry = { code: "002439", symbol: "002439.SZ", daily: { bars } };
  const view = openChart({ "002439": entry }, entry.symbol).querySelector(".stock-chart-view");
  const canvas = view.querySelectorAll(".stock-chart-canvas")[0];
  const detail = view.querySelectorAll(".stock-detail")[0];
  for (const [text, tone] of [["+3.80%", "up"], ["-2.60%", "down"], ["0.00%", ""], ["—", ""]]) {
    const change = detail.children[5];
    assert.equal(change.textContent, "涨跌幅 " + text);
    assert.equal(change.className || "", tone);
    canvas.onkeydown({ key: "ArrowLeft", preventDefault() {} });
  }
});

test("日 K 成交额刻度区分缺失、零和有效金额", () => {
  for (const [amount, expected] of [[null, "—"], [0, "0元"], [120000000, "1.20亿元"]]) {
    const bar = { date: "2026-12-25", open: 10, close: 11, low: 9, high: 12, amount };
    const entry = { code: "600000", symbol: "600000.SH", daily: { bars: [bar] } };
    const dialog = openChart({ "600000": entry }, entry.symbol);
    const view = dialog.querySelector(".stock-chart-view");
    const scale = view.querySelectorAll(".stock-amount-scale")[0];
    assert.equal(scale.children[1].textContent, expected);
    assert.equal(view.querySelectorAll(".stock-detail")[0].children.at(-1).textContent, "成交额 " + expected);
  }
});

test("同码不同市场按交易所打开，缺少指数时不借用个股图表", () => {
  const bank = { code: "000001", symbol: "000001.SZ", name: "平安银行" };
  const index = { code: "000001", symbol: "000001.SH", name: "上证指数" };
  const charts = { "000001": bank, "000001.SH": index };
  const title = (symbol, key) => openChart(charts, symbol, key).querySelector("#stock-chart-title").textContent;
  assert.equal(title(index.symbol, index.symbol), index.name);
  assert.equal(title(bank.symbol), bank.name);
  delete charts["000001.SH"];
  assert.equal(title(index.symbol, index.symbol), index.symbol);
});

async function clickGroups(fetch) {
  const document = new Element();
  const calls = [];
  const window = { open: (...args) => { calls.push(args); return {}; }, location: {} };
  const dialog = openChart({}, "002439.SZ", undefined, { document, window, fetch, setTimeout() {} });
  const groups = dialog.querySelector(".stock-groups");
  groups.href = "http://127.0.0.1:9123/#" + groups.hash;
  groups.fire("click");
  await new Promise(setImmediate);
  const notice = dialog.children.find(node => node.className === "groups-notice");
  return { calls, notice };
}

test("管理分组点击：工作台已启动时直接打开", async () => {
  const probes = [];
  const { calls, notice } = await clickGroups(async url => {
    probes.push(url);
    return { ok: true, text: async () => "omg-ths-web" };
  });
  assert.deepEqual(probes, ["http://127.0.0.1:9123/workbench-ping"]);
  assert.deepEqual(calls, [["http://127.0.0.1:9123/#groups=002439.SZ", "_blank"]]);
  assert.equal(notice.hidden, true);
});

test("管理分组点击：工作台未启动时显示命令行启动提示", async () => {
  for (const fetch of [
    async () => { throw new Error("down"); },
    async () => ({ ok: false, status: 404, text: async () => "omg-ths-web" }),
    async () => ({ ok: true, text: async () => "other" }),
  ]) {
    const { calls, notice } = await clickGroups(fetch);
    assert.equal(calls.length, 0);
    assert.equal(notice.hidden, false);
    assert.match(notice.innerHTML, /本机工作台未启动/);
    assert.match(notice.innerHTML, /omg web/);
  }
});
