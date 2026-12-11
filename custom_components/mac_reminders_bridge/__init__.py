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

from homeassistant.components import frontend, panel_custom, webhook
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval

from .protocol import (COMMAND_MS, FRESH_MS, MAX_BOX, MAX_ITEMS, PAIR, REQUEST, RESPONSE, REQ_ID,
                       derive_key, edit_matches, seal, unseal, valid_ack, validate_catalog, validate_header, validate_lists)

DOMAIN = "mac_reminders_bridge"
SIGNAL = f"{DOMAIN}_snapshot"
EVENT = "mac_reminders_bridge_test"
PLATFORMS = [Platform.TODO]
MAX_ALARMS = 250
MOVE_SERVICE = "move_reminder"
EDITOR_PANEL = "icloud-reminders"
OPT_SHOW_EDITOR = "show_editor"
EDITOR_URL = f"/api/{DOMAIN}/editor.js"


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
        self.catalog = {}
        self.lists = {}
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

    @callback
    def refresh_availability(self, _=None):
        clock = time.monotonic()
        old = (self.online, self.items_at)
        if self.received is not None and clock - self.received > FRESH_MS / 1000:
            self.online = False
        if self.items_at is not None and clock - self.items_at > FRESH_MS / 1000:
            self.items_at = None
        if old != (self.online, self.items_at):
            async_dispatcher_send(self.hass, SIGNAL)

    async def complete(self, slot, uid):
        await self._write(slot, uid)

    async def edit(self, slot, uid, changes):
        await self._write(slot, uid, changes)

    async def move(self, source, destination, identifier):
        if source == destination:
            raise ServiceValidationError("Choose two different reminder lists.")
        if not self.move_v1:
            raise ServiceValidationError("Move requires the updated Mac bridge and a fresh full sync.")
        if not self._write_allowed("move", source, destination):
            raise ServiceValidationError("Enable move permission for both synced lists in the integration settings.")
        matches = [row["uid"] for row in self.lists.get(source, {}).values()
                   if identifier in (row["uid"], row["title"])]
        if len(matches) != 1:
            raise ServiceValidationError("No unique reminder matches. Use the exact title or the UID from todo.get_items.")
        if len(self.lists.get(destination, {})) >= MAX_ITEMS:
            raise ServiceValidationError("The destination list is already at the bridge's 100-item limit.")
        await self._write(source, matches[0], destination=destination)

    def _write_allowed(self, operation, slot, destination):
        if operation == "move":
            return (self.move_v1 and slot != destination and slot in self.movable and destination in self.movable
                    and slot in self.selection and destination in self.selection
                    and slot in self.lists and destination in self.lists)
        if operation == "edit":
            return slot in self.editable and self.edit_v1
        return slot in self.writable

    async def _write(self, slot, uid, changes=None, *, destination=None):
        operation = "move" if destination is not None else "edit" if changes is not None else "complete"
        allowed = self._write_allowed(operation, slot, destination)
        self.refresh_availability()
        if (not self.online or self.items_at is None or time.monotonic() - self.items_at > 6
            or not allowed):
            raise HomeAssistantError(f"Mac or list is not ready to {operation} this reminder. Nothing queued.")
        item = self.lists.get(slot, {}).get(uid)
        if item is None or item["recurring"] or (operation != "complete" and item["done"]):
            raise HomeAssistantError(f"Cannot {operation} this reminder from HA. Use Apple Reminders.")
        if item["done"]:
            return
        if self.pending is not None:
            raise HomeAssistantError("Another reminder change is in progress. Please wait.")
        future = asyncio.get_running_loop().create_future()
        cmd = {"id": uuid.uuid4().hex, "slot": slot, "uid": uid, "rev": item["rev"], "expires": now_ms() + COMMAND_MS}
        if operation == "edit":
            cmd["changes"] = changes
        elif operation == "move":
            cmd["destination"] = destination
        pending = self.pending = {"command": cmd, "operation": operation, "future": future, "sent": False,
                                  "sid": self.sid, "policy": self.policy, "before": item}
        try:
            if not await asyncio.wait_for(future, timeout=COMMAND_MS / 1_000 + 3):
                raise HomeAssistantError(f"Mac did not confirm the {operation} (item changed, unsupported alarm, or save failed). Check Apple Reminders before retrying.")
        except TimeoutError as err:
            raise HomeAssistantError("Mac did not confirm in time. Check Apple Reminders before retrying.") from err
        finally:
            if self.pending is pending:
                self.pending = None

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
            catalog = validate_catalog(data.get("catalog"))
            if data.get("ack") is not None and not valid_ack(data["ack"]):
                raise ValueError("ack")
            selected = {k: name for k, name in self.selection.items() if k in catalog}
            policy_matches = data.get("policy") == self.policy
            items = data.get("lists") if policy_matches else None
            if items is not None:
                items = validate_lists(items, selected)
                if items.keys() != selected.keys():
                    raise ValueError("partial scan")
            ts = data["ts"]
            if self.last is not None and ts <= self.last:
                return response(b"", 409)
        except TimeoutError:
            return response(b"", 408)
        except (InvalidTag, ValueError, TypeError, OverflowError, RecursionError):
            return response(b"", 400)
        had_edit, had_move = self.edit_v1, self.move_v1
        if data.get("edit_v1") is not True or self.sid != data["sid"]:
            self.edit_v1 = False
        if data.get("move_v1") is not True or self.sid != data["sid"]:
            self.move_v1 = False
        if items is not None:
            self.edit_v1 = data.get("edit_v1") is True
            self.move_v1 = data.get("move_v1") is True
        self.last, self.sid, self.catalog = ts, data["sid"], catalog
        self.received = time.monotonic() - max(0, now - ts) / 1000
        self.online = True
        command = edit_command = move_command = None
        changed = False
        if items is not None:
            latest = {slot: {row["uid"]: row for row in rows} for slot, rows in items.items()}
            changed = self.items_at is None or latest != self.lists
            self.items_at, self.lists = self.received, latest
            alarms = [{"key": f"{slot}:{item['uid']}", "when_ms": item["alarm"]}
                      for slot, rows in self.lists.items() for item in rows.values()
                      if not item["done"] and item["alarm"] is not None and ts - 15000 <= item["alarm"] <= ts + 604800000]
            # Node-RED must not schedule against an incomplete or oversized scan.
            if len(alarms) <= MAX_ALARMS and (self.last_alarm_event is None or ts > self.last_alarm_event):
                self.last_alarm_event = ts
                hass.bus.async_fire(EVENT, {"type": "recovery_snapshot", "source": "mac-reminders-bridge",
                    "snapshot_json": "v1:" + json.dumps({"generated_ms": ts, "alarms": alarms}, separators=(",", ":"))})
        if changed or had_edit != self.edit_v1 or had_move != self.move_v1:
            async_dispatcher_send(hass, SIGNAL)
        if pending := self.pending:
            cmd, future = pending["command"], pending["future"]
            slot, ack = cmd["slot"], data.get("ack")
            current = self.lists.get(slot, {}).get(cmd["uid"])
            operation = pending["operation"]
            destination = cmd.get("destination")
            allowed = self._write_allowed(operation, slot, destination)
            if not future.done():
                if pending["sid"] != self.sid or pending["policy"] != self.policy or not allowed:
                    future.set_result(False)
                elif items is not None and pending["sent"] and ack and ack["id"] == cmd["id"]:
                    if operation == "move":
                        moved_uid = ack.get("moved_uid")
                        target_item = self.lists[destination].get(moved_uid)
                        confirmed = (current is None and moved_uid not in pending["target_uids"]
                                     and edit_matches(target_item, {}, pending["before"]))
                    elif operation == "edit":
                        confirmed = edit_matches(current, cmd["changes"], pending["before"])
                    else:
                        confirmed = current and current["done"]
                    future.set_result(bool(ack["saved"] and confirmed))
                elif items is not None and not pending["sent"]:
                    if (now >= cmd["expires"] or not current or current["recurring"]
                        or current["rev"] != cmd["rev"] or (operation != "complete" and current["done"])
                        or (operation == "move" and len(self.lists[destination]) >= MAX_ITEMS)):
                        future.set_result(False)
                    else:
                        pending["sent"] = True
                        if operation == "move":
                            pending["target_uids"] = set(self.lists[destination])
                            move_command = cmd
                        elif operation == "edit":
                            # Old decoders ignore the new fields; never send them as completions.
                            edit_command = cmd
                        else:
                            command = cmd
        return response(seal(self.key, RESPONSE, {"rid": data["rid"], "paired": True,
            "selection": sorted(selected), "policy": self.policy, "command": command,
            "edit_command": edit_command, "move_command": move_command}))


async def async_setup(hass, _config):
    """Register the editor module and move action, but do not show a panel yet."""
    # Serve only the editor module, never the integration directory or user data.
    await hass.http.async_register_static_paths([
        StaticPathConfig(EDITOR_URL, str(Path(__file__).with_name("editor.js")), cache_headers=False),
    ])
    async def move_reminder(call):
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
        await bridge.move(source.unique_id, target.unique_id, call.data["item"])

    async_register_admin_service(hass, DOMAIN, MOVE_SERVICE, move_reminder, probatio.Schema({
        probatio.Required("source"): cv.strict_entity_id,
        probatio.Required("destination"): cv.strict_entity_id,
        probatio.Required("item"): probatio.All(str, probatio.Length(min=1, max=180)),
    }))
    return True


async def _async_setup_editor_options(hass, entry):
    """Apply UI visibility live; changes to list policy still reload the entry."""
    loaded_policy = entry.options.get("policy")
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
                    sidebar_icon="mdi:clipboard-edit-outline", module_url=f"{EDITOR_URL}?v=2", require_admin=True,
                )
                registered = True
        else:
            remove_panel()

    async def options_updated(hass, updated_entry):
        nonlocal reload_requested
        if unloaded or reload_requested:
            return
        if updated_entry.options.get("policy") != loaded_policy:
            reload_requested = True
            hass.config_entries.async_schedule_reload(updated_entry.entry_id)
        else:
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
