// Offline browser regression. No HA, Mac or network requests; Playwright is test-only.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { test } from "node:test";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const script = await readFile(new URL("./custom_components/mac_reminders_bridge/editor.js", import.meta.url), "utf8");
const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN || undefined });
const source = "todo.source", destination = "todo.destination";
const title = '<img src=x onerror="window.bad=1"> 行街';
const fakePage = `<!doctype html><mac-reminders-editor></mac-reminders-editor>
<script type="module">
import * as editor from '/editor.js';
window.editor = editor;
window.calls = [];
window.subscribers = new Map();
const list = (entity_id, friendly_name, mac_reminders_move = true, state = '1', features = 52) => ({
  entity_id, state, attributes: { mac_reminders_bridge: true, mac_reminders_move, friendly_name, supported_features: features },
});
window.states = {
  'todo.source': list('todo.source', 'Mac test'),
  'todo.destination': list('todo.destination', 'Mac move test'),
  'todo.readonly': list('todo.readonly', 'Read only', false, '1', 0),
  'todo.offline': list('todo.offline', 'Offline', true, 'unavailable'),
  'todo.external': { entity_id: 'todo.external', state: '1', attributes: { friendly_name: 'Other integration', mac_reminders_move: true } },
};
window.rows = { 'todo.source': [${JSON.stringify({ uid: "old-uid", summary: title, due: "2027-03-02T04:30:00Z", status: "needs_action" })}], 'todo.destination': [] };
const push = (id) => { for (const cb of subscribers.get(id) ?? []) cb({items: structuredClone(rows[id] ?? [])}); };
window.hass = {
  states, connection: { async subscribeMessage(cb, data) {
    let callbacks = subscribers.get(data.entity_id);
    if (!callbacks) { callbacks = new Set(); subscribers.set(data.entity_id, callbacks); }
    callbacks.add(cb); push(data.entity_id);
    return () => callbacks.delete(cb);
  } },
  async callWS(data) {
    const items = structuredClone(rows[data.entity_id]);
    for (const row of items) {
      if (row.due == null) delete row.due;
      else if (row.due.endsWith('Z')) row.due = row.due.replace(/Z$/, '+00:00');
    }
    return { items };
  },
  async callService(...args) {
    calls.push(args);
    if (window.failure) throw new Error('Mac did not confirm. Check Apple Reminders.');
    if (args[1] === 'move_reminder') {
      const cmd = args[2]; const moved = rows[cmd.source].shift();
      rows[cmd.destination].push({...moved, uid: 'new-uid'});
      push(cmd.source); push(cmd.destination);
    }
  },
};
window.panel = document.querySelector('mac-reminders-editor');
panel.hass = hass;
</script>`;

async function setup(t, timezoneId = "Asia/Hong_Kong", undated = false) {
  const context = await browser.newContext({ timezoneId, viewport: { width: 390, height: 700 } });
  t.after(() => context.close());
  const page = await context.newPage();
  await page.route("**/*", (route) => {
    const url = route.request().url();
    if (url === "http://panel.test/") return route.fulfill({ contentType: "text/html; charset=utf-8", body: fakePage });
    if (url === "http://panel.test/editor.js") return route.fulfill({ contentType: "application/javascript; charset=utf-8", body: script });
    return route.abort();
  });
  await page.goto("http://panel.test/");
  if (undated) await page.evaluate(() => { rows['todo.source'][0].due = null; });
  await page.locator("#list").selectOption(source);
  await page.getByRole("button", { name: /行街/ }).click();
  return page;
}
const getCalls = (page) => page.evaluate(() => window.calls);
const waitForCalls = async (page) => page.waitForFunction(() => window.calls.length > 0);

test("only authorized bridge lists; move calls existing action once, then shows destination", async (t) => {
  const page = await setup(t);
  assert.deepEqual(await page.locator("#destination option").evaluateAll((nodes) => nodes.map((n) => n.value)), ["", destination]);
  assert.equal(await page.locator("#list option[value='todo.external']").count(), 0);
  assert.equal(await page.locator("#items img").count(), 0);
  await page.locator("#destination").selectOption(destination);
  assert.equal(await page.locator("#title").isDisabled(), true);
  await page.getByRole("button", { name: "儲存", exact: true }).click();
  await page.getByText("已移動提醒事項。", { exact: true }).waitFor();
  assert.deepEqual(await getCalls(page), [["mac_reminders_bridge", "move_reminder", { source, destination, item: "old-uid" }]]);
  assert.equal(await page.locator("#list").inputValue(), destination);
  assert.equal(await page.getByRole("button", { name: /行街/ }).count(), 1);
});

test("combined edit and move is blocked, with no partial save", async (t) => {
  const page = await setup(t);
  await page.locator("#title").fill("Rename first");
  await page.locator("#destination").selectOption(destination);
  await page.locator("#save").click();
  await page.getByRole("alert").waitFor();
  assert.match(await page.getByRole("alert").textContent(), /先儲存/);
  assert.deepEqual(await getCalls(page), []);
  await page.locator("#destination").selectOption("");
  await page.locator("#save").click();
  await waitForCalls(page);
  assert.deepEqual(await getCalls(page), [["todo", "update_item", { item: "old-uid", rename: "Rename first" }, { entity_id: source }]]);
});

test("time editing keeps title unchanged and submits a whole-second offset", async (t) => {
  const page = await setup(t);
  assert.equal(await page.locator("#date").inputValue(), "2027-03-02");
  assert.match(await page.locator("#time").inputValue(), /^12:30/);
  await page.locator("#time").fill("17:35");
  await page.locator("#save").click();
  await waitForCalls(page);
  assert.deepEqual(await getCalls(page), [["todo", "update_item", { item: "old-uid", due_datetime: "2027-03-02T09:35:00Z" }, { entity_id: source }]]);
});

test("date-only, clearing date and DST edge cases", async (t) => {
  const page = await setup(t, "America/New_York");
  const out = await page.evaluate(() => {
    const { dueFields } = editor;
    const result = [dueFields("", ""), dueFields("2027-03-04", "")];
    for (const [date, time] of [["2027-03-14", "02:30"], ["2027-11-07", "01:30"]]) {
      try { dueFields(date, time); result.push(false); }
      catch { result.push(true); }
    }
    return result;
  });
  assert.deepEqual(out, [{ due_date: null }, { due_date: "2027-03-04" }, true, true]);
});

test("external changes detected before writing stale data", async (t) => {
  const page = await setup(t);
  await page.locator("#destination").selectOption(destination);
  await page.evaluate(() => { rows['todo.source'][0].summary = 'new external title'; });
  await page.locator("#save").click();
  await page.getByRole("alert").waitFor();
  assert.match(await page.getByRole("alert").textContent(), /已經變更/);
  assert.deepEqual(await getCalls(page), []);
});

test("action errors remain visible without resubmitting or removing source item", async (t) => {
  const page = await setup(t);
  await page.evaluate(() => { window.failure = true; });
  await page.locator("#destination").selectOption(destination);
  await page.locator("#save").click();
  await page.getByRole("alert").waitFor();
  assert.match(await page.getByRole("alert").textContent(), /Mac did not confirm/);
  assert.equal((await getCalls(page)).length, 1);
  assert.equal(await page.locator("#list").inputValue(), source);
});

test("move-only permission allows saving a move without edit permission", async (t) => {
  const page = await setup(t);
  await page.evaluate(() => {
    window.states['todo.source'].attributes.supported_features = 0;
    panel.hass = {...hass};
  });
  assert.equal(await page.locator("#title").isDisabled(), true);
  assert.equal(await page.locator("#save").isDisabled(), true);
  await page.locator("#destination").selectOption(destination);
  await page.locator("#save").click();
  await waitForCalls(page);
  assert.equal((await getCalls(page))[0][1], "move_reminder");
});

test("a revoked destination does not become a different save operation", async (t) => {
  const page = await setup(t);
  await page.locator("#destination").selectOption(destination);
  await page.evaluate(() => {
    window.states['todo.destination'].attributes.mac_reminders_move = false;
    panel.hass = {...hass};
  });
  assert.equal(await page.locator("#destination").inputValue(), destination);
  await page.locator("#save").click();
  assert.match(await page.getByRole("alert").textContent(), /唔可移動/);
  assert.deepEqual(await getCalls(page), []);
});

test("an undated reminder can move when list omits due and subscription supplies null", async (t) => {
  const page = await setup(t, "Asia/Hong_Kong", true);
  assert.equal(await page.locator("#date").inputValue(), "");
  await page.locator("#destination").selectOption(destination);
  await page.locator("#save").click();
  await page.getByText("已移動提醒事項。", { exact: true }).waitFor();
  assert.deepEqual(await getCalls(page), [["mac_reminders_bridge", "move_reminder", { source, destination, item: "old-uid" }]]);
});

test("a real due change, including datetime to date-only, blocks stale moves", async (t) => {
  const page = await setup(t);
  await page.locator("#destination").selectOption(destination);
  for (const due of ["2027-03-02T04:30:01Z", "2027-03-02"]) {
    await page.evaluate((due) => { rows['todo.source'][0].due = due; }, due);
    await page.locator("#save").click();
    await page.getByRole("alert").waitFor();
    assert.match(await page.getByRole("alert").textContent(), /已經變更/);
  }
  assert.deepEqual(await getCalls(page), []);
});

test.after(() => browser.close());
