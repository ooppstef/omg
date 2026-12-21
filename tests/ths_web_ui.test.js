const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../stocks/ths_web_assets/app.js"), "utf8");

class Element {
  constructor() {
    this.children = [];
    this.selectors = new Map();
    this.events = {};
    this.dataset = {};
    this.value = "";
    this.disabled = false;
    this.textContent = "";
  }
  append(...children) { this.children.push(...children); }
  replaceChildren() { this.children = []; }
  setAttribute() {}
  removeAttribute() {}
  remove() {}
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
const cloud = { id: "cloud", name: "云端", kind: "canonical", readonly: false, symbols: ["600519.SH"] };
const review = { id: "review", name: "复盘", kind: "review", readonly: false, symbols: ["600519.SH"] };
const ok = (data) => ({ ok: true, status: 200, json: async () => ({ ok: true, data }) });

async function workbench({ status = ready, groups = [cloud, review], mutate } = {}) {
  const document = new Element();
  document.documentElement = new Element();
  document.createElement = () => new Element();
  const calls = [];
  vm.runInNewContext(source, {
    document,
    window: {
      localStorage: { getItem() { return null; }, setItem() {} },
      matchMedia() { return { matches: false }; },
      setTimeout() {},
      confirm() { return true; },
    },
    fetch: async (url, options) => {
      if (url === "/api/status") return ok(status);
      if (url === "/api/groups" && !options.method) return ok({ groups });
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

test("写入失败后保持禁用，复盘副本可编辑，刷新成功后恢复", async () => {
  const page = await workbench({
    mutate: async (url) => url === "/api/refresh"
      ? ok({ groups: [cloud, review], status: ready })
      : {
        ok: false, status: 400,
        json: async () => ({ ok: false, error: "写入结果未知", status: { ...ready, cache_stale: true } }),
      },
  });
  assert.equal(page.remove().disabled, false);
  await page.remove().fire("click");
  assert.equal(page.remove().disabled, true);
  assert.equal(page.find("#stock-form").querySelector("button").disabled, true);
  assert.equal(page.find("#group-form").querySelector("button").disabled, true);
  assert.equal(page.find("#refresh-button").disabled, false);
  await page.remove().fire("click");
  assert.equal(page.calls.length, 1);
  page.select("review");
  assert.equal(page.remove().disabled, false);
  assert.equal(page.find("#stock-form").querySelector("button").disabled, false);
  page.select("cloud");
  await page.find("#refresh-button").fire("click");
  assert.equal(page.remove().disabled, false);
});

test("只读分组不能通过按钮或提交事件修改", async () => {
  const page = await workbench({ groups: [{ ...cloud, readonly: true }] });
  assert.equal(page.remove().disabled, true);
  assert.equal(page.find("#stock-form").querySelector("button").disabled, true);
  assert.equal(page.find("#delete-group").disabled, true);
  page.find("#stock-symbols").value = "000001.SZ";
  await page.find("#stock-form").fire("submit");
  await page.remove().fire("click");
  await page.find("#delete-group").fire("click");
  assert.equal(page.calls.length, 0);
});

test("未配置凭据时云端不可编辑，本地复盘副本可编辑", async () => {
  const page = await workbench({ status: { ...ready, configured: false } });
  assert.equal(page.remove().disabled, true);
  assert.equal(page.find("#group-form").querySelector("button").disabled, true);
  page.find("#group-name").value = "新组";
  await page.find("#group-form").fire("submit");
  assert.equal(page.calls.length, 0);
  page.select("review");
  assert.equal(page.remove().disabled, false);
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
  finish(ok({ groups: [cloud, review], status: ready }));
  await pending;
  assert.equal(page.remove().disabled, false);
});
