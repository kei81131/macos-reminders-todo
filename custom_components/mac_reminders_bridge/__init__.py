"""Local, Mac-initiated Reminders bridge with one-time enrollment."""
import asyncio
from datetime import timedelta
from pathlib import Path
import json
import secrets
import time
import uuid

from aiohttp import web
from cryptography.exceptions import InvalidTag
import probatio

from homeassistant.components import frontend, panel_custom, webhook, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval

from .protocol import (ACTIVE_PAGE_SIZE, ACTIVE_PAGE_TTL, COMMAND_MS, FRESH_MS, HISTORY_DAYS_MS, HISTORY_TTL, MAX_BOX, MAX_ITEMS, PAIR,
                       REQUEST, RESPONSE, REQ_ID, derive_key, edit_matches, next_occurrence_ms, occurrence_uid, repeat_completion_matches,
                       parse_due, repeat_diagnostics, route_token, route_window, seal, unseal, valid_ack, valid_id,
                       validate_active_page, validate_catalog, validate_header, validate_history, validate_lists)
from .route_checks import RouteChecks

DOMAIN = "mac_reminders_bridge"
SIGNAL = f"{DOMAIN}_snapshot"
EVENT = "mac_reminders_bridge_test"
PLATFORMS = [Platform.TODO]
MAX_ALARMS = 250
MOVE_SERVICE = "move_reminder"
ROUTE_SERVICE = "route_repeat"
EDITOR_PANEL = "icloud-reminders"
OPT_SHOW_EDITOR = "show_editor"
OPT_SHOW_NATIVE_HISTORY = "show_native_history"
OPT_ATTRIBUTE_LISTS = "attribute_lists"
EDITOR_URL = f"/api/{DOMAIN}/editor.js"


def _attribute_lists(options):
    """Never treat a malformed preference (such as a single string) as opt-in."""
    slots = options.get(OPT_ATTRIBUTE_LISTS, [])
    if not isinstance(slots, (list, tuple)) or not all(isinstance(k, str) for k in slots):
        return frozenset()
    return frozenset(slots).intersection(options.get("names", {}))


def now_ms():
    return time.time_ns() // 1_000_000


def response(body, status=200):
    return web.Response(body=body, status=status, content_type="application/octet-stream",
                        headers={"Cache-Control": "no-store"})


class Bridge:
    def __init__(self, hass, entry):
        self.hass, self.entry = hass, entry
        self.key = bytes.fromhex(entry.data["key"]) if "key" in entry.data else None
        self.pairing = None
        self.last = None
        self.received = None
        self.items_at = None
        self.sid = None
        self.online = False
        self.edit_v1 = False
        self.move_v1 = False
        self.move_rename_v1 = False
        self.route_repeat_v1 = False
        self.route_cleanup_v1 = False
        self.active_paging_v1 = False
        self.active_scan = None
        self.history_scope = None  # (Mac session, authorized selection policy)
        self.history = {}
        self.history_pages = {}
        self.history_last = {}
        self.history_revision = 0
        self.catalog = {}
        self.lists = {}
        self.repeat_diagnostics = {}
        self.route_checks = RouteChecks(self)
        self.pending = None
        self.last_alarm_event = None

    @callback
    def issue_pairing(self, token):
        self.pairing = (token, time.monotonic() + 600)
        return token

    @callback
    def pair_valid(self, token):
        return self.key is None and self.pairing is not None and time.monotonic() < self.pairing[1] and secrets.compare_digest(self.pairing[0], token)

    @property
    def selection(self):
        return self.entry.options.get("names", {})

    @property
    def attribute_lists(self):
        return _attribute_lists(self.entry.options)

    @property
    def writable(self):
        return self.entry.options.get("write", [])

    @property
    def editable(self):
        return self.entry.options.get("edit", [])

    @property
    def movable(self):
        return self.entry.options.get("move", [])

    @property
    def policy(self):
        return self.entry.options.get("policy", "unselected")

    @property
    def show_native_history(self):
        return self.entry.options.get(OPT_SHOW_NATIVE_HISTORY) is True

    @callback
    def refresh_availability(self, _=None):
        clock = time.monotonic()
        old = (self.online, self.items_at)
        if self.received is not None and clock - self.received > FRESH_MS / 1000:
            self.online = False
        if self.items_at is not None and clock - self.items_at > FRESH_MS / 1000:
            self.items_at = None
        if self.active_scan and (clock - self.active_scan["received"] > ACTIVE_PAGE_TTL
                                 or self.active_scan["scope"][1] != self.policy):
            self.active_scan = None
        expired = {slot for slot, (_, _, received) in self.history.items() if clock - received > HISTORY_TTL}
        for slot in expired:
            self.history.pop(slot)
        for slot, (_, _, started) in tuple(self.history_pages.items()):
            if clock - started > HISTORY_TTL:
                self.history_pages.pop(slot)
        # Entity subscribers cache the projected history. Notify them when an
        # item crosses the rolling cutoff even if the Mac sends no changed rows.
        history_changed = bool(expired)
        cutoff = now_ms() - HISTORY_DAYS_MS
        for slot, (rows, more, received) in self.history.items():
            if rows and rows[-1]["completed_ms"] < cutoff:
                self.history[slot] = ([r for r in rows if r["completed_ms"] >= cutoff], more, received)
                history_changed = True
        if history_changed:
            self.history_revision += 1
        if history_changed or old != (self.online, self.items_at):
            async_dispatcher_send(self.hass, SIGNAL)

    def history_view(self, slot):
        if self.history_scope != (self.sid, self.policy):
            return {"status": "unsupported", "items": [], "more": False}
        snapshot = self.history.get(slot)
        if (not self.online or slot not in self.catalog or snapshot is None
            or time.monotonic() - snapshot[2] > HISTORY_TTL):
            return {"status": "waiting", "items": [], "more": False}
        rows, more, _ = snapshot
        cutoff = now_ms() - HISTORY_DAYS_MS
        return {"status": "ready", "items": [r for r in rows if r["completed_ms"] >= cutoff], "more": more}

    def _receive_history(self, data):
        ts = data["ts"]
        page = validate_history(data["history"], ts)
        slot = page["slot"]
        if (not self.online or self.received is None or time.monotonic() - self.received > FRESH_MS / 1000
            or data.get("policy") != self.policy
            or self.history_scope != (data["sid"], self.policy)
            or slot not in self.selection or slot not in self.catalog):
            return response(b"", 409)
        if ts <= self.history_last.get(slot, 0):
            return response(b"", 409)
        clock = time.monotonic()
        if page["offset"] == 0:
            rows, started = [], clock
        else:
            batch = self.history_pages.get(slot)
            if (not batch or batch[0] != page["scan"] or len(batch[1]) != page["offset"]
                or clock - batch[2] > HISTORY_TTL):
                return response(b"", 409)
            _, rows, started = batch
        rows = rows + page["rows"]
        if page["last"]:
            if len({r["uid"] for r in rows}) != len(rows):
                raise ValueError("duplicate history UID")
            self.history_pages.pop(slot, None)
            # A newer active scan is authoritative for reopened items.
            active = {uid for active_rows in self.lists.values() for uid in active_rows}
            rows = sorted((r for r in rows if r["uid"] not in active and r["completed_ms"] >= ts - HISTORY_DAYS_MS),
                          key=lambda r: (-r["completed_ms"], r["uid"]))
            more = page["more"]
            before = self.history.get(slot)
            self.history[slot] = (rows, more, clock)
            if before is None or before[:2] != (rows, more):
                self.history_revision += 1
                async_dispatcher_send(self.hass, SIGNAL)
        else:
            self.history_pages[slot] = (page["scan"], rows, started)
        self.history_last[slot] = ts
        return response(seal(self.key, RESPONSE, {"rid": data["rid"], "paired": True}))

    async def complete(self, slot, uid):
        await self._write(slot, uid)

    async def complete_occurrence(self, slot, uid, displayed_uid):
        await self._write(slot, uid, displayed_uid=displayed_uid)

    async def reopen(self, slot, uid, rev, *, from_native=False):
        await self._write(slot, uid, reopen_rev=rev, from_native=from_native)

    async def edit(self, slot, uid, changes):
        await self._write(slot, uid, changes)

    async def move(self, source, destination, identifier, *, new_title=None):
        if source == destination:
            raise ServiceValidationError("Choose two different reminder lists.")
        if not self.move_v1:
            raise ServiceValidationError("Move requires the updated Mac bridge and a fresh full sync.")
        if not self._write_allowed("move", source, destination):
            raise ServiceValidationError("Enable move permission for both synced lists in the integration settings.")
        if new_title is not None:
            if not self.move_rename_v1:
                raise ServiceValidationError("Move and rename requires an updated Mac bridge and a fresh full sync. Nothing moved.")
            if not self._move_rename_allowed(source):
                raise ServiceValidationError("Enable editing for the source list to move and rename a reminder.")
            if not valid_id(identifier):
                raise ServiceValidationError("Move and rename requires the exact reminder UID, not the title.")
            if (not isinstance(new_title, str) or not 1 <= len(new_title) <= 180 or not new_title.strip()
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in new_title)):
                raise ServiceValidationError("Use a non-empty single-line title (up to 180 characters, no control characters).")
            # The combined action never resolves a missing UID by title.
            matches = [identifier] if identifier in self.lists.get(source, {}) else []
        else:
            matches = [row["uid"] for row in self.lists.get(source, {}).values()
                       if identifier in (row["uid"], row["title"])]
        if len(matches) != 1:
            raise ServiceValidationError("No unique reminder matches. Use the exact title or the UID from todo.get_items.")
        if self._at_legacy_capacity(destination):
            raise ServiceValidationError("The destination list is already at the bridge's 100-item limit.")
        await self._write(source, matches[0], destination=destination, new_title=new_title)

    def cleanup_supported(self, slot):
        # Match the current iCloud name, not a possibly renamed HA entity or cached label.
        return (self.route_cleanup_v1 and self.catalog.get(slot, "").lower() == "repeat"
                and slot in self.editable and slot in self.writable and slot in self.movable
                and slot in self.attribute_lists and self.edit_v1 and self.move_v1)

    async def route_repeat(self, source, destination, identifier, token, title, *, delete_completed=False):
        """Only dispatch the combined operation. Never fall back to move or complete."""
        if type(delete_completed) is not bool or (delete_completed and not self.cleanup_supported(source)):
            raise ServiceValidationError("Cleanup requires the updated Mac and a writable iCloud list named Repeat. Nothing queued.")
        if not self._write_allowed("route_repeat", source, destination):
            raise ServiceValidationError("Routing requires the updated Mac, two authorized lists and source all_todos.")
        if not valid_id(identifier) or not valid_id(token):
            raise ServiceValidationError("Use the exact occurrence ID and repeat_route_token from all_todos.")
        matches = [r for r in self.lists[source].values() if occurrence_uid(r) == identifier]
        if len(matches) != 1 or route_token(matches[0]) != token or not route_window(matches[0].get("alarm"), now_ms()):
            raise ServiceValidationError("Repeat occurrence changed, unsupported or outside the upcoming alarm window.")
        item = matches[0]
        if (not isinstance(title, str) or not title.strip() or len(title) > 180 or not item["title"].startswith(title)
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in title)):
            raise ServiceValidationError("Only the original title or a non-empty prefix without the routing suffix is allowed.")
        await self._write(source, item["uid"], destination=destination, displayed_uid=identifier,
                          new_title=title, delete_completed=delete_completed)

    def _move_rename_allowed(self, source):
        return self.move_rename_v1 and self.edit_v1 and source in self.editable

    def _write_allowed(self, operation, slot, destination, *, from_native=False):
        if operation == "route_repeat":
            return (self.route_repeat_v1 and self.active_paging_v1 and self.edit_v1
                    and slot in self.attribute_lists and destination in self.editable
                    and self._write_allowed("complete_repeat", slot, None)
                    and self._write_allowed("move", slot, destination))
        if operation == "move":
            return (self.move_v1 and slot != destination and slot in self.movable and destination in self.movable
                    and slot in self.selection and destination in self.selection
                    and slot in self.lists and destination in self.lists)
        if operation == "edit":
            return slot in self.editable and self.edit_v1
        if operation == "complete_repeat":
            return (slot in self.writable and slot in self.selection and slot in self.lists
                    and self.history_scope == (self.sid, self.policy))
        if operation == "reopen":
            return (slot in self.writable and slot in self.selection and slot in self.lists
                    and self.history_scope == (self.sid, self.policy)
                    and (self.show_native_history if from_native
                         else self.entry.options.get(OPT_SHOW_EDITOR) is True))
        return slot in self.writable

    def _at_legacy_capacity(self, slot):
        return not self.active_paging_v1 and len(self.lists.get(slot, {})) >= MAX_ITEMS

    def _reopen_candidate(self, slot, uid):
        if self._at_legacy_capacity(slot) or uid in self.lists.get(slot, {}):
            return None
        return next((row for row in self.history_view(slot)["items"] if row["uid"] == uid), None)

    async def _write(self, slot, uid, changes=None, *, destination=None, reopen_rev=None, from_native=False,
                     displayed_uid=None, new_title=None, delete_completed=False):
        operation = ("reopen" if reopen_rev is not None else "move" if destination is not None
                     else "edit" if changes is not None else "complete")
        if displayed_uid is not None:
            operation = "route_repeat" if destination is not None else "complete_repeat"
        # TT1 and Repeat can enter the same minute together. Wait only for the other
        # live operation, never replay it or carry this request across a failed sync.
        previous = self.pending
        if previous and {previous["operation"], operation} == {"move", "route_repeat"}:
            before = self.lists.get(slot, {}).get(uid)
            scope = (self.sid, self.policy)
            try:
                await asyncio.wait_for(previous["settled"].wait(), timeout=COMMAND_MS / 1000 + 3)
            except TimeoutError as err:
                raise HomeAssistantError("Other reminder operation not confirmed. Nothing queued.") from err
            if (not previous["confirmed"] or scope != (self.sid, self.policy) or before is None
                or before != self.lists.get(slot, {}).get(uid)):
                raise HomeAssistantError("Previous operation unconfirmed or reminder changed. Nothing queued.")
        allowed = self._write_allowed(operation, slot, destination, from_native=from_native)
        if delete_completed:
            allowed = allowed and operation == "route_repeat" and self.cleanup_supported(slot)
        if new_title is not None and operation != "route_repeat":
            allowed = allowed and operation == "move" and self._move_rename_allowed(slot)
        self.refresh_availability()
        if (not self.online or self.items_at is None or time.monotonic() - self.items_at > 6
            or not allowed):
            raise HomeAssistantError(f"Mac or list is not ready to {operation} this reminder. Nothing queued.")
        if operation == "reopen":
            item = self._reopen_candidate(slot, uid)
            if self._at_legacy_capacity(slot):
                raise HomeAssistantError("Cannot reopen: this legacy Bridge is limited to 100 active items per list.")
            if not item or item["rev"] != reopen_rev or item["recurring"]:
                raise HomeAssistantError("Cannot reopen this reminder: stale history or recurring reminder. Check Apple Reminders.")
        else:
            item = self.lists.get(slot, {}).get(uid)
            if operation in ("complete_repeat", "route_repeat"):
                if operation == "route_repeat" and (not item or not route_window(item.get("alarm"), now_ms())):
                    raise HomeAssistantError("Alarm no longer upcoming. Nothing queued.")
                if (item is None or next_occurrence_ms(item) is None or occurrence_uid(item) != displayed_uid
                    or (operation == "complete_repeat" and "repeat_next_ms" not in item)):
                    raise HomeAssistantError("Only supported daily occurrences can be completed. Refresh HA or use Apple Reminders.")
            elif item is None or item["recurring"] or (operation != "complete" and item["done"]):
                raise HomeAssistantError(f"Cannot {operation} this reminder from HA. Use Apple Reminders.")
            if item["done"]:
                return
        if self.pending is not None:
            raise HomeAssistantError("Another reminder change is in progress. Please wait.")
        future = asyncio.get_running_loop().create_future()
        cmd = {"id": uuid.uuid4().hex, "slot": slot, "uid": uid, "rev": item["rev"], "expires": now_ms() + COMMAND_MS}
        if operation in ("complete_repeat", "route_repeat"):
            cmd["next_ms"] = next_occurrence_ms(item)
            if operation == "route_repeat":
                cmd.update(destination=destination, new_title=new_title, alarm_ms=item["alarm"])
                if delete_completed:
                    cmd["delete_completed"] = True
        elif operation == "edit":
            cmd["changes"] = changes
        elif operation == "move":
            cmd["destination"] = destination
            if new_title is not None:
                cmd["new_title"] = new_title
        elif operation == "reopen":
            cmd["completed_ms"] = item["completed_ms"]
        pending = self.pending = {"command": cmd, "operation": operation, "future": future, "sent": False,
                                  "settled": asyncio.Event(), "confirmed": False,
                                  "sid": self.sid, "policy": self.policy, "before": item, "from_native": from_native}
        try:
            if not await asyncio.wait_for(future, timeout=COMMAND_MS / 1_000 + 3):
                if operation == "route_repeat":
                    raise HomeAssistantError("Repeat not confirmed. Check both lists and the next occurrence; do not retry automatically.")
                raise HomeAssistantError(f"Mac did not confirm the {operation} (item changed, unsupported alarm, or save failed). Check Apple Reminders before retrying.")
            pending["confirmed"] = True
            if delete_completed and not pending.get("deleted"):
                # The route is final. Do not replay it, even if deletion or its readback failed.
                raise HomeAssistantError("REPEAT_ROUTED_CLEANUP_UNCONFIRMED: Route confirmed; deletion not confirmed. Check Apple Reminders. Do not retry.")
        except TimeoutError as err:
            raise HomeAssistantError("Mac did not confirm in time. Check Apple Reminders before retrying.") from err
        finally:
            if self.pending is pending:
                self.pending = None
            pending["settled"].set()

    def _pair(self, box, now):
        if self.pairing is None or not self.pair_valid(self.pairing[0]):
            return response(b"", 403)
        token = bytes.fromhex(self.pairing[0])
        payload = unseal(token, PAIR, box)
        validate_header(payload, now)
        client = payload.get("client")
        if not isinstance(client, str) or not REQ_ID.fullmatch(client):
            raise ValueError("invalid client")
        key = derive_key(token, client)
        self.hass.config_entries.async_update_entry(self.entry, data={**self.entry.data, "key": key.hex()})
        self.key, self.pairing = key, None
        return response(seal(key, RESPONSE, {"rid": payload["rid"], "paired": True}))

    def _stage_active(self, data, catalog, items):
        scan, offset, last = validate_active_page(data["active_page"], items)
        if "ack" in data and data["ack"] is not None and not last:
            raise ValueError("ack before final active page")
        clock = time.monotonic()
        scope = (data["sid"], self.policy, catalog, data.get("edit_v1"), data.get("move_v1"),
                 data.get("move_rename_v1"), data.get("route_repeat_v1"), data.get("route_cleanup_v1"))
        stage = self.active_scan
        if not offset:
            if stage and data["ts"] <= stage["ts"]:
                raise ValueError("stale active scan")
            if stage and stage["scope"] == scope and stage["scan"] == scan:
                raise ValueError("duplicate active scan")
            stage = {"scope": scope, "scan": scan, "offset": 0,
                     "rows": {slot: {} for slot in items}}
        elif (not stage or stage["scope"] != scope or stage["scan"] != scan or stage["offset"] != offset
              or clock - stage["received"] > ACTIVE_PAGE_TTL or stage["ts"] >= data["ts"]):
            raise ValueError("unexpected active page")
        if any(row["uid"] in stage["rows"][slot] for slot, rows in items.items() for row in rows):
            raise ValueError("duplicate across active pages")
        for slot, rows in items.items():
            stage["rows"][slot].update((row["uid"], row) for row in rows)
        stage.update(offset=offset + sum(map(len, items.values())), received=clock, ts=data["ts"])
        self.active_scan = None if last else stage
        return {slot: list(rows.values()) for slot, rows in stage["rows"].items()} if last else None

    async def handle(self, hass, _webhook_id, request):
        try:
            box = bytearray()
            async with asyncio.timeout(3):
                async for chunk in request.content.iter_chunked(16_384):
                    box.extend(chunk)
                    if len(box) > MAX_BOX:
                        return response(b"", 413)
            now = now_ms()
            if self.key is None:
                return self._pair(box, now)
            data = unseal(self.key, REQUEST, box)
            validate_header(data, now)
            paged = "active_page" in data or "active_lists" in data
            if "history" in data:
                if paged:
                    raise ValueError("mixed history and active pages")
                return self._receive_history(data)
            catalog = validate_catalog(data.get("catalog"))
            if "history_v1" in data and type(data["history_v1"]) is not bool:
                raise ValueError("history mode")
            if "move_rename_v1" in data and type(data["move_rename_v1"]) is not bool:
                raise ValueError("move and rename capability")
            if "route_repeat_v1" in data and type(data["route_repeat_v1"]) is not bool:
                raise ValueError("repeat routing capability")
            if "route_cleanup_v1" in data and type(data["route_cleanup_v1"]) is not bool:
                raise ValueError("repeat cleanup capability")
            if data.get("ack") is not None and not valid_ack(data["ack"]):
                raise ValueError("ack")
            selected = {k: name for k, name in self.selection.items() if k in catalog}
            policy_matches = data.get("policy") == self.policy
            if paged and (not policy_matches or "active_page" not in data or data.get("active_lists") is None
                          or "lists" in data or data.get("history_v1") is not True
                          or data.get("active_paging_v1") is not True):
                raise ValueError("active page negotiation")
            # A legacy HA ignores active_lists, so it never sees a page as a complete snapshot.
            items = data.get("active_lists" if paged else "lists") if policy_matches else None
            if items is not None:
                items = validate_lists(items, selected, limit=ACTIVE_PAGE_SIZE if paged else MAX_ITEMS)
                if items.keys() != selected.keys():
                    raise ValueError("partial scan")
                if data.get("history_v1") is True and any(r["done"] for rows in items.values() for r in rows):
                    raise ValueError("completed item in active snapshot")
            ts = data["ts"]
            if self.last is not None and ts <= self.last:
                return response(b"", 409)
            if paged:
                items = self._stage_active(data, catalog, items)
                if items is None:
                    return response(seal(self.key, RESPONSE, {"rid": data["rid"], "paired": True,
                        "active_paging_v1": True, "active_page_accepted": True}))
            else:
                if self.active_scan and ts <= self.active_scan["ts"]:
                    return response(b"", 409)
                self.active_scan = None
        except TimeoutError:
            return response(b"", 408)
        except (InvalidTag, ValueError, TypeError, OverflowError, RecursionError):
            return response(b"", 400)
        had_cleanup = self.route_cleanup_v1
        had_route = self.route_repeat_v1
        self.route_repeat_v1 = (items is not None and data.get("route_repeat_v1") is True
                                and data.get("history_v1") is True and data.get("active_paging_v1") is True)
        self.route_cleanup_v1 = self.route_repeat_v1 and data.get("route_cleanup_v1") is True
        had_edit, had_move, had_move_rename = self.edit_v1, self.move_v1, self.move_rename_v1
        if (data.get("move_rename_v1") is not True or data.get("move_v1") is not True
            or data.get("edit_v1") is not True or self.sid != data["sid"]):
            self.move_rename_v1 = False
        if data.get("edit_v1") is not True or self.sid != data["sid"]:
            self.edit_v1 = False
        if data.get("move_v1") is not True or self.sid != data["sid"]:
            self.move_v1 = False
        if self.sid != data["sid"] or data.get("active_paging_v1") is not True:
            self.active_paging_v1 = False
        if items is not None:
            self.edit_v1 = data.get("edit_v1") is True
            self.move_v1 = data.get("move_v1") is True
            self.move_rename_v1 = self.edit_v1 and self.move_v1 and data.get("move_rename_v1") is True
            self.active_paging_v1 = data.get("active_paging_v1") is True and data.get("history_v1") is True
        old_scope = self.history_scope
        scope = (data["sid"], self.policy)
        if policy_matches and data.get("history_v1") is True:
            self.history_scope = scope
        else:
            self.history_scope = None
        history_changed = old_scope != self.history_scope
        if history_changed:
            self.history.clear()
            self.history_pages.clear()
            self.history_last.clear()
        for slot in (self.history.keys() | self.history_pages.keys() | self.history_last.keys()) - selected.keys():
            self.history.pop(slot, None)
            self.history_pages.pop(slot, None)
            self.history_last.pop(slot, None)
            history_changed = True
        catalog_changed = self.catalog != catalog
        self.last, self.sid, self.catalog = ts, data["sid"], catalog
        self.received = time.monotonic() - max(0, now - ts) / 1000
        self.online = True
        route_repeat_command = None
        command = edit_command = move_command = move_rename_command = reopen_command = repeat_command = None
        changed = False
        if items is not None:
            # Split metadata only after the final page. It must never affect write preconditions.
            diagnostics = {}
            exposed = self.attribute_lists if self.route_repeat_v1 else frozenset()
            for slot, rows in items.items():
                for row in rows:
                    raw = row.pop("repeat_diagnostics", None)
                    if slot in exposed and (fields := repeat_diagnostics(row, raw)):
                        diagnostics[slot, row["uid"]] = fields
            latest = {slot: {row["uid"]: row for row in rows} for slot, rows in items.items()}
            changed = self.items_at is None or latest != self.lists or diagnostics != self.repeat_diagnostics
            self.repeat_diagnostics = diagnostics
            self.items_at, self.lists = self.received, latest
            if self.history:
                active = {uid for rows in latest.values() for uid in rows}
                for slot, (rows, more, received) in self.history.items():
                    kept = [r for r in rows if r["uid"] not in active]
                    if len(kept) != len(rows):
                        self.history[slot] = (kept, more, received)
                        history_changed = True
            # Swift omits optional nil fields. An undated or alarm-free reminder still belongs in the snapshot.
            alarms = [{"key": f"{slot}:{item['uid']}", "when_ms": alarm}
                      for slot, rows in self.lists.items() for item in rows.values()
                      if not item["done"] and (alarm := item.get("alarm")) is not None and ts - 15000 <= alarm <= ts + 604800000]
            # Node-RED must not schedule against an incomplete or oversized scan.
            if len(alarms) <= MAX_ALARMS and (self.last_alarm_event is None or ts > self.last_alarm_event):
                self.last_alarm_event = ts
                hass.bus.async_fire(EVENT, {"type": "recovery_snapshot", "source": "mac-reminders-bridge",
                    "snapshot_json": "v1:" + json.dumps({"generated_ms": ts, "alarms": alarms}, separators=(",", ":"))})
        if history_changed:
            self.history_revision += 1
        if (changed or history_changed or had_cleanup != self.route_cleanup_v1 or (catalog_changed and self.route_cleanup_v1)
            or had_edit != self.edit_v1 or had_move != self.move_v1
            or had_move_rename != self.move_rename_v1 or had_route != self.route_repeat_v1):
            async_dispatcher_send(hass, SIGNAL)
        if pending := self.pending:
            cmd, future = pending["command"], pending["future"]
            slot, ack = cmd["slot"], data.get("ack")
            current = self.lists.get(slot, {}).get(cmd["uid"])
            operation = pending["operation"]
            destination = cmd.get("destination")
            allowed = self._write_allowed(operation, slot, destination, from_native=pending["from_native"])
            cleanup = cmd.get("delete_completed") is True
            if cleanup:
                allowed = allowed and operation == "route_repeat" and self.cleanup_supported(slot)
            rename = operation == "move" and "new_title" in cmd
            if rename:
                allowed = allowed and self._move_rename_allowed(slot)
            if not future.done():
                if (pending["sid"] != self.sid or pending["policy"] != self.policy or not allowed
                    or (pending["sent"] and pending["history_scope"] != self.history_scope)):
                    future.set_result(False)
                elif items is not None and pending["sent"] and ack and ack["id"] == cmd["id"]:
                    if operation == "route_repeat":
                        copied, proof = ack.get("copied_uid"), ack.get("completed_uid")
                        target = self.lists[destination].get(copied)
                        due_ms = int(parse_due(pending["before"]["due"]).timestamp()) * 1000
                        expected_alarm = cmd["next_ms"] + (cmd["alarm_ms"] - due_ms)
                        confirmed = (now < cmd["expires"] + 3_000 and valid_id(copied)
                                     and copied != cmd["uid"] and copied not in pending["target_uids"]
                                     and proof not in self.lists[slot]
                                     and edit_matches(target, {"title": cmd["new_title"]}, pending["before"])
                                     and repeat_completion_matches(current, pending["before"], proof)
                                     and current.get("alarm") == expected_alarm)
                        if cleanup:
                            confirmed = (confirmed and proof not in pending["prior_uids"] and copied not in pending["prior_uids"]
                                         and proof not in self.lists[destination]
                                         and sum(edit_matches(row, {"title": cmd["new_title"]}, pending["before"])
                                                 for row in self.lists[destination].values()) == 1)
                            pending["deleted"] = confirmed and ack.get("deleted_uid") == proof
                    elif operation == "move":
                        moved_uid = ack.get("moved_uid")
                        target_item = self.lists[destination].get(moved_uid)
                        changes = {"title": cmd["new_title"]} if rename else {}
                        confirmed = (current is None and moved_uid not in pending["target_uids"]
                                     and edit_matches(target_item, changes, pending["before"]))
                    elif operation == "edit":
                        confirmed = edit_matches(current, cmd["changes"], pending["before"])
                    elif operation == "reopen":
                        confirmed = current and not current["done"] and not current["recurring"]
                    elif operation == "complete_repeat":
                        proof = ack.get("completed_uid")
                        confirmed = (now < cmd["expires"] + 3_000 and proof not in self.lists[slot]
                                     and repeat_completion_matches(current, pending["before"], proof))
                    elif self.history_scope is not None:
                        confirmed = current is None and ack.get("completed_uid") == cmd["uid"]
                    else:
                        confirmed = current and current["done"]
                    accepted = bool(ack["saved"] and confirmed and (cleanup or "deleted_uid" not in ack))
                    future.set_result(accepted)
                    if accepted and operation == "route_repeat" and (not cleanup or pending.get("deleted")):
                        # Capture the exact ACK rows before the next snapshot can replace them.
                        self.route_checks.schedule(cmd, pending["before"], current, target, ts)
                elif (items is not None and not pending["sent"]
                      and (data.get("history_capable_v1") is not True or self.history_scope is not None)):
                    candidate = self._reopen_candidate(slot, cmd["uid"]) if operation == "reopen" else current
                    is_repeat = operation in ("complete_repeat", "route_repeat")
                    repeat_changed = is_repeat and (not candidate or next_occurrence_ms(candidate) != cmd["next_ms"])
                    if operation == "route_repeat" and (candidate != pending["before"] or not route_window(cmd["alarm_ms"], now)):
                        repeat_changed = True
                    if (now >= cmd["expires"] or not candidate or repeat_changed
                        or (not is_repeat and candidate["recurring"])
                        or candidate["rev"] != cmd["rev"]
                        or (operation in ("move", "edit") and candidate["done"])
                        or (operation == "move" and self._at_legacy_capacity(destination))):
                        future.set_result(False)
                    else:
                        pending["sent"] = True
                        pending["history_scope"] = self.history_scope
                        if operation in ("move", "route_repeat"):
                            pending["target_uids"] = set(self.lists[destination])
                            if operation == "route_repeat":
                                if cleanup:
                                    pending["prior_uids"] = set(self.lists[slot]) | pending["target_uids"]
                                route_repeat_command = cmd
                            elif rename:
                                # A legacy Mac ignores this key; it can never perform a move-only fallback.
                                move_rename_command = cmd
                            else:
                                move_command = cmd
                        elif operation == "edit":
                            # Old decoders ignore the new fields; never send them as completions.
                            edit_command = cmd
                        elif operation == "reopen":
                            reopen_command = cmd
                        elif operation == "complete_repeat":
                            repeat_command = cmd
                        else:
                            command = cmd
        reply = {"rid": data["rid"], "paired": True, "selection": sorted(selected), "policy": self.policy,
                 "history_v1": True, "active_paging_v1": True, "command": command, "edit_command": edit_command,
                 "move_command": move_command, "move_rename_command": move_rename_command,
                 "reopen_command": reopen_command, "repeat_command": repeat_command}
        # Use positions in this same reply, not another ten hashes (Mac reply limit: 4096 bytes).
        if diagnostic_lists := self.attribute_lists.intersection(selected):
            reply["diagnostic_indices_v1"] = [i for i, slot in enumerate(reply["selection"]) if slot in diagnostic_lists]
        if route_repeat_command is not None:
            # Older decoders ignore the entire cleanup command, not just its flag.
            key = "route_repeat_cleanup_command" if route_repeat_command.get("delete_completed") else "route_repeat_command"
            reply[key] = route_repeat_command
        if paged:
            reply["active_page_accepted"] = True
        return response(seal(self.key, RESPONSE, reply))


def _editor_list(hass, entity_id):
    entity = er.async_get(hass).async_get(entity_id)
    if (entity and entity.platform == DOMAIN and entity.domain == "todo"
        and not entity.disabled_by and entity.config_entry_id):
        entry = hass.config_entries.async_get_entry(entity.config_entry_id)
        bridge = getattr(entry, "runtime_data", None)
        if (entry is not None and entry.state is ConfigEntryState.LOADED and isinstance(bridge, Bridge)
            and entry.options.get(OPT_SHOW_EDITOR) is True and entity.unique_id in bridge.selection):
            return bridge, entity.unique_id
    return None


@websocket_api.websocket_command({"type": f"{DOMAIN}/history", probatio.Required("entity_id"): cv.strict_entity_id})
@websocket_api.require_admin
@callback
def _ws_history(hass, connection, msg):
    if target := _editor_list(hass, msg["entity_id"]):
        bridge, slot = target
        connection.send_result(msg["id"], bridge.history_view(slot))
    else:
        connection.send_error(msg["id"], "not_found", "No enabled history for this iCloud Reminders list.")


@websocket_api.websocket_command({"type": f"{DOMAIN}/reopen", probatio.Required("entity_id"): cv.strict_entity_id,
                                 probatio.Required("uid"): str, probatio.Required("rev"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def _ws_reopen(hass, connection, msg):
    if not valid_id(msg["uid"]) or not valid_id(msg["rev"]):
        raise ServiceValidationError("Invalid reminder identifier or revision.")
    if not (target := _editor_list(hass, msg["entity_id"])):
        raise ServiceValidationError("No enabled history for this iCloud Reminders list.")
    bridge, slot = target
    await bridge.reopen(slot, msg["uid"], msg["rev"])
    connection.send_result(msg["id"])


async def async_setup(hass, _config):
    """Register the editor module and list actions, but do not show a panel yet."""
    websocket_api.async_register_command(hass, _ws_history)
    websocket_api.async_register_command(hass, _ws_reopen)
    # Serve only the editor module, never the integration directory or user data.
    await hass.http.async_register_static_paths([
        StaticPathConfig(EDITOR_URL, str(Path(__file__).with_name("editor.js")), cache_headers=False),
    ])

    def resolve_lists(call):
        registry = er.async_get(hass)
        source = registry.async_get(call.data["source"])
        target = registry.async_get(call.data["destination"])
        if (not source or not target or source.platform != DOMAIN or target.platform != DOMAIN
            or source.domain != "todo" or target.domain != "todo"
            or source.disabled_by or target.disabled_by or not source.config_entry_id
            or source.config_entry_id != target.config_entry_id):
            raise ServiceValidationError("Select two enabled To-do lists from the same Mac Reminders Bridge.")
        entry = hass.config_entries.async_get_entry(source.config_entry_id)
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            raise ServiceValidationError("Mac Reminders Bridge is not loaded.")
        bridge = getattr(entry, "runtime_data", None)
        if not isinstance(bridge, Bridge):
            raise ServiceValidationError("Mac Reminders Bridge is not loaded.")
        return bridge, source.unique_id, target.unique_id

    async def route_repeat(call):
        bridge, source, target = resolve_lists(call)
        options = {"delete_completed": call.data["delete_completed"]} if "delete_completed" in call.data else {}
        await bridge.route_repeat(source, target, call.data["item"], call.data["repeat_route_token"], call.data["new_title"], **options)

    async def move_reminder(call):
        bridge, source, target = resolve_lists(call)
        rename = {"new_title": call.data["new_title"]} if "new_title" in call.data else {}
        await bridge.move(source, target, call.data["item"], **rename)

    async_register_admin_service(hass, DOMAIN, ROUTE_SERVICE, route_repeat, probatio.Schema({
        probatio.Required("source"): cv.strict_entity_id,
        probatio.Required("destination"): cv.strict_entity_id,
        probatio.Required("item"): probatio.All(str, probatio.Length(min=64, max=64)),
        probatio.Required("repeat_route_token"): probatio.All(str, probatio.Length(min=64, max=64)),
        probatio.Required("new_title"): probatio.All(str, probatio.Length(min=1, max=180)),
        probatio.Optional("delete_completed"): bool,
    }))
    async_register_admin_service(hass, DOMAIN, MOVE_SERVICE, move_reminder, probatio.Schema({
        probatio.Required("source"): cv.strict_entity_id,
        probatio.Required("destination"): cv.strict_entity_id,
        probatio.Required("item"): probatio.All(str, probatio.Length(min=1, max=180)),
        probatio.Optional("new_title"): probatio.All(str, probatio.Length(min=1, max=180)),
    }))
    return True


async def _async_setup_editor_options(hass, entry):
    """Apply UI visibility live; changes to list policy still reload the entry."""
    loaded_policy = entry.options.get("policy")

    def todo_settings(options):
        return (options.get(OPT_SHOW_NATIVE_HISTORY) is True, _attribute_lists(options))

    loaded_todo_settings = todo_settings(entry.options)
    registered = False
    unloaded = False
    reload_requested = False

    @callback
    def remove_panel():
        nonlocal registered
        if registered:
            frontend.async_remove_panel(hass, EDITOR_PANEL)
            registered = False

    async def apply_visibility():
        nonlocal registered
        if entry.options.get(OPT_SHOW_EDITOR) is True:
            if not registered:
                await panel_custom.async_register_panel(
                    hass, EDITOR_PANEL, "mac-reminders-editor", sidebar_title="iCloud Reminders",
                    sidebar_icon="mdi:clipboard-edit-outline", module_url=f"{EDITOR_URL}?v=3", require_admin=True,
                )
                registered = True
        else:
            remove_panel()

    async def options_updated(hass, updated_entry):
        nonlocal reload_requested, loaded_todo_settings
        if unloaded or reload_requested:
            return
        if updated_entry.options.get("policy") != loaded_policy:
            reload_requested = True
            hass.config_entries.async_schedule_reload(updated_entry.entry_id)
        else:
            current = todo_settings(updated_entry.options)
            if current != loaded_todo_settings:
                loaded_todo_settings = current
                async_dispatcher_send(hass, SIGNAL)
            await apply_visibility()

    @callback
    def stop():
        nonlocal unloaded
        unloaded = True
        remove_panel()

    entry.async_on_unload(stop)
    entry.async_on_unload(entry.add_update_listener(options_updated))
    await apply_visibility()


async def async_setup_entry(hass, entry):
    bridge = Bridge(hass, entry)
    entry.async_on_unload(bridge.route_checks.stop)
    wh_id = entry.data["webhook_id"]
    entry.runtime_data = bridge
    webhook.async_register(hass, DOMAIN, "Mac reminders local bridge", wh_id, bridge.handle,
                           local_only=True, allowed_methods=("POST",))
    entry.async_on_unload(lambda: webhook.async_unregister(hass, wh_id))
    entry.async_on_unload(async_track_time_interval(hass, bridge.refresh_availability, timedelta(seconds=3)))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.platform == DOMAIN and entity.domain == "todo" and entity.unique_id not in bridge.selection:
            registry.async_remove(entity.entity_id)
    await _async_setup_editor_options(hass, entry)
    return True


async def async_unload_entry(hass, entry):
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    if (pending := entry.runtime_data.pending) and not pending["future"].done():
        pending["future"].set_result(False)
    return True
