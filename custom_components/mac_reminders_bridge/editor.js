const MOVE = "mac_reminders_move";
const CAN_EDIT_TIME = 16 | 32;

function bridgeLists(states) {
  return Object.values(states ?? {}).filter((state) =>
    state.entity_id.startsWith("todo.") && state.attributes?.mac_reminders_bridge === true)
    .sort((a, b) => nameOf(a).localeCompare(nameOf(b)) || a.entity_id.localeCompare(b.entity_id));
}

function nameOf(state) { return state.attributes.friendly_name || state.entity_id; }
function available(state) { return state && !["unknown", "unavailable"].includes(state.state); }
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
    this._saving = false;
    this._items = [];
    this._root.innerHTML = `
      <style>
        :host { display: block; color: var(--primary-text-color); }
        header { display: flex; gap: 12px; align-items: center; padding: 12px 16px; background: var(--app-header-background-color, var(--card-background-color)); color: var(--app-header-text-color, var(--primary-text-color)); }
        h1 { margin: 0; font-size: 1.25rem; }
        main { box-sizing: border-box; max-width: 760px; margin: auto; padding: 16px; }
        .filters, .buttons { display: flex; gap: 10px; align-items: end; flex-wrap: wrap; }
        label { display: grid; gap: 5px; }
        select, input, button { color: var(--primary-text-color); background: var(--card-background-color); border: 1px solid var(--divider-color, #999); border-radius: 8px; font: inherit; padding: 9px; min-height: 40px; box-sizing: border-box; max-width: 100%; }
        button { cursor: pointer; }
        button:disabled { opacity: .55; cursor: not-allowed; }
        ul { padding: 0; list-style: none; }
        li button { width: 100%; display: flex; justify-content: space-between; align-items: baseline; flex-wrap: wrap; text-align: left; gap: 6px 12px; margin-bottom: 8px; }
        .title { overflow-wrap: anywhere; min-width: 0; }
        small { color: var(--secondary-text-color); }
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
        <div class="filters"><label>目前清單<select id="list"></select></label><button id="refresh" type="button">重新整理</button></div>
        <p id="status" role="status" aria-live="polite"></p>
        <ul id="items" aria-label="未完成提醒"></ul>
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
    this._get("list").addEventListener("change", (event) => this._select(event.target.value));
    this._get("refresh").addEventListener("click", () => this._select(this._source));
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
    const signature = JSON.stringify(lists.map((state) => [state.entity_id, nameOf(state), state.attributes[MOVE], state.attributes.supported_features, available(state)]));
    const select = this._get("list");
    const previous = this._source;
    if (signature !== this._signature) {
      this._signature = signature;
      select.replaceChildren(...lists.map((state) => option(state.entity_id, nameOf(state))));
      select.disabled = !lists.length;
      this._get("refresh").disabled = !lists.length;
      if (this._editing && !this._saving) this._refreshDestination();
    }
    const source = lists.some((list) => list.entity_id === previous) ? previous : (lists[0]?.entity_id || "");
    select.value = source;
    if (force || source !== previous) this._select(source);
  }

  _stop() {
    this._epoch++;
    if (this._unsubscribe) {
      this._unsubscribe.then((unsubscribe) => unsubscribe()).catch(() => {});
      this._unsubscribe = null;
    }
  }

  _select(source, notice = "") {
    this._stop();
    const epoch = this._epoch;
    this._source = source;
    this._get("list").value = source;
    this._items = [];
    this._drawItems();
    const status = this._get("status");
    if (!source || !this._hass) { status.textContent = "未有已同步嘅 iCloud 清單。"; return; }
    status.textContent = notice || "載入提醒事項中…";
    this._unsubscribe = this._hass.connection.subscribeMessage((result) => {
      if (epoch !== this._epoch || !this.isConnected) return;
      this._items = (result.items ?? []).filter((item) => item.status === "needs_action" && item.uid);
      this._drawItems();
      status.textContent = notice || (this._items.length ? "點選提醒事項開啟編輯。" : "呢張清單冇未完成提醒。");
      notice = "";
    }, { type: "todo/item/subscribe", entity_id: source });
    this._unsubscribe.catch(() => {
      if (epoch === this._epoch) status.textContent = "暫時讀唔到清單。請等 Mac 同步，再按「重新整理」。";
    });
  }

  _drawItems() {
    const rows = this._items.map((item) => {
      const li = document.createElement("li");
      const button = document.createElement("button");
      const title = document.createElement("span");
      const due = document.createElement("small");
      title.className = "title";
      title.textContent = item.summary || "（無標題）";
      try {
        const fields = inputDue(item.due);
        due.textContent = [fields.date, fields.time].filter(Boolean).join(" ");
      } catch { due.textContent = "時間無法顯示"; }
      button.append(title, due);
      button.addEventListener("click", () => this._open(item));
      li.append(button);
      return li;
    });
    this._get("items").replaceChildren(...rows);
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
export { bridgeLists, inputDue, dueFields, moveTargets, planSave };
