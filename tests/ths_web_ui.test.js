const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../stocks/ths_web_assets/app.js"), "utf8");

class Element {
  constructor() {
    this.classList = { toggle() {} };
    this.children = [];
    this.style = {};
    this.selectors = new Map();
    this.events = {};
    this.dataset = {};
    this.value = "";
    this.disabled = false;
    this.textContent = "";
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute() {}
  removeAttribute() {}
  remove() {}
  close() { this.open = false; }
  showModal() { this.open = true; }
  addEventListener(type, callback) { this.events[type] = callback; }
  querySelector(selector) {
    if (!this.selectors.has(selector)) this.selectors.set(selector, new Element());
    return this.selectors.get(selector);
  }
  querySelectorAll(selector) {
    return this.children.flatMap((child) => [
      ...(selector === `.${child.className}` ? [child] : []),
      ...child.querySelectorAll(selector),
    ]);
  }
  fire(type) { return this.events[type]({ preventDefault() {} }); }
}

const ready = { configured: true, cache_stale: false, auth_mode: "password" };
const cloud = { id: "cloud", ths_id: "0_1", name: "云端", readonly: false, symbols: ["600519.SH"] };
const other = { id: "other", ths_id: "0_2", name: "关注", readonly: false, symbols: ["600519.SH"] };
const ok = (data) => ({ ok: true, status: 200, json: async () => ({ ok: true, data }) });

async function workbench({ status = ready, groups = [cloud, other], confirm = () => true, sync, mutate } = {}) {
  const document = new Element();
  document.documentElement = new Element();
  document.createElement = () => new Element();
  const calls = [];
  let initial = true;
  vm.runInNewContext(source, {
    document,
    IntersectionObserver: class { observe() {} disconnect() {} },
    window: {
      localStorage: { getItem() { return null; }, setItem() {} },
      setTimeout() {},
      confirm,
    },
    fetch: async (url, options) => {
      if (url === "/api/status") return ok(status);
      if (url === "/api/catalog" || url === "/api/etfs" || url.startsWith("/api/quotes?")) return ok({});
      if (url === "/api/groups" && !options.method) return ok({ groups });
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
    find, calls,
    remove: () => find("#stock-rows").querySelectorAll(".remove-symbol")[0],
    select: (id) => find("#group-list").children.find((button) => button.dataset.groupId === id).fire("click"),
  };
}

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
  assert.equal(page.find("#stock-rows").querySelectorAll(".replace-symbol")[0].disabled, true);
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

test("ETF 只展示交易所，替换时保留同花顺市场类型，下一次添加恢复普通模式", async () => {
  const etfs = { ...cloud, symbols: ["510300.SHETF", "159949.SZETF"] };
  const page = await workbench({
    groups: [etfs], mutate: () => ok({ groups: [etfs], status: ready }),
  });
  const rows = page.find("#stock-rows");
  assert.deepEqual(rows.querySelectorAll(".exchange").map(el => el.textContent), ["SH", "SZ"]);
  rows.querySelectorAll(".replace-symbol")[0].fire("click");
  page.find("#stock-symbols").value = "159949.SZ";
  await page.find("#stock-form").fire("submit");
  assert.equal(page.calls.length, 0);
  page.find("#stock-symbols").value = "000001.SZ";
  await page.find("#stock-form").fire("submit");
  assert.equal(page.calls[0].options.method, "PATCH");
  assert.deepEqual(JSON.parse(page.calls[0].options.body), { old: "510300.SHETF", new: "000001.SZ" });
  page.find("#show-add").fire("click");
  page.find("#stock-symbols").value = "600519.SH";
  await page.find("#stock-form").fire("submit");
  assert.equal(page.calls[1].options.method, "POST");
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
