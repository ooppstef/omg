const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { Element } = require("./dom");

const html = fs.readFileSync(path.join(__dirname, "../stocks/templates/daily_review.html"), "utf8");
const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].find(m => m[1].includes("stock-chart-dialog"))[1];

function openChart(charts, symbol, chartKey) {
  const document = new Element();
  document.body = new Element();
  document.createElement = () => new Element();
  document.getElementById = id => id === "stock-chart-data" ? { textContent: JSON.stringify(charts) } : null;
  vm.runInNewContext(script, { document });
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
