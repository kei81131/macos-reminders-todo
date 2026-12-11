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
window.historyRows = {};
window.historyCalls = [];
window.pushHistory = (id) => {
  const attrs = states[id].attributes;
  attrs.mac_reminders_history_revision = (attrs.mac_reminders_history_revision ?? 0) + 1;
  panel.hass = {...hass};
};
window.subscribers = new Map();
const list = (entity_id, friendly_name, mac_reminders_move = true, state = '1', features = 52, mac_reminders_complete = true) => ({
  entity_id, state, attributes: { mac_reminders_bridge: true, mac_reminders_move, mac_reminders_complete, friendly_name, supported_features: features },
});
window.states = {
  'todo.source': list('todo.source', 'iCloud - Mac test'),
  'todo.destination': list('todo.destination', 'iCloud - Mac move test', true, '0'),
  'todo.readonly': list('todo.readonly', 'Read only', false, '0', 0, false),
  'todo.offline': list('todo.offline', 'Offline', true, 'unavailable'),
  'todo.external': { entity_id: 'todo.external', state: '1', attributes: { friendly_name: 'Other integration', mac_reminders_move: true } },
};
window.rows = { 'todo.source': [${JSON.stringify({ uid: "old-uid", summary: title, due: "2027-03-02T04:30:00Z", status: "needs_action" })}], 'todo.destination': [] };
window.pushItems = (id) => {
  const items = rows[id] ?? [];
  if (states[id].state !== 'unavailable') states[id].state = String(items.filter(row => row.status === 'needs_action').length);
  for (const cb of subscribers.get(id) ?? []) cb({items: structuredClone(items)});
  if (window.panel) panel.hass = {...hass};
};
window.hass = {
  states, connection: { async subscribeMessage(cb, data) {
    let callbacks = subscribers.get(data.entity_id);
    if (!callbacks) { callbacks = new Set(); subscribers.set(data.entity_id, callbacks); }
    callbacks.add(cb); pushItems(data.entity_id);
    return () => callbacks.delete(cb);
  } },
  async callWS(data) {
    if (data.type === 'mac_reminders_bridge/history') {
      historyCalls.push(data);
      return { status: 'ready', more: false, items: structuredClone(historyRows[data.entity_id] ?? []) };
    }
    if (data.type === 'mac_reminders_bridge/reopen') {
      historyCalls.push(data);
      if (window.historyGate) await window.historyGate;
      if (window.historyFailure) throw new Error('Mac refused the reopen');
      const id = data.entity_id;
      historyRows[id] = historyRows[id].filter(row => row.uid !== data.uid);
      rows[id].push({ uid: data.uid, summary: '重新開啟的提醒', status: 'needs_action' });
      pushHistory(id);
      pushItems(id);
      return;
    }
    const items = structuredClone(rows[data.entity_id]);
    for (const row of items) {
      if (row.due == null) delete row.due;
      else if (row.due.endsWith('Z')) row.due = row.due.replace(/Z$/, '+00:00');
    }
    return { items };
  },
  async callService(...args) {
    calls.push(args);
    if (window.completeGate && args[2].status === 'completed') await window.completeGate;
    if (window.failure) throw new Error('Mac did not confirm. Check Apple Reminders.');
    if (args[2].status === 'completed') {
      const id = args[3].entity_id;
      const row = rows[id].find(row => row.uid === args[2].item);
      if (window.nextOccurrence) Object.assign(row, window.nextOccurrence);
      else row.status = 'completed';
      pushItems(id);
    }
    if (args[1] === 'move_reminder') {
      const cmd = args[2]; const moved = rows[cmd.source].shift();
      rows[cmd.destination].push({...moved, uid: 'new-uid'});
      pushItems(cmd.source); pushItems(cmd.destination);
    }
  },
};
window.panel = document.querySelector('mac-reminders-editor');
panel.hass = hass;
</script>`;

async function setup(t, timezoneId = "Asia/Hong_Kong", undated = false, open = true, width = 390) {
  const context = await browser.newContext({ timezoneId, viewport: { width, height: 700 } });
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
  await listButton(page, source).click();
  if (open) await page.locator(".reminder").filter({ hasText: /行街/ }).click();
  return page;
}
const listButton = (page, id) => page.locator(`#list button[data-entity="${id}"]`);
const getCalls = (page) => page.evaluate(() => window.calls);
const waitForCalls = async (page) => page.waitForFunction(() => window.calls.length > 0);

test("only authorized bridge lists; move calls existing action once, then shows destination", async (t) => {
  const page = await setup(t);
  assert.deepEqual(await page.locator("#destination option").evaluateAll((nodes) => nodes.map((n) => n.value)), ["", destination]);
  assert.equal(await listButton(page, "todo.external").count(), 0);
  assert.equal(await page.locator("#items img").count(), 0);
  await page.locator("#destination").selectOption(destination);
  assert.equal(await page.locator("#title").isDisabled(), true);
  await page.getByRole("button", { name: "儲存", exact: true }).click();
  await page.getByText("已移動提醒事項。", { exact: true }).waitFor();
  assert.deepEqual(await getCalls(page), [["mac_reminders_bridge", "move_reminder", { source, destination, item: "old-uid" }]]);
  assert.equal(await listButton(page, destination).getAttribute("aria-current"), "true");
  assert.equal(await page.locator(".reminder").filter({ hasText: /行街/ }).count(), 1);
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
  assert.equal(await listButton(page, source).getAttribute("aria-current"), "true");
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

test("two-pane desktop lists show only synced entities; mobile stacks without horizontal overflow", async (t) => {
  const page = await setup(t, "Asia/Hong_Kong", false, false, 1100);
  assert.equal(await page.locator("#list button").count(), 4);
  assert.equal(await listButton(page, source).locator(".list-label").textContent(), "Mac test");
  assert.equal(await listButton(page, source).locator(".list-count").textContent(), "1");
  assert.equal(await listButton(page, "todo.offline").locator(".list-count").textContent(), "—");
  let left = await page.locator("nav").boundingBox();
  let right = await page.locator(".detail").boundingBox();
  assert.ok(left.x < right.x && left.y === right.y);
  await listButton(page, destination).click();
  assert.equal(await listButton(page, destination).getAttribute("aria-current"), "true");
  assert.equal(await page.locator("#list-name").textContent(), "Mac move test");
  assert.equal(await page.locator("#count").textContent(), "0");
  await page.setViewportSize({width: 320, height: 700});
  left = await page.locator("nav").boundingBox();
  right = await page.locator(".detail").boundingBox();
  assert.ok(left.y < right.y && left.width === right.width);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  assert.deepEqual(await getCalls(page), []);
});

test("round completion writes only UID and status once; removes reminder after sync", async (t) => {
  const page = await setup(t, "Asia/Hong_Kong", false, false);
  const circle = page.locator(".complete");
  await page.evaluate(() => { window.completeGate = new Promise(resolve => { window.releaseComplete = resolve; }); });
  await circle.click();
  await waitForCalls(page);
  assert.equal(await circle.isDisabled(), true);
  assert.equal(await circle.getAttribute("aria-busy"), "true");
  assert.equal(await page.locator(".reminder").count(), 1);
  assert.equal(await page.locator("dialog").isVisible(), false);
  await page.evaluate(() => releaseComplete());
  await page.getByText("已標記完成。", { exact: true }).waitFor();
  assert.equal(await page.locator(".reminder").count(), 0);
  assert.equal(await listButton(page, source).locator(".list-count").textContent(), "0");
  assert.deepEqual(await getCalls(page), [["todo", "update_item", { item: "old-uid", status: "completed" }, { entity_id: source }]]);
});

test("daily completion refreshes the row to a new occurrence without submitting it", async (t) => {
  const page = await setup(t, "Asia/Hong_Kong", false, false);
  await page.evaluate(() => {
    window.nextOccurrence = { uid: "next-occurrence", due: "2026-12-12T06:00:00Z" };
  });
  await page.locator('.complete[data-uid="old-uid"]').click();
  await page.locator('.complete[data-uid="next-occurrence"]').waitFor();
  assert.equal(await page.locator('.complete[data-uid="old-uid"]').count(), 0);
  assert.equal(await listButton(page, source).locator(".list-count").textContent(), "1");
  assert.deepEqual(await getCalls(page), [["todo", "update_item", { item: "old-uid", status: "completed" }, { entity_id: source }]]);
});

test("edit-only or offline lists cannot complete; Mac failure leaves the reminder visible", async (t) => {
  const page = await setup(t, "Asia/Hong_Kong", false, false);
  const circle = page.locator(".complete");
  const setState = (page, patch) => page.evaluate((patch) => {
    const list = states['todo.source'];
    Object.assign(list.attributes, patch.attributes);
    if (patch.state) list.state = patch.state;
    panel.hass = {...hass, states: {...states, 'todo.source': {...list}}};
  }, patch);
  await setState(page, { attributes: { mac_reminders_complete: false } });
  assert.equal(await circle.isDisabled(), true);
  await setState(page, { attributes: { mac_reminders_complete: true }, state: "unavailable" });
  assert.equal(await circle.isDisabled(), true);
  assert.deepEqual(await getCalls(page), []);
  await setState(page, { state: "1" });
  await page.evaluate(() => { window.failure = true; });
  await circle.click();
  await page.locator("#completion-error").waitFor();
  assert.match(await page.locator("#completion-error").textContent(), /先喺 Apple 提醒事項核對/);
  assert.equal(await page.locator(".reminder").count(), 1);
  assert.equal((await getCalls(page)).length, 1);
});

test("due label appears below title; date-only is not overdue until next local day", async (t) => {
  const page = await setup(t, "Asia/Hong_Kong", false, false);
  const name = await page.locator(".reminder .title").boundingBox();
  const due = await page.locator(".reminder small").boundingBox();
  assert.ok(name.y < due.y);
  const result = await page.evaluate(() => {
    const now = new Date("2027-03-02T00:30:00+08:00");
    return [null, "2027-03-02", "2027-03-01T16:00:00Z", "2027-02-28T15:00:00Z", "2027-03-14"].map((value) => editor.displayDue(value, now));
  });
  assert.deepEqual(result.map((label) => label?.overdue ?? null), [null, false, true, true, false]);
  assert.equal(result[1].text, "今日");
  assert.match(result[2].text, /^今日，12:00\s*am$/i);
  assert.match(result[3].text, /^28\/0?2\/2027，11:00\s*pm$/i);
  assert.match(result[4].text, /^14\/0?3\/2027$/);
});

test.after(() => browser.close());

test("completed history is collapsed, list-specific, and uses completion time with safe text", async (t) => {
  const page = await setup(t, "Asia/Hong_Kong", false, false);
  await page.evaluate(() => {
    historyRows['todo.source'] = [{uid: 'done-1', rev: 'rev-1', title: '<img src=x> 完成', recurring: false, completed_ms: Date.parse('2026-12-11T06:30:00Z')}];
  });
  assert.equal(await page.locator('#history').evaluate(el => el.open), false);
  assert.deepEqual(await page.evaluate(() => historyCalls), []);
  await page.locator('#history summary').click();
  const history = page.locator('.history-row');
  await history.first().waitFor();
  assert.match(await history.first().innerText(), /<img src=x> 完成/);
  assert.match(await history.first().innerText(), /11\/12\/2026.*2:30/is);
  assert.equal(await history.locator('img').count(), 0);
  await listButton(page, destination).click();
  assert.equal(await page.locator('#history').evaluate(el => el.open), false);
  assert.equal(await history.count(), 0);
});

test("native completed rows stay out of the sidebar active section", async (t) => {
  const page = await setup(t, "Asia/Hong_Kong", false, false);
  await page.evaluate(() => {
    rows['todo.source'].push({uid:'done-1', summary:'Already complete', status:'completed'});
    historyRows['todo.source'] = [{uid:'done-1', title:'Already complete', completed_ms:Date.now()}];
    pushItems('todo.source');
  });
  assert.equal(await page.locator('.reminder').count(), 1);
  assert.equal(await page.locator('.reminder').filter({hasText:'Already complete'}).count(), 0);
  await page.locator('#history summary').click();
  await page.locator('.history-row').filter({hasText:'Already complete'}).waitFor();
});

test("reopen waits for confirmation, reports failure, and restores the active row on success", async (t) => {
  const page = await setup(t, "Asia/Hong_Kong", false, false);
  await page.evaluate(() => {
    historyRows['todo.source'] = [{uid: 'done-1', rev: 'rev-1', title: '完成過', recurring: false, completed_ms: Date.now()}];
    window.historyGate = new Promise(resolve => {window.releaseHistory = resolve;});
    window.historyFailure = true;
  });
  await page.locator('#history summary').click();
  await page.locator('.reopen').click();
  await page.locator('#completion').filter({ hasText: '等候 Mac 確認' }).waitFor();
  assert.equal(await page.locator('.history-row').count(), 1);
  await page.evaluate(() => releaseHistory());
  await page.locator('#completion-error').filter({ hasText: '未能確認重新開啟' }).waitFor();
  assert.equal(await page.locator('.history-row').count(), 1);
  await page.evaluate(() => { window.historyFailure = false; });
  await page.locator('.reopen').click();
  await page.locator('#completion').filter({ hasText: '已標記未完成' }).waitFor();
  await page.locator('.reminder').filter({ hasText: '重新開啟的提醒' }).waitFor();
  assert.equal(await page.locator('.history-row').count(), 0);
  assert.deepEqual((await page.evaluate(() => historyCalls)).filter(entry => entry.type.endsWith('/reopen')), [
    {type: 'mac_reminders_bridge/reopen', entity_id: source, uid: 'done-1', rev: 'rev-1'},
    {type: 'mac_reminders_bridge/reopen', entity_id: source, uid: 'done-1', rev: 'rev-1'},
  ]);
});

test("history updates while expanded and blocks reopening recurring or read-only reminders", async (t) => {
  const page = await setup(t, "Asia/Hong_Kong", false, false);
  await page.locator('#history summary').click();
  await page.locator('#history-status').filter({ hasText: '冇已完成提醒' }).waitFor();
  await page.evaluate(() => {
    historyRows['todo.source'] = [{uid:'a', title:'重複完成', recurring:true, completed_ms:Date.now()},
                                  {uid:'b', title:'一般完成', recurring:false, completed_ms:Date.now()}];
    pushHistory('todo.source');
  });
  await page.getByRole('button', {name:'標記未完成：一般完成'}).waitFor();
  assert.equal(await page.getByRole('button', {name:'標記未完成：重複完成'}).isDisabled(), true);
  await page.evaluate(() => {
    states['todo.source'].attributes.mac_reminders_complete = false;
    pushHistory('todo.source');
  });
  assert.equal(await page.getByRole('button', {name:'標記未完成：一般完成'}).isDisabled(), true);
});
