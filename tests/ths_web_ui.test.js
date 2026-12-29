const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { Element } = require("./dom");

const source = fs.readFileSync(path.join(__dirname, "../stocks/ths_web_assets/app.js"), "utf8");

const ready = { configured: true, cache_stale: false, auth_mode: "password" };
const cloud = { id: "cloud", ths_id: "0_1", name: "云端", readonly: false, symbols: ["600519.SH"] };
const other = { id: "other", ths_id: "0_2", name: "关注", readonly: false, symbols: ["600519.SH"] };
const ok = (data) => ({ ok: true, status: 200, json: async () => ({ ok: true, data }) });

async function workbench({ status = ready, groups = [cloud, other], confirm = () => true, sync, mutate, market, hash = "", catalog = {} } = {}) {
  const document = new Element();
  document.documentElement = new Element();
  document.createElement = () => new Element();
  const calls = [];
  let initial = true;
  vm.runInNewContext(source, {
    document,
    IntersectionObserver: class { observe() {} disconnect() {} },
    window: {
      location: { hash },
      localStorage: { getItem() { return null; }, setItem() {} },
      setTimeout() {},
      cancelAnimationFrame() {},
      confirm,
    },
    fetch: async (url, options) => {
      if (url === "/api/status") return ok(status);
      if (url === "/api/market") return ok(market ? market() : null);
      if (url === "/api/catalog") return ok(catalog);
      if (url === "/api/etfs" || url.startsWith("/api/quotes?")) return ok({});
      if (url === "/api/groups" && !options.method) return ok({ groups: structuredClone(groups) });
      if (initial && url === "/api/refresh" && options.method === "POST") {
        initial = false;
        return sync ? sync() : ok({ groups, status });
      }
      calls.push({ url, options });
      return mutate(url, options);
    },
  });
  await new Promise(setImmediate);
  const find = (selector) => document.querySelector(selector);
  return {
    find, calls, document,
    remove: () => find("#stock-rows").querySelectorAll(".remove-symbol")[0],
    select: (id) => find("#group-list").children.find((button) => button.dataset.groupId === id).fire("click"),
  };
}

const selfStocks = {
  id: "ths:own", ths_id: "__selfstock__", name: "我的自选",
  symbols: ["000001.ZS", "000001.SZ", "510300.SHETF"],
};

function startDrag(page, from, to, distance = (to - from) * 37) {
  const rows = page.find("#stock-rows");
  rows.children.forEach((row, index) => { row.sectionRowIndex = index; });
  rows.setPointerCapture = () => {};
  page.document.elementFromPoint = () => ({ closest: () => rows.children[to] });
  page.find(".table-wrap").getBoundingClientRect = () => ({ bottom: 500 });
  page.find(".table-wrap th").getBoundingClientRect = () => ({ bottom: 40 });
  const pointer = { pointerId: 1, button: 0, isPrimary: true, clientY: 130, preventDefault() {} };
  rows.querySelectorAll(".order-handle")[from].events.pointerdown({...pointer, clientY: pointer.clientY - distance});
  rows.events.pointermove({ ...pointer, type: "pointermove" });
  return (type = "pointerup") => rows.events[type]({ ...pointer, type });
}

test("拖动只在松手时提交一次顺序，提交期间不重放，保留市场和滚动位置", async () => {
  let finish;
  const page = await workbench({
    groups: [selfStocks],
    mutate: () => new Promise(resolve => { finish = resolve; }),
  });
  const rows = page.find("#stock-rows");
  const symbols = ["000001.SZ", "510300.SHETF", "000001.ZS"];
  page.find(".table-wrap").scrollTop = 125;
  page.find("#show-add").fire("click");
  page.find("#add-dialog").close();
  const drop = startDrag(page, 0, 2);
  // 延迟返回的 ETF 目录不能中断拖动。
  await new Promise(setImmediate);
  assert.equal(rows.children[2].dataset.drop, "after");
  assert.equal(page.calls.length, 0);
  const pending = drop();
  await drop("lostpointercapture");
  assert.ok(rows.querySelectorAll(".order-handle").every(b => b.disabled));
  assert.equal(page.calls.length, 1);
  const {url, options} = page.calls[0];
  assert.equal(url, "/api/groups/ths%3Aown/order");
  assert.equal(options.method, "PUT");
  assert.deepEqual(JSON.parse(options.body), {previous: selfStocks.symbols, symbols});
  finish(ok({groups: [{...selfStocks, symbols}], status: ready}));
  await pending;
  assert.equal(page.find(".table-wrap").scrollTop, 125);
  assert.deepEqual(rows.querySelectorAll(".exchange").map(b => b.textContent), ["SZ", "SH", "ZS"]);
  assert.match(page.find("#toast-region").children.at(-1).textContent, /已同步到同花顺/);
});

test("原位释放、取消拖动、搜索和自定义分组均不写入", async () => {
  const page = await workbench({groups: [selfStocks, other]});
  const handles = () => page.find("#stock-rows").querySelectorAll(".order-handle");
  await startDrag(page, 0, 0)();
  await startDrag(page, 0, 1, 1)();
  await startDrag(page, 2, 0)("pointercancel");
  const escape = startDrag(page, 1, 2);
  page.document.events.keydown({key: "Escape"});
  await escape();
  page.find("#stock-search").value = "000001";
  page.find("#stock-search").fire("input");
  assert.equal(handles().length, 2);
  assert.ok(handles().every(b => b.disabled));
  await startDrag(page, 0, 1)();
  page.select(other.id);
  assert.equal(handles().length, 0);
  assert.equal(page.calls.length, 0);
});

test("排序写入结果未知时回到原序并暂停编辑，重新同步后以云端为准", async () => {
  const page = await workbench({
    groups: [selfStocks],
    mutate(url) {
      if (url === "/api/refresh") return ok({groups: [selfStocks], status: ready});
      throw new Error("连接中断");
    },
  });
  const rows = page.find("#stock-rows");
  await startDrag(page, 2, 0)();
  assert.deepEqual(rows.querySelectorAll(".exchange").map(b => b.textContent), ["ZS", "SZ", "SH"]);
  assert.equal(page.remove().disabled, true);
  assert.equal(rows.querySelectorAll(".order-handle")[0].disabled, true);
  assert.match(page.find("#toast-region").children.at(-1).textContent, /连接中断/);
  await page.find("#refresh-button").fire("click");
  assert.equal(rows.querySelectorAll(".order-handle")[0].disabled, false);
});

test("全市场概况独立于分组，手动刷新更新成交额，缺数据不保留旧值", async () => {
  const snapshot = { up: 4200, flat: 82, down: 987, as_of: "2026-12-21T14:59:00+08:00" };
  const results = [{ ...snapshot, amount: 1368e9 }, { ...snapshot, amount: 920e9 }, null];
  const page = await workbench({ market: () => results.shift() });
  const labels = () => page.find("#market-breadth").querySelectorAll(".breadth-label")[0].children.map(el => el.textContent);
  assert.deepEqual(labels(), ["涨 4200", "平 82", "跌 987"]);
  assert.equal(page.find("#market-amount").textContent, "1.37 万亿");
  page.select("other");
  await new Promise(setImmediate);
  assert.equal(results.length, 2);
  page.find("#reload-quotes").fire("click");
  await new Promise(setImmediate);
  assert.equal(page.find("#market-amount").textContent, "9200 亿");
  page.find("#reload-quotes").fire("click");
  await new Promise(setImmediate);
  assert.equal(page.find("#market-amount").textContent, "—");
  assert.equal(page.find("#market-breadth").querySelectorAll(".breadth-label").length, 0);
  assert.equal(page.find("#stock-rows").children.length, 1);
});

test("旧市场概况响应不能覆盖较新的响应", async () => {
  const snapshot = { up: 4200, flat: 82, down: 987, as_of: "2026-12-21T14:59:00+08:00" };
  const pending = [];
  let requests = 0;
  const page = await workbench({
    market: () => {
      requests += 1;
      if (requests === 1) return { ...snapshot, amount: 1368e9 };
      return new Promise(resolve => pending.push(resolve));
    },
  });
  assert.equal(requests, 1);

  page.find("#reload-quotes").fire("click");
  page.find("#reload-quotes").fire("click");
  assert.equal(pending.length, 2);
  pending[1]({ ...snapshot, amount: 920e9 });
  await new Promise(setImmediate);
  assert.equal(page.find("#market-amount").textContent, "9200 亿");

  pending[0]({ ...snapshot, amount: 1368e9 });
  await new Promise(setImmediate);
  assert.equal(page.find("#market-amount").textContent, "9200 亿");
});

test("写入失败后切换云端分组仍禁止编辑，刷新成功后恢复", async () => {
  const page = await workbench({
    mutate: async (url) => url === "/api/refresh"
      ? ok({ groups: [cloud, other], status: ready })
      : {
        ok: false, status: 400,
        json: async () => ({ ok: false, error: "写入结果未知", status: { ...ready, cache_stale: true } }),
      },
  });
  assert.equal(page.remove().disabled, false);
  await page.remove().fire("click");
  assert.equal(page.remove().disabled, true);
  assert.equal(page.find("#confirm-add").disabled, true);
  assert.equal(page.find("#save-group").disabled, true);
  assert.equal(page.find("#refresh-button").disabled, false);
  await page.remove().fire("click");
  assert.equal(page.calls.length, 1);
  page.select("other");
  assert.equal(page.remove().disabled, true);
  assert.equal(page.find("#confirm-add").disabled, true);
  page.select("cloud");
  await page.find("#refresh-button").fire("click");
  assert.equal(page.remove().disabled, false);
});

test("只读分组不能通过按钮或提交事件修改", async () => {
  const page = await workbench({ groups: [{ ...cloud, readonly: true }] });
  assert.equal(page.remove().disabled, true);
  assert.equal(page.find("#stock-rows").querySelectorAll(".edit-groups")[0].disabled, true);
  assert.equal(page.find("#confirm-add").disabled, true);
  assert.equal(page.find("#delete-group").disabled, true);
  page.find("#stock-symbols").value = "000001.SZ";
  await page.find("#stock-form").fire("submit");
  await page.remove().fire("click");
  await page.find("#delete-group").fire("click");
  assert.equal(page.calls.length, 0);
});

test("未配置凭据时所有分组只读，不进行自动同步", async () => {
  const page = await workbench({ status: { ...ready, configured: false } });
  assert.equal(page.remove().disabled, true);
  assert.equal(page.find("#save-group").disabled, true);
  page.find("#group-name").value = "新组";
  await page.find("#group-form").fire("submit");
  assert.equal(page.calls.length, 0);
  page.select("other");
  assert.equal(page.remove().disabled, true);
  assert.equal(page.find("#copy-group").disabled, true);
  assert.equal(page.find("#batch-copy").disabled, true);
  assert.equal(page.find("#refresh-button").disabled, true);
});

test("启动时读取其他端更新，失败时仅可查看缓存", async () => {
  const updated = { ...cloud, name: "新名称", symbols: ["600519.SH", "000001.SZ"] };
  const page = await workbench({ sync: () => ok({ groups: [updated], status: ready }) });
  assert.equal(page.find("#current-group-name").textContent, "新名称");
  assert.equal(page.find("#stock-rows").children.length, 2);
  const offline = await workbench({ sync: () => { throw new Error("同步失败"); } });
  assert.equal(offline.remove().disabled, true);
  assert.equal(offline.find("#new-group").disabled, true);
  assert.equal(offline.find("#refresh-button").disabled, false);
});

test("整组复制确认新建的云端组后，再写入刚回读的来源股票", async () => {
  const changed = { ...cloud, symbols: ["510300.SHETF"] };
  const page = await workbench({
    groups: [cloud],
    mutate: url => ok({
      groups: [changed, { ...other, symbols: url === "/api/groups" ? [] : changed.symbols }],
      status: ready,
    }),
  });
  page.find("#copy-group").fire("click");
  assert.equal(page.calls.length, 0);
  page.find("#group-name").value = other.name;
  await page.find("#group-form").fire("submit");
  assert.deepEqual(page.calls.map(c => c.url), ["/api/groups", "/api/groups/other/symbols"]);
  assert.deepEqual(JSON.parse(page.calls[1].options.body), { symbols: ["510300.SHETF"] });
  assert.equal(page.find("#current-group-name").textContent, other.name);
});

test("同花顺未返回新分组时不继续复制股票", async () => {
  const page = await workbench({ mutate: () => ok({ groups: [cloud], status: ready }) });
  page.find("#copy-group").fire("click");
  page.find("#group-name").value = "新组";
  await page.find("#group-form").fire("submit");
  assert.equal(page.calls.length, 1);
  assert.match(page.find("#toast-region").children.at(-1).textContent, /未返回新分组/);
});

test("按服务端确认数提示，旧页面重复提交不提示已保存", async () => {
  const updated = { ...cloud, symbols: [...cloud.symbols, "000001.SZ", "000001.ZS"] };
  async function submit(added_count) {
    const page = await workbench({
      mutate: async () => ok({ groups: [updated], status: ready, added_count }),
    });
    page.find("#stock-symbols").value = "600519.SH 000001.sz 000001.SZ";
    await page.find("#stock-form").fire("submit");
    return page.find("#toast-region").children.at(-1).textContent;
  }
  assert.equal(await submit(1), "已添加 1 只股票并保存到同花顺");
  assert.equal(await submit(0), "未确认到新增股票");
});

test("修改分组允许同一只 ETF 加入多个组，仅提交真正变动，保留市场后缀", async () => {
  const etfs = { ...cloud, symbols: ["510300.SHETF", "159949.SZETF"] };
  const own = { id: "self", ths_id: "__selfstock__", name: "我的自选", symbols: [] };
  const locked = { id: "dynamic", ths_id: "0_3", name: "动态", symbols: ["510300.SHETF"], readonly: true };
  const page = await workbench({
    groups: [etfs, other, own, locked],
    mutate: () => ok({ groups: [etfs, { ...other, symbols: [...other.symbols, "510300.SHETF"] },
      { ...own, symbols: ["510300.SHETF"] }, locked], status: ready }),
  });
  const rows = page.find("#stock-rows");
  assert.deepEqual(rows.querySelectorAll(".exchange").map(el => el.textContent), ["SH", "SZ"]);
  rows.querySelectorAll(".edit-groups")[0].fire("click");
  const checks = page.find("#membership-list").querySelectorAll(".group-check");
  assert.deepEqual(checks.map(el => el.checked), [true, false, false, true]);
  assert.equal(checks[3].disabled, true);
  function toggle(input) {
    input.checked = !input.checked;
    input.fire("change");
  }
  toggle(checks[0]);
  toggle(checks[0]);
  assert.equal(page.find("#save-membership").disabled, true);
  await page.find("#membership-form").fire("submit");
  assert.equal(page.calls.length, 0);
  toggle(checks[1]);
  toggle(checks[2]);
  await page.find("#membership-form").fire("submit");
  assert.equal(page.calls.length, 1);
  assert.equal(page.calls[0].url, "/api/symbols/510300.SHETF/groups");
  assert.equal(page.calls[0].options.method, "PATCH");
  assert.deepEqual(JSON.parse(page.calls[0].options.body), { changes: { other: true, self: true } });
  rows.querySelectorAll(".name-link")[0].fire("click");
  page.find("#detail-groups").fire("click");
  assert.ok(page.find("#membership-list").querySelectorAll(".group-check").every(el => el.checked));
});

test("复盘链接等同步后打开个股，保存才建组并同时加入和移出", async () => {
  const current = { ...cloud, symbols: ["300340.CYB"] };
  const created = { ...other, id: "new", name: "首板", symbols: [] };
  const page = await workbench({
    hash: "#groups=300340.SZ", catalog: { "300340.SZ": ["科恒股份", "KHGF"] },
    sync: () => ok({ groups: [current, other], status: ready }),
    mutate: () => ok({ groups: [current, other, created], status: ready }),
  });
  assert.equal(page.find("#membership-dialog").open, true);
  assert.match(page.find("#membership-stock").textContent, /科恒股份/);
  const checks = page.find("#membership-list").querySelectorAll(".group-check");
  assert.deepEqual(checks.map(el => el.checked), [true, false]);
  checks.forEach(check => { check.checked = !check.checked; check.fire("change"); });
  const input = page.find("#membership-name");
  input.value = other.name;
  input.fire("input");
  await page.find("#membership-form").fire("submit");
  assert.equal(page.find("#membership-dialog").open, true);
  assert.match(page.find("#membership-summary").textContent, /已有同名/);
  input.value = " 首板 ";
  input.fire("input");
  assert.equal(page.calls.length, 0);
  await page.find("#membership-form").fire("submit");
  assert.deepEqual(page.calls.map(({url, options}) => [url, options.method, JSON.parse(options.body)]), [
    ["/api/groups", "POST", {name: "首板"}],
    ["/api/symbols/300340.CYB/groups", "PATCH", {changes: {cloud: false, other: true, new: true}}],
  ]);
});

test("没有分组也能建组加入，建组未确认时绝不继续修改归属", async () => {
  const page = await workbench({ hash: "#groups=600519.SH", groups: [],
    mutate: () => ok({groups: [], status: ready}) });
  const input = page.find("#membership-name");
  assert.equal(page.find("#save-membership").disabled, true);
  input.value = "复盘";
  input.fire("input");
  assert.equal(page.find("#save-membership").disabled, false);
  await page.find("#membership-form").fire("submit");
  assert.deepEqual(page.calls.map(call => call.url), ["/api/groups"]);
  assert.match(page.find("#toast-region").children.at(-1).textContent, /未确认/);
});

test("新分组已创建但股票写入失败时保留提示和过期状态", async () => {
  const page = await workbench({ hash: "#groups=600519.SH", groups: [cloud],
    mutate: url => url === "/api/groups" ? ok({groups: [cloud, {...other, symbols: []}], status: ready}) :
      {ok: false, json: async () => ({error: "写入未确认", status: {...ready, cache_stale: true}})} });
  page.find("#membership-name").value = other.name;
  page.find("#membership-name").fire("input");
  await page.find("#membership-form").fire("submit");
  assert.match(page.find("#toast-region").children.at(-1).textContent, /已创建「关注」.*写入未确认/);
  assert.equal(page.find("#new-group").disabled, true);
});

test("无效链接和过期自选不能改组，重新同步成功后定位原股票", async () => {
  const invalid = await workbench({hash: "#groups=600519.SH&remove=all"});
  assert.ok(!invalid.find("#membership-dialog").open);
  const page = await workbench({hash: "#groups=000001.SZ", sync() { throw new Error("同步失败"); },
    mutate: () => ok({groups: [cloud], status: ready}) });
  assert.ok(!page.find("#membership-dialog").open);
  await page.find("#refresh-button").fire("click");
  assert.equal(page.find("#membership-dialog").open, true);
  assert.match(page.find("#membership-stock").textContent, /000001.SZ/);
  assert.equal(page.calls.length, 1);
});

test("日 K 只在详情主动切换时加载，分组列表不预取", async () => {
  const page = await workbench({ mutate: () => ok(null) });
  page.find("#stock-rows").querySelectorAll(".name-link")[0].fire("click");
  assert.equal(page.calls.length, 0);
  page.find("#show-daily").fire("click");
  assert.equal(page.calls[0].url, "/api/daily?symbol=600519.SH");
  page.find("#show-intraday").fire("click");
  assert.equal(page.calls.length, 1);
});

test("进行中的写入不会被重复点击或回车重放", async () => {
  let finish;
  const page = await workbench({
    mutate: () => new Promise((resolve) => { finish = resolve; }),
  });
  const pending = page.remove().fire("click");
  assert.equal(page.remove().disabled, true);
  await page.remove().fire("click");
  page.find("#stock-symbols").value = "000001.SZ";
  await page.find("#stock-form").fire("submit");
  assert.equal(page.calls.length, 1);
  finish(ok({ groups: [cloud, other], status: ready }));
  await pending;
  assert.equal(page.remove().disabled, false);
});

test("切组清空上组筛选、输入和勾选，取消移除不发写请求", async () => {
  const page = await workbench({ confirm: () => false });
  await page.remove().fire("click");
  page.find("#stock-search").value = "600519";
  page.find("#stock-symbols").value = "000001.SZ";
  page.find("#select-all").checked = true;
  page.find("#select-all").fire("change");
  page.select("other");
  assert.equal(page.find("#stock-search").value, "");
  assert.equal(page.find("#stock-symbols").value, "");
  assert.equal(page.find("#selection").hidden, true);
  assert.equal(page.calls.length, 0);
});

test("移动时云端只确认部分新增，禁止移除来源组", async () => {
  const source = { ...cloud, symbols: ["600519.SH", "000001.SZ"] };
  const dest = { ...other, symbols: [] };
  const page = await workbench({
    groups: [source, dest],
    mutate: () => ok({ groups: [source, other], status: ready, added_count: 1 }),
  });
  page.find("#select-all").checked = true;
  page.find("#select-all").fire("change");
  page.find("#batch-move").fire("click");
  page.find("#destination").value = dest.id;
  await page.find("#transfer-form").fire("submit");
  assert.deepEqual(page.calls.map(c => c.options.method), ["POST"]);
  assert.match(page.find("#toast-region").children.at(-1).textContent, /来源组已保留/);
});

test("移动时目标组缓存命中，但其他端已移除股票，保留来源组", async () => {
  const page = await workbench({
    mutate: url => url === "/api/refresh"
      ? ok({ groups: [cloud, { ...other, symbols: [] }], status: ready })
      : ok({ groups: [cloud, other], status: ready, added_count: 0 }),
  });
  page.find("#select-all").checked = true;
  page.find("#select-all").fire("change");
  page.find("#batch-move").fire("click");
  page.find("#destination").value = other.id;
  await page.find("#transfer-form").fire("submit");
  assert.deepEqual(page.calls.map(c => c.url), ["/api/groups/other/symbols", "/api/refresh"]);
  assert.match(page.find("#toast-region").children.at(-1).textContent, /来源组已保留/);
});
