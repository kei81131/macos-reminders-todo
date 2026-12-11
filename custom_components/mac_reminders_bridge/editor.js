const MOVE = "mac_reminders_move";
const CAN_EDIT_TIME = 16 | 32;

function bridgeLists(states) {
  return Object.values(states ?? {}).filter((state) =>
    state.entity_id.startsWith("todo.") && state.attributes?.mac_reminders_bridge === true)
    .sort((a, b) => nameOf(a).localeCompare(nameOf(b)) || a.entity_id.localeCompare(b.entity_id));
}

function nameOf(state) { return (state.attributes.friendly_name || state.entity_id).replace(/^iCloud - /, "") || state.entity_id; }
function available(state) { return state && !["unknown", "unavailable"].includes(state.state); }
function canComplete(state) { return available(state) && state.attributes.mac_reminders_complete === true; }
function canEdit(state) { return available(state) && (state.attributes.supported_features & CAN_EDIT_TIME) === CAN_EDIT_TIME; }
function moveTargets(states, source) {
  const lists = bridgeLists(states);
  const from = lists.find((list) => list.entity_id === source);
  if (!available(from) || from.attributes[MOVE] !== true) return [];
  return lists.filter((list) => list.entity_id !== source && available(list) && list.attributes[MOVE] === true);
}

function localFields(date) {
  const pad = (n) => String(n).padStart(2, "0");
  return {
    date: `${String(date.getFullYear()).padStart(4, "0")}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`,
    time: `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`,
  };
}

function inputDue(due) {
  if (due == null) return { date: "", time: "" };
  if (!due.includes("T")) return { date: due, time: "" };
  const parsed = new Date(due);
  if (Number.isNaN(parsed.getTime())) throw new Error("無法讀取提醒時間，請用 Apple 提醒事項編輯。");
  return localFields(parsed);
}

const dateLabel = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "numeric", year: "numeric" });
const timeLabel = new Intl.DateTimeFormat("en-HK", { hour: "numeric", minute: "2-digit", hour12: true });

function displayDue(due, now = new Date()) {
  if (due == null) return null;
  const timed = due.includes("T");
  const when = new Date(timed ? due : `${due}T12:00:00`);
  if (!Number.isFinite(when.getTime())) return { text: "時間無法顯示", overdue: false };
  const day = localFields(when).date;
  const today = localFields(now).date;
  const delta = (Date.parse(day) - Date.parse(today)) / 86400000;
  const label = ({ "-1": "尋日", 0: "今日", 1: "聽日" })[delta] ?? dateLabel.format(when);
  return { text: timed ? `${label}，${timeLabel.format(when)}` : label,
    overdue: timed ? when < now : day < today };
}

function sameDue(a, b) {
  if (a === b) return true;
  // The list and subscription endpoints omit or serialize empty due dates differently.
  if (a == null || b == null) return a == null && b == null;
  // Date-only reminders are calendar dates, not instants.
  if (!a.includes("T") || !b.includes("T")) return false;
  const instant = Date.parse(a);
  return Number.isFinite(instant) && instant === Date.parse(b);
}

function fullTime(time) { return time.length === 5 ? `${time}:00` : time; }

function dueFields(date, time) {
  if (!date && time) throw new Error("設定時間前要先揀日期。");
  if (!time) return { due_date: date || null };
  time = fullTime(time);
  const when = new Date(`${date}T${time}`);
  if (!Number.isFinite(when.getTime())) throw new Error("日期或時間無效。");
  const check = localFields(when);
  if (check.date !== date || check.time !== time) throw new Error("呢個本地時間不存在，請揀另一個時間。");
  // A repeated wall-clock time during DST rollback is not an unambiguous instant.
  for (const hours of [-24, 24]) {
    const other = new Date(when.getTime() + hours * 3600000);
    const delta = other.getTimezoneOffset() - when.getTimezoneOffset();
    if (delta) {
      const candidate = localFields(new Date(when.getTime() + delta * 60000));
      if (candidate.date === date && candidate.time === time) {
        throw new Error("呢個時間因夏令時間轉換而有兩個可能，請揀另一個時間或用 Apple 提醒事項。");
      }
    }
  }
  return { due_datetime: when.toISOString().replace(".000Z", "Z") };
}

function planSave(source, item, fields, states) {
  const old = inputDue(item.due);
  const dueChanged = fields.date !== old.date || fullTime(fields.time) !== old.time;
  const titleChanged = fields.title !== (item.summary ?? "");
  if (fields.destination && fields.destination !== source) {
    if (dueChanged || titleChanged) throw new Error("請先儲存標題或日期時間，再另一次儲存移動。");
    if (!moveTargets(states, source).some((list) => list.entity_id === fields.destination)) {
      throw new Error("來源或目的清單暫時唔可移動，請檢查整合設定。");
    }
    return ["mac_reminders_bridge", "move_reminder", { source, destination: fields.destination, item: item.uid }];
  }
  if (!dueChanged && !titleChanged) return null;
  if (!canEdit(states[source])) throw new Error("未開啟來源清單嘅編輯權限，或者清單暫時離線。");
  if (titleChanged && (!fields.title.trim() || [...fields.title].length > 180)) {
    throw new Error("請輸入標題（最多 180 個字元）。");
  }
  const data = { item: item.uid };
  if (titleChanged) data.rename = fields.title;
  if (dueChanged) Object.assign(data, dueFields(fields.date, fields.time));
  return ["todo", "update_item", data, { entity_id: source }];
}

function option(value, label) { return new Option(label, value); }

class MacRemindersEditor extends HTMLElement {
  constructor() {
    super();
    this._root = this.attachShadow({ mode: "open" });
    this._epoch = 0;
    this._historyRequest = 0;
    this._saving = false;
    this._items = [];
    this._root.innerHTML = `
      <style>
        :host { display: block; color: var(--primary-text-color); }
        header { display: flex; gap: 12px; align-items: center; padding: 12px 16px; background: var(--app-header-background-color, var(--card-background-color)); color: var(--app-header-text-color, var(--primary-text-color)); }
        h1 { margin: 0; font-size: 1.25rem; }
        main { container-type: inline-size; }
        .layout { display: grid; grid-template-columns: minmax(180px, 26%) minmax(0, 1fr); min-height: calc(100vh - 56px); }
        .lists, .detail { min-width: 0; padding: 16px; }
        .lists { background: var(--secondary-background-color, #f4f4f4); border-inline-end: 1px solid var(--divider-color, #bbb); }
        .lists h2, #status, #completion { font-size: .875rem; color: var(--secondary-text-color, #666); }
        #status:empty { display: none; }
        .list-button, .reminder { display: flex; align-items: center; gap: 10px; width: 100%; text-align: start; border: 0; background: transparent; }
        .list-button[aria-current="true"] { background: var(--divider-color, #dcdcdc); font-weight: 600; }
        .list-icon { flex: none; display: grid; place-items: center; width: 24px; height: 24px; border-radius: 50%; background: var(--primary-color, #1769aa); color: var(--text-primary-color, white); font-size: 14px; }
        .list-label, .title { min-width: 0; overflow-wrap: anywhere; }
        .list-count { margin-inline-start: auto; color: var(--secondary-text-color, #666); }
        .detail-header { display: flex; justify-content: space-between; align-items: start; gap: 12px; }
        .detail-header h2 { flex: 1; min-width: 0; display: flex; justify-content: space-between; font-size: clamp(1.5rem, 4vw, 2.25rem); line-height: 1.2; margin: 0; color: var(--primary-color, #1769aa); overflow-wrap: anywhere; }
        #refresh { flex: none; }
        #count { padding-inline-start: .5em; font-weight: normal; }
        .buttons { display: flex; gap: 10px; align-items: end; flex-wrap: wrap; }
        label { display: grid; gap: 5px; }
        select, input, button { color: var(--primary-text-color); background: var(--card-background-color); border: 1px solid var(--divider-color, #999); border-radius: 8px; font: inherit; padding: 9px; min-height: 40px; box-sizing: border-box; max-width: 100%; }
        button { cursor: pointer; }
        button:disabled { opacity: .55; cursor: not-allowed; }
        button:focus-visible { outline: 2px solid var(--primary-color, #1769aa); outline-offset: -2px; }
        ul { margin: 0; padding: 0; list-style: none; }
        #history { margin-block-start: 20px; border-top: 1px solid var(--divider-color, #bbb); padding-block-start: 12px; }
        #history summary { cursor: pointer; font-weight: 600; }
        .history-label { padding: 8px 4px; border-bottom: 1px solid var(--divider-color, #bbb); }
        .history-label small, #history-status { display: block; color: var(--secondary-text-color, #666); }
        #history-status:empty { display: none; }
        .row { display: grid; grid-template-columns: 44px minmax(0, 1fr); align-items: start; }
        .reminder { display: grid; gap: 2px; min-height: 44px; padding: 8px 4px; border-radius: 0; border-bottom: 1px solid var(--divider-color, #bbb); }
        .reminder:hover, .list-button:hover { background: var(--ha-card-background, var(--card-background-color, #eee)); }
        .complete { width: 44px; height: 44px; display: grid; place-items: center; border: 0; background: transparent; padding: 0; }
        .complete::before { content: ""; width: 18px; height: 18px; box-sizing: border-box; border: 1.5px solid var(--secondary-text-color, #777); border-radius: 50%; }
        .reopen::before { content: "✓"; display: grid; place-items: center; font-size: 12px; line-height: 1; background: var(--primary-color, #1769aa); color: var(--text-primary-color, white); border-color: transparent; }
        .complete:not(:disabled):hover::before, .complete[aria-busy="true"]::before { border-color: var(--primary-color, #1769aa); background: var(--primary-color, #1769aa); box-shadow: inset 0 0 0 3px var(--card-background-color, white); }
        small { color: var(--secondary-text-color, #666); }
        .overdue { color: var(--error-color, #c0392b); }
        @container (max-width: 520px) {
          .layout { grid-template-columns: minmax(0, 1fr); min-height: 0; }
          .lists { border-inline-end: 0; border-bottom: 1px solid var(--divider-color, #bbb); }
          #list { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 145px), 1fr)); gap: 4px; }
        }
        dialog { background: var(--card-background-color); color: var(--primary-text-color); width: min(440px, calc(100% - 28px)); max-height: calc(100dvh - 28px); padding: 18px; border: 1px solid var(--divider-color); border-radius: 12px; box-sizing: border-box; }
        dialog::backdrop { background: rgba(0, 0, 0, .5); }
        h2 { margin: 0 0 12px; font-size: 1.15rem; }
        form { display: grid; gap: 12px; }
        .dates { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 10px; }
        .buttons { justify-content: end; }
        .save { background: var(--primary-color, #1769aa); color: var(--text-primary-color, white); }
        .error { color: var(--error-color, #c0392b); }
        [hidden] { display: none !important; }
      </style>
      <header><ha-menu-button></ha-menu-button><h1>iCloud 提醒事項</h1></header>
      <main>
        <div class="layout">
          <nav class="lists" aria-labelledby="list-label"><h2 id="list-label">我嘅清單</h2><ul id="list"></ul></nav>
          <section class="detail" aria-labelledby="list-name">
            <div class="detail-header"><h2><span id="list-name">提醒事項</span><span id="count"></span></h2><button id="refresh" type="button">重新整理</button></div>
            <p id="status" role="status"></p>
            <p id="completion" role="status" hidden></p>
            <p id="completion-error" class="error" role="alert" hidden></p>
            <ul id="items" aria-label="未完成提醒"></ul>
            <details id="history" hidden>
              <summary>已完成 · 最近 30 日</summary>
              <p id="history-status" role="status"></p>
              <ul id="history-items" aria-label="最近完成嘅提醒"></ul>
              <button id="history-more" type="button" hidden>顯示更多</button>
            </details>
          </section>
        </div>
      </main>
      <dialog aria-labelledby="editor-title">
        <form>
          <h2 id="editor-title">編輯提醒事項</h2>
          <label>標題<input id="title" type="text"></label>
          <div class="dates"><label>日期<input id="date" type="date"></label><label>時間<input id="time" type="time" step="1"></label></div>
          <label>移動到另一清單<select id="destination"></select></label>
          <small id="hint"></small>
          <div id="error" class="error" role="alert" hidden></div>
          <div class="buttons"><button id="cancel" type="button">取消</button><button id="save" class="save" type="submit">儲存</button></div>
        </form>
      </dialog>`;
    this._get("refresh").addEventListener("click", () => this._select(this._source));
    this._get("history").addEventListener("toggle", () => {
      if (this._get("history").open) this._loadHistory(true);
    });
    this._get("history-more").addEventListener("click", () => {
      this._historyShown += 50;
      this._drawHistory();
    });
    this._get("cancel").addEventListener("click", () => this._dialog.close());
    this._get("date").addEventListener("input", () => { if (!this._get("date").value) this._get("time").value = ""; });
    this._get("destination").addEventListener("change", () => this._renderFields());
    this._root.querySelector("form").addEventListener("submit", (event) => { event.preventDefault(); void this._save(); });
    this._dialog.addEventListener("cancel", (event) => { if (this._saving) event.preventDefault(); });
    this._dialog.addEventListener("close", () => { this._editing = null; });
  }

  _get(id) { return this._root.getElementById(id); }
  get _dialog() { return this._root.querySelector("dialog"); }

  set hass(value) {
    const before = this._hass;
    this._hass = value;
    if (this.isConnected) {
      const replaced = before?.connection !== value?.connection;
      this._renderLists(replaced || (!available(before?.states?.[this._source]) && available(value?.states?.[this._source])));
    }
  }

  connectedCallback() { this._renderLists(true); }
  disconnectedCallback() {
    this._stop();
    if (this._dialog.open) this._dialog.close();
  }

  _renderLists(force) {
    const lists = bridgeLists(this._hass?.states);
    const previous = this._source;
    const source = lists.some((list) => list.entity_id === previous) ? previous : (lists[0]?.entity_id || "");
    const signature = JSON.stringify(lists.map((state) => state.entity_id));
    if (signature !== this._signature) {
      this._signature = signature;
      this._get("list").replaceChildren(...lists.map(({ entity_id: id }) => {
        const row = document.createElement("li");
        const button = document.createElement("button");
        const icon = document.createElement("span");
        const label = document.createElement("span");
        const count = document.createElement("span");
        button.type = "button";
        button.className = "list-button";
        button.dataset.entity = id;
        icon.className = "list-icon";
        icon.setAttribute("aria-hidden", "true");
        icon.textContent = "☷";
        label.className = "list-label";
        count.className = "list-count";
        button.append(icon, label, count);
        button.addEventListener("click", () => { if (this._source !== id) this._select(id); });
        row.append(button);
        return row;
      }));
    }
    this._get("refresh").disabled = !lists.length;
    const permissions = JSON.stringify(lists.map((state) => [state.entity_id, nameOf(state), state.attributes[MOVE], canEdit(state), !!available(state)]));
    if (permissions !== this._permissionSignature) {
      this._permissionSignature = permissions;
      if (this._dialog.open && this._editing && !this._saving) this._refreshDestination();
    }
    if (force || source !== previous) this._select(source);
    else {
      this._updateListDisplay();
      this._loadHistory();
    }
  }

  _updateListDisplay() {
    const states = this._hass?.states;
    for (const button of this._get("list").querySelectorAll("button")) {
      const state = states[button.dataset.entity];
      if (!state) continue;
      button.querySelector(".list-label").textContent = nameOf(state);
      button.querySelector(".list-count").textContent = available(state) && /^\d+$/.test(state.state) ? state.state : "—";
      button.setAttribute("aria-current", String(button.dataset.entity === this._source));
    }
    const state = states?.[this._source];
    this._get("list-name").textContent = state ? nameOf(state) : "提醒事項";
    this._get("count").textContent = this._loaded ? this._items.length : "";
    this._updateCompleteButtons();
  }

  _stop() {
    this._epoch++;
    this._historyRequest++;
    if (this._unsubscribe) {
      this._unsubscribe.then((unsubscribe) => unsubscribe()).catch(() => {});
      this._unsubscribe = null;
    }
  }

  _select(source, notice = "") {
    this._stop();
    const epoch = this._epoch;
    const sameList = this._source === source;
    this._source = source;
    this._items = [];
    this._loaded = false;
    const details = this._get("history");
    if (!sameList) details.open = false;
    details.hidden = !source;
    this._historySignature = undefined;
    this._historyRows = [];
    this._historyShown = 50;
    this._get("history-status").textContent = "";
    this._drawHistory();
    this._loadHistory();
    this._completionMessage("");
    this._updateListDisplay();
    this._drawItems();
    const status = this._get("status");
    if (!source || !this._hass) { status.textContent = "未有已同步嘅 iCloud 清單。"; return; }
    status.textContent = notice || "載入提醒事項中…";
    this._unsubscribe = this._hass.connection.subscribeMessage((result) => {
      if (epoch !== this._epoch || !this.isConnected) return;
      this._loaded = true;
      this._items = (result.items ?? []).filter((item) => item.status === "needs_action" && item.uid);
      this._drawItems();
      this._updateListDisplay();
      status.textContent = notice || (this._items.length ? "" : "呢張清單冇未完成提醒。");
      notice = "";
    }, { type: "todo/item/subscribe", entity_id: source });
    this._unsubscribe.catch(() => {
      if (epoch === this._epoch) status.textContent = "暫時讀唔到清單。請等 Mac 同步，再按「重新整理」。";
    });
  }

  async _loadHistory(force = false) {
    const source = this._source;
    if (!source || !this._hass || !this._get("history").open) return;
    const state = this._hass.states?.[source];
    const signature = JSON.stringify([state?.attributes?.mac_reminders_history_revision, !!available(state), canComplete(state)]);
    if (!force && this._historySignature === signature) return;
    this._historySignature = signature;
    const request = ++this._historyRequest;
    const status = this._get("history-status");
    if (!this._historyRows?.length) status.textContent = "載入完成紀錄中…";
    try {
      const result = await this._hass.callWS({type: "mac_reminders_bridge/history", entity_id: source});
      if (request !== this._historyRequest || !this.isConnected) return;
      this._historyRows = result.status === "ready" && Array.isArray(result.items) ? result.items : [];
      status.textContent = result.status === "unsupported" ? "未收到支援完成紀錄嘅 Mac 同步，請確認 Mac bridge 已升級。"
        : result.status !== "ready" ? "未收到最新完成紀錄，請等 Mac 同步。"
        : result.more ? "只顯示最近 30 日內最新嘅 1,000 項。"
        : this._historyRows.length ? "" : "最近 30 日冇已完成提醒。";
    } catch {
      if (request !== this._historyRequest || !this.isConnected) return;
      this._historyRows = [];
      status.textContent = "暫時讀唔到完成紀錄，請稍後重新整理。";
    }
    this._drawHistory();
  }

  _drawHistory() {
    const source = this._source;
    const rows = this._historyRows ?? [];
    const shown = this._historyShown ?? 50;
    this._get("history-items").replaceChildren(...rows.slice(0, shown).map((item) => {
      const row = document.createElement("li");
      row.className = "row history-row";
      const toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "complete reopen";
      toggle.dataset.uid = item.uid;
      toggle.dataset.recurring = String(item.recurring);
      toggle.setAttribute("aria-label", `標記未完成：${item.title || "（無標題）"}`);
      toggle.addEventListener("click", () => void this._reopen(source, item));
      const label = document.createElement("div");
      label.className = "history-label";
      const title = document.createElement("span");
      title.className = "title";
      title.textContent = item.title || "（無標題）";
      const completed = document.createElement("small");
      const when = new Date(item.completed_ms);
      if (Number.isFinite(when.getTime())) completed.textContent = `${dateLabel.format(when)} ${timeLabel.format(when)}`;
      label.append(title, completed);
      row.append(toggle, label);
      return row;
    }));
    this._get("history-more").hidden = rows.length <= shown;
    this._updateCompleteButtons();
  }

  async _reopen(source, item) {
    if (this._completion || this._saving || this._dialog.open || this._source !== source || item.recurring
        || !canComplete(this._hass?.states?.[source]) || !this._historyRows.includes(item)) return;
    this._completion = { source, uid: item.uid };
    this._updateCompleteButtons();
    this._completionMessage("等候 Mac 確認…");
    try {
      await this._hass.callWS({type: "mac_reminders_bridge/reopen", entity_id: source, uid: item.uid, rev: item.rev});
      if (this.isConnected && this._source === source) {
        this._completionMessage("已標記未完成。");
        void this._loadHistory(true);
      }
    } catch (err) {
      if (this.isConnected && this._source === source) this._completionMessage("",
        `未能確認重新開啟。請先喺 Apple 提醒事項核對。${err?.message ? `（${err.message}）` : ""}`);
    } finally {
      this._completion = null;
      this._updateCompleteButtons();
    }
  }

  _drawItems() {
    const source = this._source;
    const now = new Date();
    const rows = this._items.map((item) => {
      const li = document.createElement("li");
      const complete = document.createElement("button");
      const button = document.createElement("button");
      const title = document.createElement("span");
      li.className = "row";
      complete.type = button.type = "button";
      complete.className = "complete";
      complete.dataset.uid = item.uid;
      button.className = "reminder";
      title.className = "title";
      title.textContent = item.summary || "（無標題）";
      complete.setAttribute("aria-label", `標記完成：${title.textContent}`);
      complete.addEventListener("click", () => void this._complete(source, item.uid));
      button.append(title);
      const display = displayDue(item.due, now);
      if (display) {
        const due = document.createElement("small");
        due.textContent = display.text;
        due.classList.toggle("overdue", display.overdue);
        button.append(due);
      }
      button.addEventListener("click", () => this._open(item));
      li.append(complete, button);
      return li;
    });
    this._get("items").replaceChildren(...rows);
    this._updateCompleteButtons();
  }

  _updateCompleteButtons() {
    const state = this._hass?.states?.[this._source];
    const enabled = canComplete(state);
    for (const button of this._root.querySelectorAll(".complete")) {
      const reopen = button.classList.contains("reopen");
      const recurring = reopen && button.dataset.recurring === "true";
      button.disabled = recurring || !enabled || !!this._completion;
      const busy = this._completion?.source === this._source && this._completion.uid === button.dataset.uid;
      button.setAttribute("aria-busy", String(busy));
      button.title = busy ? "等候 Mac 確認…" : !available(state) ? "清單暫時離線"
        : recurring ? "重複提醒請喺 Apple 提醒事項處理" : enabled ? (reopen ? "標記未完成" : "標記完成") : "未授權喺 HA 更改完成狀態";
    }
  }

  _completionMessage(message, error = "") {
    this._get("completion").textContent = message;
    this._get("completion").hidden = !message;
    this._get("completion-error").textContent = error;
    this._get("completion-error").hidden = !error;
  }

  async _complete(source, uid) {
    if (this._completion || this._saving || this._dialog.open || this._source !== source
        || !canComplete(this._hass?.states?.[source]) || !this._items.some((item) => item.uid === uid)) return;
    this._completion = { source, uid };
    this._updateCompleteButtons();
    this._completionMessage("等候 Mac 確認…");
    try {
      await this._hass.callService("todo", "update_item", { item: uid, status: "completed" }, { entity_id: source });
      if (this.isConnected && this._source === source) this._completionMessage("已標記完成。");
      // Leave item visibility to the subscription; do not hide an item on an unconfirmed request.
    } catch (err) {
      if (this.isConnected && this._source === source) this._completionMessage("",
        `未能確認完成。請先喺 Apple 提醒事項核對，再決定要唔要重試。${err?.message ? `（${err.message}）` : ""}`);
    } finally {
      this._completion = null;
      this._updateCompleteButtons();
    }
  }

  _open(item) {
    if (this._saving || this._dialog.open) return;
    let due;
    try { due = inputDue(item.due); }
    catch (err) { this._get("status").textContent = err.message; return; }
    this._editing = { source: this._source, item: { ...item } };
    this._get("title").value = item.summary ?? "";
    this._get("date").value = due.date;
    this._get("time").value = due.time;
    this._get("destination").replaceChildren();
    this._showError("");
    this._refreshDestination();
    this._dialog.showModal();
  }

  _refreshDestination() {
    const { source } = this._editing;
    const select = this._get("destination");
    const old = select.value;
    const targets = moveTargets(this._hass.states, source);
    select.replaceChildren(option("", "保留喺目前清單"), ...targets.map((list) => option(list.entity_id, nameOf(list))));
    if (old && !targets.some((list) => list.entity_id === old)) {
      // Retain the intended operation, so Save cannot silently become an ordinary edit.
      select.append(option(old, "原目的清單已唔可用"));
      if (this._get("error").hidden) this._showError("原先揀嘅目的清單已唔可用。請檢查設定再選擇。");
    }
    if (old) select.value = old;
    this._renderFields();
  }

  _renderFields() {
    const state = this._hass.states[this._editing.source];
    const destination = this._get("destination");
    const moving = !!destination.value;
    for (const id of ["title", "date", "time"]) this._get(id).disabled = this._saving || moving || !canEdit(state);
    destination.disabled = this._saving || destination.options.length < 2;
    this._get("cancel").disabled = this._saving;
    this._get("save").disabled = this._saving || (!canEdit(state) && !moving);
    this._get("save").textContent = this._saving ? "等候 Mac 確認…" : "儲存";
    this._get("hint").textContent = moving ? "今次只移動；如改過標題或日期時間，請先切返目前清單儲存。"
      : "日期時間按呢部裝置嘅時區顯示。改內容同移動要分兩次儲存。";
  }

  _showError(message) {
    this._get("error").textContent = message;
    this._get("error").hidden = !message;
  }

  async _save() {
    if (this._saving || !this._editing) return;
    if (this._completion) { this._showError("等 Mac 確認完成操作後，再儲存修改。"); return; }
    const { source, item } = this._editing;
    const hass = this._hass;
    const fields = Object.fromEntries(["title", "date", "time", "destination"].map((id) => [id, this._get(id).value]));
    try {
      this._showError("");
      const args = planSave(source, item, fields, hass.states);
      if (!args) { this._dialog.close(); return; }
      this._saving = true;
      this._renderFields();
      const list = await hass.callWS({ type: "todo/item/list", entity_id: source });
      const current = list.items?.find((row) => row.uid === item.uid);
      if (!current || current.status !== item.status || current.summary !== item.summary || !sameDue(current.due, item.due)) {
        throw new Error("呢項提醒已經變更。請關閉視窗並重新開啟，唔會覆蓋新資料。");
      }
      if (!this.isConnected || !this._dialog.open) return;
      // Recheck live permissions after the asynchronous refresh, before sending anything.
      const currentArgs = planSave(source, item, fields, this._hass.states);
      await this._hass.callService(...currentArgs);
      if (!this.isConnected) return;
      this._dialog.close();
      this._select(fields.destination || source, fields.destination ? "已移動提醒事項。" : "已儲存提醒事項。");
    } catch (err) {
      this._showError(err?.message || "Mac 未確認操作。請先核對清單，唔好即刻重試。");
    } finally {
      this._saving = false;
      if (this._dialog.open && this._editing) this._refreshDestination();
    }
  }
}

if (!customElements.get("mac-reminders-editor")) customElements.define("mac-reminders-editor", MacRemindersEditor);
export { bridgeLists, displayDue, inputDue, dueFields, moveTargets, planSave };
