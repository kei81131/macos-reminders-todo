"""Offline bridge tests using stub Home Assistant/aiohttp; real AES-GCM, no network."""
import asyncio
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
import json
from enum import IntFlag, StrEnum
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


def module(name, **attrs):
    mod = sys.modules[name] = ModuleType(name)
    vars(mod).update(attrs)
    return mod


class HAError(Exception):
    pass


class Status(StrEnum):
    COMPLETED = "completed"
    NEEDS_ACTION = "needs_action"


class Feature(IntFlag):
    DELETE_TODO_ITEM = 2
    UPDATE_TODO_ITEM = 4
    SET_DUE_DATE_ON_ITEM = 16
    SET_DUE_DATETIME_ON_ITEM = 32


@dataclass
class Item:
    uid: str = None
    summary: str = None
    due: object = None
    status: object = None
    description: str = None
    completed: object = None


class Response:
    def __init__(self, status=200, body=b"", **_):
        self.status, self.body = status, body


class Content:
    def __init__(self, body):
        self.body = body

    async def iter_chunked(self, size):
        for i in range(0, len(self.body), size):
            yield self.body[i:i + size]


class StubConfigFlow:
    def __init_subclass__(cls, domain=None, **kwargs):
        super().__init_subclass__(**kwargs)


module("voluptuous", Schema=lambda s: s, Required=lambda key, default=None: (key, repr(default)),
       Optional=lambda key, description: (key, repr(description["suggested_value"])))
module("probatio", Schema=lambda s: s, Required=lambda s: s, Optional=lambda s: s, All=lambda *a: a, Length=lambda **a: a)
module("aiohttp", web=SimpleNamespace(Response=Response))
module("homeassistant", config_entries=SimpleNamespace(ConfigFlow=StubConfigFlow, OptionsFlow=object))
def require_admin(fn):
    def checked(hass, connection, msg):
        if not getattr(connection.user, "is_admin", False):
            raise HAError("admin required")
        fn(hass, connection, msg)
    return checked


def schedule_response(fn):
    def schedule(hass, connection, msg):
        connection.response_task = asyncio.create_task(fn(hass, connection, msg))
    return schedule


websocket = SimpleNamespace(websocket_command=lambda _: lambda fn: fn, async_response=schedule_response,
                            require_admin=require_admin, async_register_command=Mock())
module("homeassistant.components", webhook=object(), websocket_api=websocket, frontend=SimpleNamespace(async_remove_panel=Mock()), panel_custom=SimpleNamespace(async_register_panel=AsyncMock()))
module("homeassistant.components.http", StaticPathConfig=lambda url, path, **kwargs: (url, path, kwargs))
module("homeassistant.components.todo", TodoItem=Item, TodoItemStatus=Status, TodoListEntity=object, TodoListEntityFeature=Feature)
module("homeassistant.config_entries", ConfigEntryState=SimpleNamespace(LOADED=object()))
module("homeassistant.const", Platform=SimpleNamespace(TODO="todo"))
module("homeassistant.core", callback=lambda f: f)
module("homeassistant.exceptions", HomeAssistantError=HAError, ServiceValidationError=HAError)
module("homeassistant.helpers", entity_registry=SimpleNamespace(),
       config_validation=SimpleNamespace(strict_entity_id=str),
       selector=SimpleNamespace(BooleanSelector=lambda: bool, SelectSelector=lambda config: config,
                                SelectSelectorConfig=lambda **kwargs: kwargs, SelectSelectorMode=SimpleNamespace(DROPDOWN="dropdown", LIST="list")))
module("homeassistant.helpers.network", NoURLAvailableError=HAError, get_url=lambda *_a, **_kw: "")
module("homeassistant.helpers.service", async_register_admin_service=lambda *a: None)
module("homeassistant.helpers.dispatcher", async_dispatcher_send=lambda *a: None, async_dispatcher_connect=lambda *a: None)
module("homeassistant.util", dt=module("homeassistant.util.dt", now=lambda: datetime.now(timezone.utc)))
module("homeassistant.helpers.event", async_track_time_change=lambda *a, **kw: None, async_track_time_interval=lambda *a: None)

from custom_components import mac_reminders_bridge as app
from custom_components.mac_reminders_bridge.protocol import derive_key, seal, unseal, parse_due, editable_due, same_due
from custom_components.mac_reminders_bridge.todo import PilotTodo
from custom_components.mac_reminders_bridge.config_flow import BridgeOptions

TOKEN = "7" * 64
CLIENT = "a" * 32
SID = "b" * 32
FIRST, SECOND, THIRD = (v * 64 for v in "abc")
UID = "d" * 64
KEY = derive_key(bytes.fromhex(TOKEN), CLIENT)


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = []
        self.entry = SimpleNamespace(data={}, options={})
        self.hass = SimpleNamespace(http=SimpleNamespace(async_register_static_paths=AsyncMock()), bus=SimpleNamespace(async_fire=lambda *a: self.events.append(a)),
            config_entries=SimpleNamespace(async_update_entry=lambda ent, *, data: setattr(ent,"data",data)))
        self.bridge = app.Bridge(self.hass, self.entry)
        self.counter = app.now_ms() - 100
        self.item = {"uid": UID, "rev": "f" * 64, "title": "買牛奶", "done": False,
                     "recurring": False, "due": None, "alarm": app.now_ms() + 10_000}
        self.catalog = {FIRST: "測試一", SECOND: "測試二", THIRD: "不傳內容"}

    def message(self, **attrs):
        self.counter += 1
        return {"v": 2, "ts": self.counter, "rid": f"{self.counter:032x}", "sid": SID, **attrs}

    async def post(self, values, key=KEY, direction=app.REQUEST, raw=None):
        if raw is None:
            raw = seal(key, direction, values)
        response = await self.bridge.handle(self.hass, "stub", SimpleNamespace(content=Content(raw)))
        return response.status, unseal(KEY, app.RESPONSE, response.body) if response.status == 200 else None

    async def catalog_only(self, **attrs):
        return await self.post(self.message(catalog=self.catalog, **attrs))

    async def sync(self, **attrs):
        data = {"catalog": self.catalog, "policy": "test-policy", "lists": {FIRST: [self.item], SECOND: []}, **attrs}
        return await self.post(self.message(**data))

    def setup_ready(self):
        self.entry.data["key"] = KEY.hex()
        self.entry.options = {"names": {FIRST: "測試一", SECOND: "測試二"}, "write": [FIRST], "policy": "test-policy"}
        self.bridge = app.Bridge(self.hass, self.entry)

    async def wait_request(self):
        self.assertEqual((await self.sync())[0], 200)
        task = asyncio.create_task(self.bridge.complete(FIRST, UID))
        await asyncio.sleep(0)
        return task

    def active_rows(self, size):
        return [dict(self.item, uid=f"{i:064x}", alarm=None) for i in range(size)]

    async def active_page(self, rows, *, offset=0, last=False, scan="a" * 32, slot=FIRST, **attrs):
        payload = {"catalog": self.catalog, "policy": "test-policy", "active_paging_v1": True, "history_v1": True,
                   "active_page": {"scan": scan, "offset": offset, "last": last},
                   "active_lists": {FIRST: [], SECOND: [], slot: rows}, **attrs}
        return await self.post(self.message(**payload))

    async def test_active_pages_publish_only_complete_snapshot_in_native_todo(self):
        await self.start_history()
        self.entry.options[app.OPT_SHOW_NATIVE_HISTORY] = True
        history = self.history_row("8" * 64)
        old_history = self.history_row("9" * 64, completed_ms=self.counter - app.HISTORY_DAYS_MS - 1000)
        # The validator tolerates small clock skew, but the stored/projected history still filters at 30 days.
        self.assertEqual((await self.post_history([history, old_history]))[0], 200)
        rows = self.active_rows(137)
        rows[0]["due"] = "2028-02-29"
        first, second = PilotTodo(self.bridge, FIRST, "First"), PilotTodo(self.bridge, SECOND, "Second")
        old_snapshot = self.bridge.lists
        old_event_count = len(self.events)
        with patch.object(app, "async_dispatcher_send") as dispatch:
            for offset in (0, 50):
                code, reply = await self.active_page(rows[offset:offset + 50], offset=offset)
                self.assertEqual(code, 200)
                self.assertTrue(reply["active_paging_v1"] and reply["active_page_accepted"])
                self.assertNotIn("command", reply)
                self.assertIs(self.bridge.lists, old_snapshot)
                self.assertEqual(len(self.events), old_event_count)
                dispatch.assert_not_called()
                first._refresh()
                self.assertEqual({item.uid for item in first._attr_todo_items}, {UID, history["uid"]})
            code, reply = await self.active_page(rows[100:], offset=100, last=True)
            self.assertEqual(code, 200)
            self.assertTrue(reply["active_page_accepted"])
            dispatch.assert_called_once_with(self.hass, app.SIGNAL)
        first._refresh()
        second._refresh()
        self.assertEqual(len(self.events), old_event_count + 1)
        self.assertEqual(second._attr_todo_items, [])
        active = [item for item in first._attr_todo_items if item.status == Status.NEEDS_ACTION]
        self.assertEqual(len(active), 137)
        self.assertEqual({item.uid for item in active}, {row["uid"] for row in rows})
        self.assertEqual(sum(item.due is None for item in active), 136)
        self.assertEqual([item.uid for item in first._attr_todo_items if item.status == Status.COMPLETED], [history["uid"]])

    async def test_active_page_rejections_preserve_last_complete_snapshot(self):
        await self.start_history()
        rows = self.active_rows(137)
        old_snapshot = self.bridge.lists
        old_event_count = len(self.events)
        self.assertEqual((await self.active_page(rows[:50]))[0], 200)
        for label, rows_for_page, fields in (
            ("missing page", rows[100:], {"offset": 100, "last": True}),
            ("replayed first page", rows[:50], {}),
            ("duplicate UID across pages", rows[:50], {"offset": 50}),
            ("new scan ID mid-stream", rows[50:100], {"offset": 50, "scan": "b" * 32}),
            ("other Mac session", rows[50:100], {"offset": 50, "sid": "c" * 32}),
            ("old policy", rows[50:100], {"offset": 50, "policy": "old"}),
            ("wrong capability", rows[50:100], {"offset": 50, "active_paging_v1": False}),
            ("missing list", [], {"offset": 50, "active_lists": {FIRST: rows[50:100]}}),
            ("unselected list", [], {"offset": 50, "slot": THIRD}),
            ("short non-final page", rows[50:99], {"offset": 50}),
            ("oversized page", rows[50:101], {"offset": 50, "last": True}),
            ("completed row", [dict(rows[50], done=True)], {"offset": 50, "last": True}),
            ("ack before last page", rows[50:100], {"offset": 50, "ack": {"id": "f" * 32, "saved": True}}),
            ("legacy lists field", [], {"offset": 50, "lists": {}, "last": True}),
            ("mixed history envelope", [], {"offset": 50, "history": {}, "last": True}),
        ):
            with self.subTest(label=label):
                self.assertEqual((await self.active_page(rows_for_page, **fields))[0], 400)
                self.assertIs(self.bridge.lists, old_snapshot)
                self.assertEqual(len(self.events), old_event_count)
        self.assertEqual((await self.active_page(rows[50:100], offset=50))[0], 200)
        self.assertEqual((await self.active_page(rows[100:], offset=100, last=True))[0], 200)

    async def test_active_page_expiry_and_restart_do_not_publish_partial_data(self):
        await self.start_history()
        rows = self.active_rows(51)
        self.assertEqual((await self.active_page(rows[:50]))[0], 200)
        expired = self.bridge.active_scan["received"] + app.ACTIVE_PAGE_TTL + 1
        with patch.object(app.time, "monotonic", return_value=expired):
            self.assertEqual((await self.active_page(rows[50:], offset=50, last=True))[0], 400)
        self.assertIn(UID, self.bridge.lists[FIRST])
        self.bridge = app.Bridge(self.hass, self.entry)
        self.assertEqual((await self.active_page(rows[50:], offset=50, last=True))[0], 400)
        self.assertEqual(self.bridge.lists, {})
        self.assertEqual((await self.active_page(rows[:50], scan="b" * 32))[0], 200)
        self.assertEqual((await self.active_page(rows[50:], offset=50, scan="b" * 32, last=True))[0], 200)
        self.assertEqual(len(self.bridge.lists[FIRST]), 51)

    async def test_reopen_into_large_list_waits_for_final_page_and_ack(self):
        rows = self.active_rows(101)
        await self.start_history()
        for offset in (0, 50, 100):
            result, _ = await self.active_page(rows[offset:offset + 50], offset=offset, last=offset == 100)
            self.assertEqual(result, 200)
        old_snapshot = self.bridge.lists
        row = self.history_row()
        self.assertEqual((await self.post_history([row]))[0], 200)
        request = asyncio.create_task(self.bridge.reopen(FIRST, UID, row["rev"]))
        await asyncio.sleep(0)
        try:
            for offset in (0, 50, 100):
                result, reply = await self.active_page(rows[offset:offset + 50], offset=offset,
                                                       scan="b" * 32, last=offset == 100)
                self.assertEqual(result, 200)
                if offset < 100:
                    self.assertNotIn("reopen_command", reply)
                    self.assertIs(self.bridge.lists, old_snapshot)
            cmd = reply["reopen_command"]
            self.assertEqual(cmd["uid"], UID)
            rows.append(self.item)
            for offset in (0, 50, 100):
                fields = {"ack": {"id": cmd["id"], "saved": True}} if offset == 100 else {}
                result, _ = await self.active_page(rows[offset:offset + 50], offset=offset,
                                                   scan="c" * 32, last=offset == 100, **fields)
                self.assertEqual(result, 200)
                if offset < 100:
                    self.assertFalse(request.done())
            await request
            self.assertIn(UID, self.bridge.lists[FIRST])
            self.assertEqual(len(self.bridge.lists[FIRST]), 102)
            self.assertEqual(self.bridge.history_view(FIRST)["items"], [])
        finally:
            if not request.done():
                request.cancel()
                await asyncio.gather(request, return_exceptions=True)

    async def test_move_into_large_list_can_dispatch_and_confirm(self):
        await self.start_history()
        self.entry.options["move"] = [FIRST, SECOND]
        rows = self.active_rows(101)
        scan = "a" * 32
        for offset in (0, 50, 100):
            more = {"active_lists": {FIRST: [self.item], SECOND: rows[offset:]}} if offset == 100 else {}
            result, _ = await self.active_page(rows[offset:offset + 50], offset=offset, last=offset == 100,
                                               slot=SECOND, scan=scan, move_v1=True, **more)
            self.assertEqual(result, 200)
        request = asyncio.create_task(self.bridge.move(FIRST, SECOND, UID))
        await asyncio.sleep(0)
        try:
            for offset in (0, 50, 100):
                more = {"active_lists": {FIRST: [self.item], SECOND: rows[offset:]}} if offset == 100 else {}
                result, reply = await self.active_page(rows[offset:offset + 50], offset=offset, last=offset == 100,
                                                       slot=SECOND, scan="b" * 32, move_v1=True, **more)
                self.assertEqual(result, 200)
            cmd = reply["move_command"]
            self.assertEqual(cmd["destination"], SECOND)
            rows.append(self.item)
            for offset in (0, 50, 100):
                fields = {"ack": {"id": cmd["id"], "saved": True, "moved_uid": UID}} if offset == 100 else {}
                result, _ = await self.active_page(rows[offset:offset + 50], offset=offset, last=offset == 100,
                                                   slot=SECOND, scan="c" * 32, move_v1=True, **fields)
                self.assertEqual(result, 200)
            await request
            self.assertEqual(self.bridge.lists[FIRST], {})
            self.assertEqual(len(self.bridge.lists[SECOND]), 102)
            self.assertIn(UID, self.bridge.lists[SECOND])
        finally:
            if not request.done():
                request.cancel()
                await asyncio.gather(request, return_exceptions=True)

    async def test_one_time_pairing_and_derived_key_after_restart(self):
        message = self.message(client=CLIENT)
        self.assertEqual((await self.post(message, bytes.fromhex(TOKEN), app.PAIR))[0], 403)
        self.bridge.issue_pairing(TOKEN)
        code, reply = await self.post(message, bytes.fromhex(TOKEN), app.PAIR)
        self.assertEqual((code, reply["rid"], reply["paired"]), (200, message["rid"], True))
        self.assertIsNone(self.bridge.pairing)
        self.assertNotEqual(self.entry.data["key"], TOKEN)
        self.assertEqual((await self.post(message, bytes.fromhex(TOKEN), app.PAIR))[0], 400)
        self.bridge = app.Bridge(self.hass, self.entry)
        self.assertEqual((await self.catalog_only())[1]["selection"], [])
        self.assertEqual(self.bridge.lists, {})
        self.assertFalse(self.events)

    async def test_expired_pair_and_no_persistence(self):
        self.bridge.pairing = (TOKEN, app.time.monotonic() - 1)
        self.assertEqual((await self.post(self.message(client=CLIENT), bytes.fromhex(TOKEN), app.PAIR))[0], 403)
        self.assertNotIn("key", self.entry.data)

    async def test_selected_only_and_old_policy_ignored(self):
        self.setup_ready()
        self.assertEqual(set((await self.catalog_only())[1]["selection"]), {FIRST, SECOND})
        self.assertEqual((await self.sync(lists={FIRST: [], SECOND: [], THIRD: [self.item]}))[0], 400)
        self.assertEqual((await self.sync(lists={FIRST: []}))[0], 400)
        self.assertEqual((await self.sync(policy="stale"))[1]["policy"], "test-policy")
        self.assertEqual(self.bridge.lists, {})
        self.assertFalse(self.events)
        await self.sync()
        self.assertIn(UID, self.bridge.lists[FIRST])
        with self.assertRaises(HAError):
            await self.bridge.complete(SECOND, UID)
        self.assertEqual(PilotTodo(self.bridge, SECOND, "測試二")._attr_supported_features, 0)

    async def test_completion_is_confirmed_and_debug_has_no_title(self):
        self.setup_ready()
        task = await self.wait_request()
        command = (await self.sync())[1]["command"]
        self.assertEqual((command["slot"], command["uid"]), (FIRST, UID))
        self.assertFalse(task.done())
        self.assertFalse(self.bridge.lists[FIRST][UID]["done"])
        self.assertIsNone((await self.sync())[1]["command"])
        self.item["done"] = True
        await self.sync(ack={"id": command["id"], "saved": True})
        await task
        self.assertIn('"alarms":[]', self.events[-1][1]["snapshot_json"])
        self.assertNotIn("買牛奶", str(self.events))

    async def test_moved_restart_and_expired_command_not_sent(self):
        self.setup_ready()
        task = await self.wait_request()
        self.assertIsNone((await self.sync(lists={FIRST: [], SECOND: [self.item]}))[1]["command"])
        with self.assertRaises(HAError):
            await task
        self.assertIn(UID, self.bridge.lists[SECOND])
        task = await self.wait_request()
        self.counter += 1
        pkt = self.message(catalog=self.catalog, policy="test-policy", lists={FIRST: [self.item], SECOND: []})
        pkt["sid"] = "c" * 32
        self.assertIsNone((await self.post(pkt))[1]["command"])
        with self.assertRaises(HAError):
            await task
        task = await self.wait_request()
        self.bridge.pending["command"]["expires"] = 0
        self.assertIsNone((await self.sync())[1]["command"])
        with self.assertRaises(HAError):
            await task

    async def test_catalog_only_does_not_clear_or_confirm(self):
        self.setup_ready()
        task = await self.wait_request()
        cmd = (await self.sync())[1]["command"]
        await self.catalog_only(policy="test-policy", ack={"id": cmd["id"], "saved": True})
        self.assertFalse(task.done())
        self.assertIn(UID, self.bridge.lists[FIRST])
        self.assertEqual(len(self.events), 2)
        await self.sync(ack={"id": cmd["id"], "saved": False})
        with self.assertRaises(HAError):
            await task

    async def test_tamper_and_duplicate_rejected_and_availability_expires(self):
        self.setup_ready()
        pkt = self.message(catalog=self.catalog, policy="test-policy", lists={FIRST: [self.item], SECOND: []})
        self.assertEqual((await self.post(pkt))[0], 200)
        self.assertEqual((await self.post(pkt))[0], 409)
        self.assertEqual((await self.post(raw=seal(KEY, app.RESPONSE, self.message()), values=None))[0], 400)
        self.assertEqual((await self.post(raw=b"0" * 350001, values=None))[0], 413)
        self.bridge.items_at -= 20
        self.bridge.refresh_availability()
        self.assertIsNone(self.bridge.items_at)
        self.assertIn(UID, self.bridge.lists[FIRST])
        with self.assertRaises(HAError):
            await self.bridge.complete(FIRST, UID)

    async def test_disable_selection_does_not_write_icloud(self):
        self.setup_ready()
        task = await self.wait_request()
        self.entry.options = {"names": {SECOND: "測試二"}, "policy": "new"}
        code, reply = await self.sync()
        self.assertEqual(code, 200)
        self.assertEqual(reply["selection"], [SECOND])
        self.assertIsNone(reply["command"])
        with self.assertRaises(HAError):
            await task

    def test_dates_iso(self):
        self.assertEqual(parse_due("2026-12-11").isoformat(), "2026-12-11")
        self.assertEqual(parse_due("2026-12-11T18:30:00+08:00").isoformat(), "2026-12-11T18:30:00+08:00")


    async def prepare_edit(self, **fields):
        self.setup_ready()
        self.entry.options["edit"] = [FIRST]
        self.item.update(fields)
        await self.sync(edit_v1=True)
        return PilotTodo(self.bridge, FIRST, "test")

    def updated_item(self, **fields):
        fields = {"uid": UID, "summary": self.item["title"], "due": parse_due(self.item["due"]),
                  "status": Status.NEEDS_ACTION, **fields}
        return Item(**fields)

    async def send_edit(self, entity, **fields):
        task = asyncio.create_task(entity.async_update_todo_item(self.updated_item(**fields)))
        await asyncio.sleep(0)
        code, reply = await self.sync(edit_v1=True)
        self.assertEqual(code, 200)
        self.assertIsNone(reply["command"])
        self.assertIsNotNone(reply["edit_command"])
        return task, reply["edit_command"]

    def alarms(self):
        return json.loads(self.events[-1][1]["snapshot_json"][3:])["alarms"]

    async def test_old_mac_stays_completion_only_then_edit_features_enable(self):
        self.setup_ready()
        self.entry.options["edit"] = [FIRST]
        await self.sync()  # Old bridge sends no edit capability.
        entity = PilotTodo(self.bridge, FIRST, "test")
        self.assertEqual(entity._attr_supported_features, Feature.UPDATE_TODO_ITEM)
        with self.assertRaisesRegex(HAError, "updated Mac bridge"):
            await entity.async_update_todo_item(self.updated_item(summary="new"))
        await self.sync(edit_v1=True)
        entity._refresh()
        self.assertTrue(entity._attr_supported_features & Feature.SET_DUE_DATE_ON_ITEM)
        self.assertTrue(entity._attr_supported_features & Feature.SET_DUE_DATETIME_ON_ITEM)
        await self.sync(edit_v1=False)
        entity._refresh()
        self.assertEqual(entity._attr_supported_features, Feature.UPDATE_TODO_ITEM)

    async def test_title_only_preserves_alarm_and_due_with_offset(self):
        entity = await self.prepare_edit(due="2026-12-11T18:30:00+08:00")
        utc = datetime.fromisoformat("2026-12-11T10:30:00Z")
        task, cmd = await self.send_edit(entity, summary="改名", due=utc)
        self.assertEqual(cmd["changes"], {"title": "改名"})
        previous = self.alarms()
        self.item["title"] = "改名"
        await self.sync(edit_v1=True, ack={"id": cmd["id"], "saved": True})
        await task
        self.assertEqual(previous, self.alarms())

    async def test_time_change_replaces_alarm_without_touching_title(self):
        now = datetime.fromtimestamp(app.now_ms() / 1000, timezone.utc).replace(microsecond=0)
        old, new = now + timedelta(minutes=2), now + timedelta(minutes=8)
        entity = await self.prepare_edit(due=old.isoformat(), alarm=int(old.timestamp()) * 1000)
        previous = self.alarms()
        task, cmd = await self.send_edit(entity, due=new.astimezone(timezone(timedelta(hours=8))))
        self.assertEqual(cmd["changes"], {"due": new.strftime("%Y-%m-%dT%H:%M:%SZ")})
        self.assertEqual(self.alarms(), previous)
        self.item.update(due=new.isoformat(), alarm=int(new.timestamp()) * 1000)
        await self.sync(edit_v1=True, ack={"id": cmd["id"], "saved": True})
        await task
        self.assertEqual(self.alarms(), [{"key": previous[0]["key"], "when_ms": int(new.timestamp()) * 1000}])

    async def test_date_only_and_clear_have_no_alarm(self):
        entity = await self.prepare_edit()
        task, cmd = await self.send_edit(entity, due=date(2028, 2, 29), summary="全天")
        self.assertEqual(cmd["changes"], {"title": "全天", "due": "2028-02-29"})
        self.item.update(due="2028-02-29", alarm=None, title="全天")
        await self.sync(edit_v1=True, ack={"id": cmd["id"], "saved": True})
        await task
        self.assertEqual(self.alarms(), [])
        task, cmd = await self.send_edit(entity, due=None)
        self.assertEqual(cmd["changes"], {"due": None})
        self.item["due"] = None
        await self.sync(edit_v1=True, ack={"id": cmd["id"], "saved": True})
        await task
        self.assertEqual(self.alarms(), [])

    async def test_ack_with_wrong_alarm_or_missing_write_is_not_success(self):
        entity = await self.prepare_edit()
        task, cmd = await self.send_edit(entity, due=date(2028, 2, 29))
        self.item["due"] = "2028-02-29"  # The old alarm was not removed.
        await self.sync(edit_v1=True, ack={"id": cmd["id"], "saved": True})
        with self.assertRaisesRegex(HAError, "did not confirm"):
            await task
        task, cmd = await self.send_edit(entity, summary="new")
        await self.sync(edit_v1=True, ack={"id": cmd["id"], "saved": False})
        with self.assertRaisesRegex(HAError, "did not confirm"):
            await task

    async def test_permissions_and_unsupported_states_are_independent(self):
        entity = await self.prepare_edit()
        self.entry.options["write"] = []
        with self.assertRaisesRegex(HAError, "Completion is not allowed"):
            await entity.async_update_todo_item(self.updated_item(status=Status.COMPLETED))
        with self.assertRaisesRegex(HAError, "separately"):
            await entity.async_update_todo_item(self.updated_item(status=Status.COMPLETED, summary="new"))
        with self.assertRaisesRegex(HAError, "non-empty"):
            await entity.async_update_todo_item(self.updated_item(summary=" "))
        with self.assertRaisesRegex(HAError, "Unsupported due date"):
            await entity.async_update_todo_item(self.updated_item(due=datetime(2028, 3, 1)))
        for flag in ("recurring", "done"):
            self.item[flag] = True
            await self.sync(edit_v1=True)
            with self.assertRaisesRegex(HAError, "incomplete, non-recurring"):
                await entity.async_update_todo_item(self.updated_item(summary="new"))
            self.item[flag] = False
        self.assertIsNone(self.bridge.pending)

    async def test_edit_not_sent_if_revision_or_permission_changes(self):
        entity = await self.prepare_edit()
        for flag in ("revision", "permission"):
            task = asyncio.create_task(entity.async_update_todo_item(self.updated_item(summary="new")))
            await asyncio.sleep(0)
            if flag == "revision":
                self.item["rev"] = "e" * 64
            else:
                self.entry.options["edit"] = []
            _, reply = await self.sync(edit_v1=True)
            self.assertIsNone(reply["edit_command"])
            self.assertIsNone(reply["command"])
            with self.assertRaises(HAError):
                await task

    async def prepare_move(self):
        self.setup_ready()
        self.entry.options["move"] = [FIRST, SECOND]
        self.item["due"] = "2028-02-29T20:30:00+08:00"
        self.assertEqual((await self.sync(move_v1=True))[0], 200)

    async def send_move(self, identifier=UID):
        task = asyncio.create_task(self.bridge.move(FIRST, SECOND, identifier))
        await asyncio.sleep(0)
        status, reply = await self.sync(move_v1=True)
        self.assertEqual(status, 200)
        self.assertIsNone(reply["command"])
        self.assertIsNone(reply["edit_command"])
        command = reply["move_command"]
        self.assertEqual((command["slot"], command["destination"], command["uid"], command["rev"]),
                         (FIRST, SECOND, UID, self.item["rev"]))
        self.assertNotIn("changes", command)
        return task, command

    async def test_move_accepts_preserved_or_changed_uid_and_same_instant(self):
        for identifier, moved_uid in [(UID, UID), ("買牛奶", "e" * 64)]:
            with self.subTest(moved_uid=moved_uid):
                await self.prepare_move()
                task, cmd = await self.send_move(identifier)
                _, again = await self.sync(move_v1=True)
                self.assertIsNone(again["move_command"])
                self.assertFalse(task.done())
                ack = {"id": cmd["id"], "saved": True, "moved_uid": moved_uid}
                _, partial = await self.sync(move_v1=True, lists=None, ack=ack)
                self.assertIsNone(partial["move_command"])
                self.assertFalse(task.done())
                row = {**self.item, "uid": moved_uid, "rev": "0" * 64, "due": "2028-02-29T12:30:00Z"}
                status, _ = await self.sync(move_v1=True, lists={FIRST: [], SECOND: [row]}, ack=ack)
                self.assertEqual(status, 200)
                await task
                self.assertEqual(self.bridge.lists, {FIRST: {}, SECOND: {moved_uid: row}})

    async def test_move_requires_both_lists_and_matching_saved_fresh_snapshot(self):
        for case in ("source-still-present", "no-target", "mismatched-alarm", "no-uid", "rejected", "existing-target"):
            with self.subTest(case=case):
                await self.prepare_move()
                new_uid = "e" * 64
                row = {**self.item, "uid": new_uid}
                if case == "existing-target":
                    await self.sync(move_v1=True, lists={FIRST: [self.item], SECOND: [row]})
                task = asyncio.create_task(self.bridge.move(FIRST, SECOND, UID))
                await asyncio.sleep(0)
                _, delivery = await self.sync(move_v1=True, lists={FIRST: [self.item], SECOND: [row] if case == "existing-target" else []})
                cmd = delivery["move_command"]
                self.assertIsNotNone(cmd)
                ack = {"id": cmd["id"], "saved": case != "rejected"}
                if case not in ("no-uid", "rejected"):
                    ack["moved_uid"] = new_uid
                if case == "mismatched-alarm":
                    row = {**row, "alarm": None}
                lists = {FIRST: [self.item] if case == "source-still-present" else [],
                         SECOND: [] if case == "no-target" else [row]}
                await self.sync(move_v1=True, lists=lists, ack=ack)
                with self.assertRaisesRegex(HAError, "did not confirm"):
                    await task
                self.assertIsNone(self.bridge.pending)

    async def test_move_rejects_invalid_inputs_before_queuing(self):
        await self.prepare_move()
        with self.assertRaisesRegex(HAError, "different"):
            await self.bridge.move(FIRST, FIRST, UID)
        with self.assertRaisesRegex(HAError, "permission"):
            await self.bridge.move(FIRST, THIRD, UID)
        self.entry.options["move"] = [FIRST]
        with self.assertRaisesRegex(HAError, "permission"):
            await self.bridge.move(FIRST, SECOND, UID)
        self.entry.options["move"] = [FIRST, SECOND]
        await self.sync()  # old Mac still supports the older commands, not move
        with self.assertRaisesRegex(HAError, "updated Mac"):
            await self.bridge.move(FIRST, SECOND, UID)
        duplicate = {**self.item, "uid": "e" * 64}
        await self.sync(move_v1=True, lists={FIRST: [self.item, duplicate], SECOND: []})
        with self.assertRaisesRegex(HAError, "No unique reminder"):
            await self.bridge.move(FIRST, SECOND, self.item["title"])
        full = [{**self.item, "uid": f"{i:064x}"} for i in range(100)]
        await self.sync(move_v1=True, lists={FIRST: [self.item], SECOND: full})
        with self.assertRaisesRegex(HAError, "100-item limit"):
            await self.bridge.move(FIRST, SECOND, UID)
        for flag in ("recurring", "done"):
            self.item[flag] = True
            await self.sync(move_v1=True)
            with self.assertRaisesRegex(HAError, "Cannot move"):
                await self.bridge.move(FIRST, SECOND, UID)
            self.item[flag] = False
        self.assertIsNone(self.bridge.pending)

    async def test_move_not_delivered_after_policy_change_or_uid_revision_change(self):
        for case in ("permission", "revision", "expiry", "old-mac", "policy"):
            with self.subTest(case=case):
                await self.prepare_move()
                task = asyncio.create_task(self.bridge.move(FIRST, SECOND, UID))
                await asyncio.sleep(0)
                options = {"move_v1": True}
                if case == "permission":
                    self.entry.options["move"] = [FIRST]
                elif case == "revision":
                    self.item["rev"] = "e" * 64
                elif case == "old-mac":
                    options["move_v1"] = False
                elif case == "policy":
                    self.entry.options["policy"] = options["policy"] = "new-policy"
                else:
                    self.bridge.pending["command"]["expires"] = app.now_ms() - 1
                _, reply = await self.sync(**options)
                self.assertIsNone(reply["move_command"])
                self.assertIsNone(reply["command"])
                self.assertIsNone(reply["edit_command"])
                with self.assertRaises(HAError):
                    await task

    async def prepare_move_rename(self):
        await self.prepare_move()
        self.entry.options["edit"] = [FIRST]
        caps = {"move_v1": True, "edit_v1": True, "move_rename_v1": True}
        self.assertEqual((await self.sync(**caps))[0], 200)
        return caps

    async def queue_move_rename(self):
        task = asyncio.create_task(self.bridge.move(FIRST, SECOND, UID, new_title="Renamed \u8cb7\u725b\u5976"))
        await asyncio.sleep(0)
        return task

    async def test_move_rename_uses_one_distinct_command_and_checks_full_results(self):
        caps = await self.prepare_move_rename()
        self.assertTrue(PilotTodo(self.bridge, FIRST, "First")._attr_extra_state_attributes["mac_reminders_move_rename"])
        self.assertNotIn("mac_reminders_move_rename", PilotTodo(self.bridge, SECOND, "Second")._attr_extra_state_attributes)
        task = await self.queue_move_rename()
        _, reply = await self.sync(**caps)
        cmd = reply["move_rename_command"]
        self.assertEqual({k: cmd[k] for k in ("uid", "destination", "new_title")},
                         {"uid": UID, "destination": SECOND, "new_title": "Renamed \u8cb7\u725b\u5976"})
        self.assertNotIn("changes", cmd)
        for key in ("command", "move_command", "edit_command", "reopen_command", "repeat_command"):
            self.assertIsNone(reply[key])
        moved_uid = "e" * 64
        ack = {"id": cmd["id"], "saved": True, "moved_uid": moved_uid}
        _, partial = await self.sync(lists=None, ack=ack, **caps)
        self.assertIsNone(partial["move_rename_command"])
        self.assertFalse(task.done())
        row = {**self.item, "uid": moved_uid, "rev": "0" * 64, "title": cmd["new_title"], "due": "2028-02-29T12:30:00Z"}
        status, confirmed = await self.sync(lists={FIRST: [], SECOND: [row]}, ack=ack, **caps)
        self.assertEqual(status, 200)
        self.assertIsNone(confirmed["move_rename_command"])
        await task
        self.assertEqual(self.bridge.lists[SECOND][moved_uid], row)

    async def test_move_rename_does_not_confirm_move_only_or_other_field_changes(self):
        for case in ("old-title", "alarm", "due", "source-still-present", "no-target"):
            with self.subTest(case=case):
                caps = await self.prepare_move_rename()
                task = await self.queue_move_rename()
                _, reply = await self.sync(**caps)
                cmd = reply["move_rename_command"]
                moved_uid = "e" * 64
                row = {**self.item, "uid": moved_uid, "title": cmd["new_title"]}
                if case == "old-title":
                    row["title"] = self.item["title"]
                elif case == "alarm":
                    row["alarm"] = None
                elif case == "due":
                    row["due"] = "2028-03-01"
                await self.sync(lists={FIRST: [self.item] if case == "source-still-present" else [],
                                       SECOND: [] if case == "no-target" else [row]},
                                ack={"id": cmd["id"], "saved": True, "moved_uid": moved_uid}, **caps)
                with self.assertRaisesRegex(HAError, "did not confirm"):
                    await task
                self.assertIsNone(self.bridge.pending)

    async def test_move_rename_checks_capability_and_edit_permission_at_delivery(self):
        for case in ("old-mac", "edit-capability", "edit-revoked", "new-session"):
            with self.subTest(case=case):
                caps = await self.prepare_move_rename()
                task = await self.queue_move_rename()
                if case == "old-mac":
                    caps.pop("move_rename_v1")
                elif case == "edit-capability":
                    caps["edit_v1"] = False
                elif case == "edit-revoked":
                    self.entry.options["edit"] = []
                else:
                    caps["sid"] = "f" * 32
                _, reply = await self.sync(**caps)
                for key in ("command", "move_command", "edit_command", "move_rename_command"):
                    self.assertIsNone(reply[key])
                with self.assertRaises(HAError):
                    await task

    async def test_move_rename_requires_full_capability_snapshot_and_non_empty_uid_target(self):
        await self.prepare_move()
        self.entry.options["edit"] = [FIRST]
        await self.sync(move_v1=True, edit_v1=True, move_rename_v1=True, lists=None)
        self.assertFalse(self.bridge.move_rename_v1)
        with self.assertRaisesRegex(HAError, "updated Mac"):
            await self.bridge.move(FIRST, SECOND, UID, new_title="Renamed")
        caps = await self.prepare_move_rename()
        for title in ("", " ", "x" * 181, "A\nB", "A\x7fB"):
            with self.assertRaisesRegex(HAError, "single-line title"):
                await self.bridge.move(FIRST, SECOND, UID, new_title=title)
        with self.assertRaisesRegex(HAError, "exact reminder UID"):
            await self.bridge.move(FIRST, SECOND, self.item["title"], new_title="Renamed")
        missing_uid = "e" * 64
        await self.sync(lists={FIRST: [{**self.item, "title": missing_uid}], SECOND: []}, **caps)
        with self.assertRaisesRegex(HAError, "No unique reminder"):
            await self.bridge.move(FIRST, SECOND, missing_uid, new_title="Renamed")
        self.entry.options["edit"] = []
        with self.assertRaisesRegex(HAError, "editing for the source"):
            await self.bridge.move(FIRST, SECOND, UID, new_title="Renamed")
        self.assertIsNone(self.bridge.pending)

    async def test_move_rename_paged_capability_requires_same_flags_for_each_page(self):
        await self.prepare_move()
        self.entry.options["edit"] = [FIRST]
        start = {"move_v1": True, "edit_v1": True, "move_rename_v1": True}
        rows = self.active_rows(51)
        status, _ = await self.active_page(rows[:50], **start)
        self.assertEqual(status, 200)
        self.assertFalse(self.bridge.move_rename_v1)
        status, _ = await self.active_page(rows[50:], offset=50, last=True, **{**start, "move_rename_v1": False})
        self.assertEqual(status, 400)
        self.assertFalse(self.bridge.move_rename_v1)
        status, _ = await self.active_page(rows[50:], offset=50, last=True, **start)
        self.assertEqual(status, 200)
        self.assertTrue(self.bridge.move_rename_v1)

    async def test_move_action_only_resolves_enabled_lists_from_same_integration(self):
        await self.prepare_move()
        entities = {name: SimpleNamespace(platform=app.DOMAIN, domain="todo", config_entry_id="bridge",
                                          disabled_by=None, unique_id=slot)
                    for name, slot in (("todo.from", FIRST), ("todo.to", SECOND))}
        self.entry.runtime_data = self.bridge
        self.hass.config_entries.async_get_entry = {"bridge": self.entry}.get
        self.entry.state = None
        with patch.object(app.er, "async_get", return_value=SimpleNamespace(async_get=entities.get), create=True), \
             patch.object(app, "async_register_admin_service") as register:
            app.panel_custom.async_register_panel.reset_mock()
            self.assertTrue(await app.async_setup(self.hass, {}))
            config, = self.hass.http.async_register_static_paths.call_args.args[0]
            self.assertEqual(config[0], app.EDITOR_URL)
            self.assertTrue(config[1].endswith("editor.js"))
            self.assertFalse(config[2]["cache_headers"])
            app.panel_custom.async_register_panel.assert_not_awaited()
            self.assertEqual(register.call_args.args[1:3], (app.DOMAIN, "move_reminder"))
            action = register.call_args.args[3]
            call = SimpleNamespace(data={"source": "todo.from", "destination": "todo.to", "item": UID})
            dest = entities["todo.to"]
            for field, invalid in (("platform", "local_todo"), ("config_entry_id", "another"), ("disabled_by", "user")):
                original = getattr(dest, field)
                setattr(dest, field, invalid)
                with self.assertRaisesRegex(HAError, "same Mac Reminders Bridge"):
                    await action(call)
                setattr(dest, field, original)
            with self.assertRaisesRegex(HAError, "is not loaded"):
                await action(call)
            self.entry.state = app.ConfigEntryState.LOADED
            with patch.object(self.bridge, "move") as move:
                await action(call)
                move.assert_awaited_once_with(FIRST, SECOND, UID)
                move.reset_mock()
                call.data["new_title"] = "Renamed"
                await action(call)
                move.assert_awaited_once_with(FIRST, SECOND, UID, new_title="Renamed")

    async def test_sidebar_option_is_off_and_can_be_set_without_an_online_mac(self):
        self.setup_ready()  # offline; list settings and policy already exist
        self.entry.runtime_data = self.bridge
        self.entry.options["future_key"] = "preserve this"
        flow = BridgeOptions()
        flow.config_entry = self.entry
        flow.async_show_menu = lambda **kw: kw
        flow.async_show_form = lambda **kw: kw
        flow.async_create_entry = lambda **kw: kw["data"]
        self.assertIn("sidebar", (await flow.async_step_init())["menu_options"])
        form = await flow.async_step_sidebar()
        self.assertEqual(form["data_schema"], {(app.OPT_SHOW_EDITOR, "False"): bool})
        before = deepcopy(self.entry.options)
        self.entry.options = await flow.async_step_sidebar({app.OPT_SHOW_EDITOR: True})
        self.assertEqual(self.entry.options, {**before, app.OPT_SHOW_EDITOR: True})
        self.assertIn((app.OPT_SHOW_EDITOR, "True"), (await flow.async_step_sidebar())["data_schema"])
        self.assertFalse((await flow.async_step_sidebar({app.OPT_SHOW_EDITOR: False}))[app.OPT_SHOW_EDITOR])

        await self.sync(move_v1=True)
        updated = await flow.async_step_lists({"selected": [FIRST, SECOND]})
        self.assertIs(updated[app.OPT_SHOW_EDITOR], True)
        self.assertEqual(updated["future_key"], before["future_key"])
        self.assertNotEqual(updated["policy"], before["policy"])

    def list_options_flow(self):
        flow = BridgeOptions()
        self.entry.runtime_data = self.bridge
        flow.config_entry = self.entry
        flow.async_show_form = lambda **kw: kw
        flow.async_create_entry = lambda **kw: kw["data"]
        flow.async_abort = lambda **kw: kw
        return flow

    async def test_sync_selection_is_the_only_field_and_grants_all_three_on_submit(self):
        self.setup_ready()
        await self.sync()
        self.entry.options.update({app.OPT_SHOW_EDITOR: True, app.OPT_SHOW_NATIVE_HISTORY: True})
        previous = deepcopy(self.entry.options)
        flow = self.list_options_flow()
        form = await flow.async_step_lists()
        self.assertEqual(list(form["data_schema"]), [("selected", repr([FIRST, SECOND]))])
        self.assertEqual(self.entry.options, previous)  # Opening the form doesn't upgrade existing permissions.
        self.assertEqual(self.bridge.writable, [FIRST])
        self.assertEqual(self.bridge.editable, [])
        self.assertEqual(self.bridge.movable, [])

        updated = await flow.async_step_lists({"selected": [THIRD, SECOND, SECOND]})
        self.assertEqual(updated["names"], {SECOND: self.catalog[SECOND], THIRD: self.catalog[THIRD]})
        for key in ("write", "edit", "move"):
            self.assertEqual(updated[key], sorted([SECOND, THIRD]))
        self.assertNotEqual(updated["policy"], previous["policy"])
        self.assertTrue(updated[app.OPT_SHOW_EDITOR])
        self.assertTrue(updated[app.OPT_SHOW_NATIVE_HISTORY])
        self.assertEqual(self.entry.options, previous)  # HA owns persistence of the returned options.

        self.entry.options = updated
        self.assertEqual((await self.sync())[1]["selection"], sorted([SECOND, THIRD]))
        self.assertNotIn(FIRST, self.bridge.writable)
        self.assertNotIn(FIRST, self.bridge.editable)
        self.assertNotIn(FIRST, self.bridge.movable)

    async def test_sync_selection_empty_removes_all_permissions_and_commands(self):
        self.setup_ready()
        pending = await self.wait_request()
        self.entry.options = await self.list_options_flow().async_step_lists({"selected": []})
        self.assertEqual(self.entry.options["names"], {})
        for key in ("write", "edit", "move"):
            self.assertEqual(self.entry.options[key], [])
        _, reply = await self.sync()
        self.assertEqual(reply["selection"], [])
        for key in ("command", "edit_command", "move_command", "reopen_command"):
            self.assertIsNone(reply[key])
        with self.assertRaises(HAError):
            await pending

    async def test_sync_selection_rejects_unknown_or_over_limit_and_cannot_save_offline(self):
        self.setup_ready()
        flow = self.list_options_flow()
        self.assertEqual((await flow.async_step_lists())["reason"], "mac_offline")
        self.catalog.update({f"{i:064x}": f"List {i}" for i in range(11)})
        await self.sync()
        before = deepcopy(self.entry.options)
        for invalid in (["d" * 64], list(self.catalog)[:11]):
            with self.subTest(invalid=invalid):
                self.assertEqual((await flow.async_step_lists({"selected": invalid}))["errors"],
                                 {"base": "invalid_selection"})
                self.assertEqual(self.entry.options, before)
        at_limit = await flow.async_step_lists({"selected": list(self.catalog)[:10]})
        self.assertEqual(len(at_limit["names"]), 10)

    async def test_sidebar_lifecycle_is_admin_only_and_does_not_reload_sync(self):
        self.setup_ready()
        await self.sync()
        self.entry.runtime_data = self.bridge
        self.entry.entry_id = "bridge"
        callbacks, listeners = [], []
        self.entry.async_on_unload = callbacks.append
        def add_listener(listener):
            listeners.append(listener)
            return lambda: listeners.remove(listener)
        self.entry.add_update_listener = add_listener
        self.hass.config_entries.async_schedule_reload = Mock()
        panel = app.panel_custom.async_register_panel
        remove = app.frontend.async_remove_panel
        panel.reset_mock()
        remove.reset_mock()
        await app._async_setup_editor_options(self.hass, self.entry)
        listener, = listeners
        panel.assert_not_awaited()  # existing entries without a preference also default to off
        self.entry.options[app.OPT_SHOW_EDITOR] = True
        await listener(self.hass, self.entry)
        await listener(self.hass, self.entry)  # unrelated entry update, e.g. pairing
        panel.assert_awaited_once()
        self.assertTrue(panel.call_args.kwargs["require_admin"])
        self.assertEqual(panel.call_args.args[1], app.EDITOR_PANEL)
        self.entry.options[app.OPT_SHOW_EDITOR] = False
        await listener(self.hass, self.entry)
        remove.assert_called_once_with(self.hass, app.EDITOR_PANEL)
        self.hass.config_entries.async_schedule_reload.assert_not_called()
        self.assertIs(self.entry.runtime_data, self.bridge)
        self.assertIn(UID, self.bridge.lists[FIRST])
        self.assertEqual(self.bridge.policy, "test-policy")

        self.entry.options[app.OPT_SHOW_EDITOR] = True
        await listener(self.hass, self.entry)
        self.entry.options["policy"] = "new-policy"
        await listener(self.hass, self.entry)
        await listener(self.hass, self.entry)
        self.hass.config_entries.async_schedule_reload.assert_called_once_with("bridge")
        while callbacks:
            callbacks.pop()()
        self.assertFalse(listeners)
        self.assertEqual(remove.call_count, 2)
        await listener(self.hass, self.entry)  # ignore an update scheduled just before unload
        self.assertEqual(panel.await_count, 2)

        await app._async_setup_editor_options(self.hass, self.entry)  # honor saved on after reload/restart
        self.assertEqual(panel.await_count, 3)
        while callbacks:
            callbacks.pop()()
        self.assertEqual(remove.call_count, 3)

    async def test_editor_reports_move_opt_in_and_updates_when_mac_capability_changes(self):
        await self.prepare_move()
        for slot, enabled in ((FIRST, True), (SECOND, True), (THIRD, False)):
            entity = PilotTodo(self.bridge, slot, "Test")
            self.assertEqual(entity._attr_extra_state_attributes, {
                "mac_reminders_bridge": True, "mac_reminders_move": enabled,
                "mac_reminders_complete": slot == FIRST, "mac_reminders_history_revision": self.bridge.history_revision,
            })
        with patch.object(app, "async_dispatcher_send") as dispatch:
            await self.sync(move_v1=False)  # same data, old Mac capabilities
            dispatch.assert_called_once_with(self.hass, app.SIGNAL)
        entity = PilotTodo(self.bridge, FIRST, "Test")
        self.assertFalse(entity._attr_extra_state_attributes["mac_reminders_move"])

    def history_row(self, uid=UID, **fields):
        return {"uid": uid, "title": "完成嘅提醒", "rev": "e" * 64, "recurring": False,
                "completed_ms": self.counter - 2000, **fields}

    async def post_history(self, rows, *, slot=FIRST, offset=0, last=True, more=False, **headers):
        return await self.post(self.message(policy="test-policy", history={"slot": slot, "scan": "1" * 32,
                                    "offset": offset, "last": last, "more": more, "rows": rows}, **headers))

    async def start_history(self, **attrs):
        self.setup_ready()
        self.entry.options[app.OPT_SHOW_EDITOR] = True
        self.assertTrue((await self.sync(history_v1=True, **attrs))[1]["history_v1"])

    async def test_history_negotiation_defers_unsent_write_and_legacy_still_works(self):
        self.setup_ready()
        _, reply = await self.sync(history_capable_v1=True)
        self.assertTrue(reply["history_v1"])
        self.assertEqual(self.bridge.history_view(FIRST)["status"], "unsupported")
        self.assertEqual((await self.post_history([]))[0], 409)
        task = asyncio.create_task(self.bridge.complete(FIRST, UID))
        await asyncio.sleep(0)
        self.assertIsNone((await self.sync(history_capable_v1=True))[1]["command"])
        _, reply = await self.sync(history_v1=True, history_capable_v1=True)
        cmd = reply["command"]
        self.assertIsNotNone(cmd)
        completed = dict(self.item, done=True)
        self.assertEqual((await self.sync(history_v1=True, lists={FIRST: [completed], SECOND: []}))[0], 400)
        # A Mac returning to legacy after delivery must not confirm a command issued in active-only mode.
        ack = {"id": cmd["id"], "saved": True}
        await self.sync(lists={FIRST: [completed], SECOND: []}, ack=ack)
        with self.assertRaises(HAError):
            await task
        self.assertTrue(self.bridge.lists[FIRST][UID]["done"])

    async def test_history_pages_atomic_and_do_not_change_active_availability_or_events(self):
        no_alarm = {k: v for k, v in self.item.items() if k not in ("alarm", "due")}
        active = [dict(no_alarm, uid=f"{i:064x}") for i in range(100, 137)]
        await self.start_history(lists={FIRST: active, SECOND: [self.item]})
        self.assertEqual(self.bridge.history_view(FIRST)["status"], "waiting")
        self.assertEqual(len(self.bridge.lists[FIRST]), 37)
        self.assertEqual(len(PilotTodo(self.bridge, FIRST, "Undated")._attr_todo_items), 37)
        snapshot = json.loads(self.events[-1][1]["snapshot_json"][3:])
        self.assertEqual([alarm["key"] for alarm in snapshot["alarms"]], [f"{SECOND}:{UID}"])
        observed = (self.bridge.items_at, self.bridge.received, self.bridge.last, len(self.events))
        scan = [self.history_row(f"{i:064x}") for i in range(50)]
        self.assertEqual((await self.post_history(scan, last=False))[0], 200)
        self.assertEqual(self.bridge.history_view(FIRST)["items"], [])
        self.assertEqual((await self.post_history([self.history_row("e" * 64)], offset=100))[0], 409)
        newest = self.history_row("9" * 64, completed_ms=self.counter - 1)
        self.assertEqual((await self.post_history([newest], offset=50))[0], 200)
        self.assertEqual(self.bridge.history_view(FIRST)["items"][0], newest)
        self.assertEqual(len(self.bridge.history_view(FIRST)["items"]), 51)
        self.assertEqual(self.bridge.history_view(SECOND)["status"], "waiting")
        self.assertEqual((self.bridge.items_at, self.bridge.received, self.bridge.last, len(self.events)), observed)
        self.assertEqual((await self.post_history([], slot=SECOND))[0], 200)
        self.assertEqual(self.bridge.history_view(SECOND), {"status": "ready", "items": [], "more": False})

    async def test_history_outside_policy_replay_expiry_and_reopen_from_phone(self):
        await self.start_history(lists={FIRST: [], SECOND: []})
        row = self.history_row()
        self.assertEqual((await self.post_history([row], slot=THIRD))[0], 409)
        self.assertEqual((await self.post_history([row], sid="3" * 32))[0], 409)
        self.assertEqual((await self.post_history([row], ts=self.counter - app.HISTORY_DAYS_MS))[0], 400)
        self.assertEqual((await self.post_history([row]))[0], 200)
        good_ts = self.counter
        self.assertEqual((await self.post_history([], ts=good_ts))[0], 409)
        self.assertEqual(self.bridge.history_view(FIRST)["items"], [row])
        self.assertEqual((await self.sync(history_v1=True))[0], 200)  # iPhone reopens, Mac sees active again
        self.assertEqual(self.bridge.history_view(FIRST)["items"], [])
        self.assertEqual((await self.post_history([row]))[0], 200)  # stale in-flight history can't re-add it
        self.assertEqual(self.bridge.history_view(FIRST)["items"], [])
        with patch.object(app.time, "monotonic", return_value=self.bridge.received + app.HISTORY_TTL + 1):
            self.bridge.refresh_availability()
            self.assertEqual(self.bridge.history_view(FIRST)["status"], "waiting")
        self.entry.options["policy"] = "replacement"
        self.assertEqual((await self.post_history([row]))[0], 409)
        self.assertEqual(self.bridge.history_view(FIRST)["status"], "unsupported")

    async def test_active_completion_requires_command_proof_and_absence_even_if_history_arrived(self):
        for case in ("confirmed", "plain_ack", "wrong_uid", "still_active", "save_failed"):
            with self.subTest(case=case):
                await self.start_history()
                task = asyncio.create_task(self.bridge.complete(FIRST, UID))
                await asyncio.sleep(0)
                cmd = (await self.sync(history_v1=True))[1]["command"]
                ack = {"id": cmd["id"], "saved": case != "save_failed"}
                if case in ("confirmed", "still_active", "wrong_uid"):
                    ack["completed_uid"] = "9" * 64 if case == "wrong_uid" else UID
                await self.catalog_only(history_v1=True, policy="test-policy", ack=ack)
                await self.post_history([self.history_row()])
                self.assertFalse(self.bridge.pending["future"].done())
                await self.sync(history_v1=True, ack=ack, lists={FIRST: [self.item] if case == "still_active" else [], SECOND: []})
                if case == "confirmed":
                    await task
                else:
                    with self.assertRaises(HAError):
                        await task

    def daily_item(self):
        return {**self.item, "recurring": True, "due": "2026-12-11T06:00:00Z",
                "repeat_next_ms": int(datetime(2026, 12, 12, 6, tzinfo=timezone.utc).timestamp()) * 1000}

    async def route_setup(self, *, existing=False):
        self.setup_ready()
        self.entry.options.update(move=[FIRST, SECOND], edit=[SECOND], attribute_lists=[FIRST])
        self.caps = dict(history_v1=True, active_paging_v1=True, move_v1=True, edit_v1=True, route_repeat_v1=True)
        due = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=7)
        tomorrow = due + timedelta(days=1)
        self.item = dict(self.item, title="交表工作", recurring=True, due=due.isoformat(),
                         alarm=int(due.timestamp() - 120) * 1000, repeat_next_ms=int(tomorrow.timestamp()) * 1000)
        self.copy = dict(uid="6" * 64, rev="7" * 64, title="交表", recurring=False, done=False,
                         alarm=self.item["alarm"], due=due.astimezone(timezone(timedelta(hours=8))).isoformat())
        self.after = dict(self.item, due=tomorrow.isoformat(), rev="4" * 64,
                          alarm=self.item["alarm"] + 86_400_000, repeat_next_ms=self.item["repeat_next_ms"] + 86_400_000)
        self.initial = {FIRST: [self.item], SECOND: [self.copy] if existing else []}
        self.assertEqual((await self.sync(**self.caps, lists=self.initial))[0], 200)
        public = PilotTodo(self.bridge, FIRST, "Repeat")._attr_extra_state_attributes["all_todos"][0]
        self.route_args = (FIRST, SECOND, public["todo_id"], public["repeat_route_token"], "交表")
        self.assertNotEqual(public["todo_id"], UID)
        self.assertNotIn(self.item["rev"], public.values())

    async def queue_route(self):
        task = asyncio.create_task(self.bridge.route_repeat(*self.route_args))
        await asyncio.sleep(0)
        self.assertIsNotNone(self.bridge.pending)
        return task

    async def test_route_dispatches_once_and_confirms_copy_completed_and_next(self):
        await self.route_setup()
        task = await self.queue_route()
        with self.assertRaisesRegex(HAError, "in progress"):
            await self.bridge.route_repeat(*self.route_args)
        reply = (await self.sync(**self.caps))[1]
        cmd = reply["route_repeat_command"]
        self.assertEqual((cmd["uid"], cmd["destination"], cmd["new_title"], cmd["alarm_ms"], cmd["next_ms"]),
                         (UID, SECOND, "交表", self.item["alarm"], self.item["repeat_next_ms"]))
        self.assertTrue(all(reply[k] is None for k in ("command", "edit_command", "move_command", "repeat_command",
                                                        "move_rename_command", "reopen_command")))
        self.assertNotIn("route_repeat_command", (await self.sync(**self.caps))[1])
        ack = dict(id=cmd["id"], saved=True, completed_uid="9" * 64, copied_uid=self.copy["uid"])
        await self.sync(**self.caps, lists={FIRST: [self.after], SECOND: [self.copy]}, ack=ack)
        await task
        with self.assertRaises(HAError):
            await self.bridge.route_repeat(*self.route_args)
        self.assertIsNone(self.bridge.pending)

    async def test_route_rejects_stale_selection_capability_and_edits_before_delivery(self):
        for field in ("policy", "edit", "write", "move", "attribute_lists", "route_repeat_v1", "sid", "rev", "title", "alarm"):
            with self.subTest(field=field):
                await self.route_setup()
                task = await self.queue_route()
                if field in ("policy", "edit", "write", "move", "attribute_lists"):
                    self.entry.options[field] = "changed" if field == "policy" else []
                elif field == "sid":
                    self.caps[field] = "8" * 32
                elif field == "route_repeat_v1":
                    self.caps.pop(field)
                else:
                    self.item[field] = {"rev": "0" * 64, "title": "交表出門口", "alarm": app.now_ms() - 1}[field]
                reply = (await self.sync(**self.caps))[1]
                self.assertNotIn("route_repeat_command", reply)
                self.assertIsNone(reply["repeat_command"])
                with self.assertRaises(HAError):
                    await task

    async def test_route_no_false_success_for_partial_result_or_existing_copy(self):
        for bad in ("copy_only", "no_copy", "wrong_title", "wrong_alarm", "wrong_due", "recurring_copy", "next_alarm",
                    "next_title", "existing", "missing_proof", "saved_false"):
            with self.subTest(bad=bad):
                await self.route_setup(existing=bad == "existing")
                task = await self.queue_route()
                cmd = (await self.sync(**self.caps, lists=self.initial))[1]["route_repeat_command"]
                ack = dict(id=cmd["id"], saved=True, completed_uid="9" * 64, copied_uid=self.copy["uid"])
                if bad == "wrong_title": self.copy["title"] = "not the copy"
                if bad == "wrong_alarm": self.copy["alarm"] += 1000
                if bad == "wrong_due": self.copy["due"] = "2026-12-12"
                if bad == "recurring_copy": self.copy["recurring"] = True
                if bad == "next_alarm": self.after["alarm"] = None
                if bad == "next_title": self.after["title"] = "交表"
                if bad == "missing_proof": ack.pop("copied_uid")
                if bad == "saved_false": ack = dict(id=cmd["id"], saved=False)
                state = {FIRST: [self.item if bad == "copy_only" else self.after],
                         SECOND: [] if bad == "no_copy" else [self.copy]}
                self.assertEqual((await self.sync(**self.caps, lists=state, ack=ack))[0], 200)
                with self.assertRaisesRegex(HAError, "check both lists|Check both lists"):
                    await task
                self.assertIsNone(self.bridge.pending)

    async def test_route_and_tt1_same_minute_recheck_after_one_confirmed_action(self):
        for first, outcome in (("move", "ok"), ("route", "ok"), ("move", "edited"), ("route", "failed")):
            with self.subTest(first=first, outcome=outcome):
                await self.route_setup()
                plain = dict(self.copy, uid="8" * 64, title="other")
                state = {FIRST: [self.item], SECOND: [plain]}
                await self.sync(**self.caps, lists=state)
                move = lambda: self.bridge.move(SECOND, FIRST, plain["uid"])
                route = lambda: self.bridge.route_repeat(*self.route_args)
                one, two = (move, route) if first == "move" else (route, move)
                a = asyncio.create_task(one())
                await asyncio.sleep(0)
                b = asyncio.create_task(two())
                await asyncio.sleep(0)
                self.assertFalse(b.done())
                for index, kind in enumerate((first, "move" if first == "route" else "route")):
                    task = (a, b)[index]
                    if index and outcome != "ok":
                        with self.assertRaises(HAError):
                            await task
                        break
                    if index:
                        for _ in range(10):
                            if self.bridge.pending or task.done(): break
                            await asyncio.sleep(0)
                    cmd = (await self.sync(**self.caps, lists=state))[1]["move_command" if kind == "move" else "route_repeat_command"]
                    if outcome == "failed":
                        ack = dict(id=cmd["id"], saved=False)
                    elif kind == "move":
                        ack = dict(id=cmd["id"], saved=True, moved_uid=plain["uid"])
                        state[SECOND].remove(plain)
                        state[FIRST].append(plain)
                        if outcome == "edited": state[FIRST][0] = dict(self.item, rev="1" * 64)
                    else:
                        ack = dict(id=cmd["id"], saved=True, copied_uid=self.copy["uid"], completed_uid="9" * 64)
                        state[FIRST][0] = self.after
                        state[SECOND].append(self.copy)
                    await self.sync(**self.caps, lists=state, ack=ack)
                    if outcome == "failed":
                        with self.assertRaises(HAError):
                            await task
                    else:
                        await task
                self.assertIsNone(self.bridge.pending)

    async def test_route_input_and_clock_guards(self):
        await self.route_setup()
        now = 123 * 60_000 + 25_000
        self.assertFalse(app.route_window(now, now))
        self.assertTrue(app.route_window(134 * 60_000 - 1, now))
        self.assertFalse(app.route_window(134 * 60_000, now))
        self.assertFalse(app.route_window(None, now))
        for index, bad in ((0, SECOND), (1, THIRD), (2, UID), (3, "0" * 64), (4, "其他"), (4, ""), (4, "交表\n")):
            args = list(self.route_args)
            args[index] = bad
            with self.assertRaises(HAError):
                await self.bridge.route_repeat(*args)
        previous = self.route_args
        self.item.update(title="交表出門口", rev="5" * 64)
        await self.sync(**self.caps)
        with self.assertRaises(HAError):
            await self.bridge.route_repeat(*previous)
        for bad in (dict(recurring=True, alarm=123), dict(self.item, alarm=None)):
            self.assertIsNone(app.route_token(bad))
        self.assertIsNone(self.bridge.pending)

    async def test_route_admin_service_and_same_entry_required(self):
        await self.route_setup()
        self.entry.runtime_data = self.bridge
        self.entry.state = app.ConfigEntryState.LOADED
        entities = {key: SimpleNamespace(platform=app.DOMAIN, domain="todo", disabled_by=None,
                                        config_entry_id="mac", unique_id=slot)
                    for key, slot in (("todo.repeat", FIRST), ("todo.work", SECOND))}
        self.hass.config_entries.async_get_entry = {"mac": self.entry}.get
        call = SimpleNamespace(data=dict(source="todo.repeat", destination="todo.work", item=self.route_args[2],
                                         repeat_route_token=self.route_args[3], new_title="交表"))
        with patch.object(app.er, "async_get", return_value=SimpleNamespace(async_get=entities.get), create=True), \
             patch.object(app, "async_register_admin_service") as register, \
             patch.object(self.bridge, "route_repeat", new_callable=AsyncMock) as route:
            await app.async_setup(self.hass, {})
            handler, = [c.args[3] for c in register.call_args_list if c.args[1:3] == (app.DOMAIN, "route_repeat")]
            await handler(call)
            route.assert_awaited_once_with(*self.route_args)
            entities["todo.work"].config_entry_id = "other"
            with self.assertRaises(HAError):
                await handler(call)
            route.assert_awaited_once()
            entities["todo.work"].config_entry_id = "mac"
            call.data["delete_completed"] = True
            await handler(call)
            route.assert_awaited_with(*self.route_args, delete_completed=True)

    async def cleanup_setup(self):
        await self.route_setup()
        self.catalog[FIRST] = "Repeat"
        self.entry.options["edit"] = [FIRST, SECOND]
        self.caps["route_cleanup_v1"] = True
        self.assertEqual((await self.sync(**self.caps, lists=self.initial))[0], 200)
        attributes = PilotTodo(self.bridge, FIRST, "R")._attr_extra_state_attributes
        self.assertIs(attributes["mac_reminders_route_cleanup"], True)
        self.assertNotIn("mac_reminders_route_cleanup", PilotTodo(self.bridge, SECOND, "W")._attr_extra_state_attributes)

    async def queue_cleanup(self):
        task = asyncio.create_task(self.bridge.route_repeat(*self.route_args, delete_completed=True))
        await asyncio.sleep(0)
        self.assertIsNotNone(self.bridge.pending)
        return task

    async def test_cleanup_requires_strict_opt_in_and_new_mac(self):
        await self.route_setup()
        self.catalog[FIRST] = "Repeat"
        self.entry.options["edit"] = [FIRST, SECOND]
        await self.sync(**self.caps)
        for bad in (True, "true", 1, None):
            with self.assertRaises(HAError):
                await self.bridge.route_repeat(*self.route_args, delete_completed=bad)
            self.assertIsNone(self.bridge.pending)
        await self.cleanup_setup()
        for bad in ("true", 1, None, []):
            with self.assertRaises(HAError):
                await self.bridge.route_repeat(*self.route_args, delete_completed=bad)
        self.assertEqual((await self.sync(route_cleanup_v1=1))[0], 400)
        self.assertEqual((await self.active_page(self.active_rows(50), **self.caps))[0], 200)
        self.caps.pop("route_cleanup_v1")
        self.assertEqual((await self.active_page([self.item], offset=50, last=True, **self.caps))[0], 400)

    async def test_cleanup_cancels_on_permission_name_or_capability_change(self):
        for change in ("edit", "capability", "rename", "attributes", "session"):
            with self.subTest(change=change):
                await self.cleanup_setup()
                task = await self.queue_cleanup()
                if change == "edit": self.entry.options["edit"] = [SECOND]
                if change == "capability": self.caps.pop("route_cleanup_v1")
                if change == "rename": self.catalog[FIRST] = "Work"
                if change == "attributes": self.entry.options["attribute_lists"] = []
                if change == "session": self.caps["sid"] = "8" * 32
                reply = (await self.sync(**self.caps))[1]
                self.assertNotIn("route_repeat_cleanup_command", reply)
                self.assertNotIn("route_repeat_command", reply)
                self.assertIsNone(reply["repeat_command"])
                with self.assertRaises(HAError): await task

    async def test_cleanup_requires_exact_proof_and_unique_copy_no_replay(self):
        for case in ("deleted", "partial", "duplicate", "missing_next", "old_id", "unconfirmed", "still_active"):
            with self.subTest(case=case):
                await self.cleanup_setup()
                proof = "9" * 64
                if case == "old_id": self.initial[FIRST].append(dict(self.item, uid=proof, title="Other"))
                task = await self.queue_cleanup()
                reply = (await self.sync(**self.caps, lists=self.initial))[1]
                self.assertNotIn("route_repeat_command", reply)
                self.assertIsNone(reply["repeat_command"])
                cmd = reply["route_repeat_cleanup_command"]
                self.assertIs(cmd["delete_completed"], True)
                self.assertNotIn("route_repeat_cleanup_command", (await self.sync(**self.caps))[1])
                ack = dict(id=cmd["id"], saved=True, completed_uid=proof, copied_uid=self.copy["uid"])
                if case != "partial": ack["deleted_uid"] = proof
                if case == "unconfirmed": ack = dict(id=cmd["id"], saved=False)
                state = {FIRST: [] if case == "missing_next" else [self.after], SECOND: [self.copy]}
                if case == "duplicate": state[SECOND].append(dict(self.copy, uid="8" * 64))
                if case == "still_active": state[FIRST].append(dict(self.item, uid=proof))
                await self.sync(**self.caps, lists=state, ack=dict(ack, id="e" * 32))
                self.assertFalse(task.done())
                self.assertEqual((await self.sync(**self.caps, lists=state, ack=ack))[0], 200)
                if case == "deleted": await task
                elif case == "partial":
                    with self.assertRaisesRegex(HAError, "REPEAT_ROUTED_CLEANUP_UNCONFIRMED"): await task
                else:
                    with self.assertRaisesRegex(HAError, "Repeat not confirmed"): await task
                self.assertIsNone(self.bridge.pending)
                self.assertNotIn("route_repeat_cleanup_command", (await self.sync(**self.caps, lists=state, ack=ack))[1])

    async def test_cleanup_rejects_invalid_ack_and_unsolicited_deletion(self):
        await self.cleanup_setup()
        task = await self.queue_route()
        reply = (await self.sync(**self.caps))[1]
        cmd = reply["route_repeat_command"]
        self.assertNotIn("delete_completed", cmd)
        ack = dict(id=cmd["id"], saved=True, completed_uid="9" * 64, copied_uid=self.copy["uid"], deleted_uid="9" * 64)
        for invalid in (dict(ack, deleted_uid="8" * 64), dict(ack, deleted_uid=True),
                        dict(id=cmd["id"], saved=True, deleted_uid=None)):
            self.assertEqual((await self.sync(**self.caps, ack=invalid))[0], 400)
        await self.sync(**self.caps, lists={FIRST: [self.after], SECOND: [self.copy]}, ack=ack)
        with self.assertRaises(HAError): await task

    async def test_route_invalid_ack_or_capability_and_page_changes(self):
        await self.route_setup()
        ack = dict(id="1" * 32, saved=True, copied_uid=self.copy["uid"])
        for invalid in (ack, dict(ack, completed_uid=ack["copied_uid"]), dict(ack, completed_uid=UID, moved_uid=UID)):
            self.assertEqual((await self.sync(**self.caps, ack=invalid))[0], 400)
        self.assertEqual((await self.sync(route_repeat_v1=1))[0], 400)
        self.assertEqual((await self.active_page(self.active_rows(50), **self.caps))[0], 200)
        self.caps.pop("route_repeat_v1")
        self.assertEqual((await self.active_page([self.item], offset=50, last=True, **self.caps))[0], 400)
        await self.sync(**self.caps)
        self.assertNotIn("repeat_route_token", PilotTodo(self.bridge, FIRST, "R")._attr_extra_state_attributes["all_todos"][0])
        with self.assertRaises(HAError):
            await self.bridge.route_repeat(*self.route_args)

    async def extended_setup(self, days=2):
        self.item.pop("route_rule", None)
        self.item.pop("route_next_ms", None)
        await self.cleanup_setup()
        due = datetime.fromisoformat(self.item['due'])
        alarm = int(due.timestamp()) * 1000
        self.item.pop('repeat_next_ms')
        self.item.update(alarm=alarm, route_next_ms=alarm + days * 86_400_000, route_rule='a' * 64)
        self.copy.update(alarm=alarm)
        self.after = dict(self.item, due=(due + timedelta(days=days)).isoformat(), rev='4' * 64,
                          alarm=self.item['route_next_ms'], route_next_ms=self.item['route_next_ms'] + 3 * 86_400_000)
        self.assertEqual((await self.sync(**self.caps, lists=self.initial))[0], 200)
        entity = PilotTodo(self.bridge, FIRST, 'Repeat')
        public = entity._attr_extra_state_attributes['all_todos'][0]
        self.assertNotIn('route_rule', public)
        self.assertNotEqual(public['todo_id'], UID)
        self.route_args = (FIRST, SECOND, public['todo_id'], public['repeat_route_token'], '交表')
        return entity

    async def confirmed_recheck(self, *, cleanup=True, extended=False, failure=None):
        """Route via the encrypted test webhook, intercept only the three delayed callbacks."""
        if extended:
            await self.extended_setup(days=14)
        else:
            await self.cleanup_setup()
        task = await (self.queue_cleanup() if cleanup else self.queue_route())
        key = "route_repeat_cleanup_command" if cleanup else "route_repeat_command"
        reply = (await self.sync(**self.caps, lists=self.initial))[1]
        cmd = reply[key]
        ack = dict(id=cmd["id"], saved=True, copied_uid=self.copy["uid"], completed_uid="9" * 64)
        if cleanup and failure != "cleanup":
            ack["deleted_uid"] = ack["completed_uid"]
        self.confirmed = {FIRST: [self.after], SECOND: [self.copy]}
        rows = self.initial if failure == "route" else self.confirmed
        with patch.object(asyncio.get_running_loop(), "call_later", side_effect=lambda *_: Mock()) as later:
            status, payload = await self.sync(**self.caps, ack=ack, lists=rows)
        self.assertEqual(status, 200)
        self.assertNotIn(key, payload)
        if failure:
            with self.assertRaises(HAError):
                await task
            later.assert_not_called()
            self.assertFalse(self.bridge.route_checks._timers)
            return
        await task
        self.assertEqual([c.args[0] for c in later.call_args_list], [15, 60, 180])
        self.checks = {c.args[0]: c.args[1:] for c in later.call_args_list}
        self.assertEqual(len(self.bridge.route_checks._timers), 3)
        self.assertIsNone(self.bridge.pending)
        name, event = self.events[-1]
        self.assertEqual(name, "mac_reminders_bridge_repeat_check")
        self.assertEqual(event["status"], "REPEAT_RECHECK_SCHEDULED")
        self.assertRegex(event["ref"], r"^[a-f0-9]{12}$")
        self.ref = event["ref"]

    def check_delay(self, delay, status, **details):
        fn, *args = self.checks[delay]
        before = deepcopy(self.bridge.lists)
        count = len(self.events)
        fn(*args)
        fn(*args)  # Duplicate callbacks must not cause duplicate events or writes.
        self.assertEqual(len(self.events), count + 1)
        self.assertEqual(self.events[-1], ("mac_reminders_bridge_repeat_check", {
            "version": 1, "ref": self.ref, "delay_s": delay, "status": status, **details}))
        self.assertEqual(before, self.bridge.lists)
        self.assertIsNone(self.bridge.pending)

    async def test_route_check_normal_and_completed_copy_without_destination_attributes(self):
        await self.confirmed_recheck(cleanup=False)
        self.assertTrue(PilotTodo(self.bridge, FIRST, "R")._attr_extra_state_attributes["mac_reminders_route_recheck"])
        self.assertNotIn("all_todos", PilotTodo(self.bridge, SECOND, "W")._attr_extra_state_attributes)
        await self.sync(**self.caps, lists=self.confirmed)
        self.check_delay(15, "REPEAT_RECHECK_OK", series="next_ok", copy="active")
        await self.sync(**self.caps, lists={FIRST: [self.after], SECOND: []})
        await self.post_history([self.history_row("e"*64, title=self.copy["title"])], slot=SECOND)
        self.check_delay(60, "REPEAT_RECHECK_REQUIRED", series="next_ok", copy="not_active")
        await self.post_history([self.history_row(self.copy["uid"], completed_ms=self.counter)], slot=SECOND)
        self.check_delay(180, "REPEAT_RECHECK_COMPLETED", series="next_ok", copy="completed")
        self.assertFalse(self.bridge.route_checks._timers)

    async def test_route_check_same_occurrence_returned_and_missing_copy_after_success(self):
        await self.confirmed_recheck(extended=True)
        await self.sync(**self.caps, lists=self.confirmed)
        self.check_delay(15, "REPEAT_RECHECK_OK", series="next_ok", copy="active")
        # An edit to the rule and suffix does not change the series identity or original due instant.
        old = dict(self.item, title="改名出門口", rev="8"*64, route_rule="b"*64,
                   route_next_ms=self.item["alarm"] + 90 * 86_400_000)
        state = {FIRST: [old], SECOND: []}
        await self.sync(**self.caps, lists=state)
        self.check_delay(60, "REPEAT_RECHECK_REQUIRED", series="original_returned", copy="not_active")
        # Even a lookalike with the same title/due in both lists cannot satisfy the receipt.
        state = {FIRST: [dict(self.after, uid="1"*64)], SECOND: [dict(self.copy, uid="2"*64)]}
        await self.sync(**self.caps, lists=state)
        self.check_delay(180, "REPEAT_RECHECK_REQUIRED", series="not_active", copy="not_active")
        code, response = await self.sync(**self.caps, lists=state)
        self.assertEqual(code, 200)
        self.assertFalse(any(v for k, v in response.items() if k.endswith("command")))

    async def test_route_check_fields_revisions_and_recovery_are_read_only(self):
        await self.confirmed_recheck(extended=True)
        await self.sync(**self.caps, lists={FIRST: [dict(self.after, route_rule="9"*64)],
                                           SECOND: [dict(self.copy, title="private")]})
        self.check_delay(15, "REPEAT_RECHECK_REQUIRED", series="next_changed", copy="changed")
        await self.sync(**self.caps, lists={FIRST: [dict(self.after, rev="9"*64)],
                                           SECOND: [dict(self.copy, rev="8"*64)]})
        self.check_delay(60, "REPEAT_RECHECK_REQUIRED", series="version_changed", copy="version_changed")
        await self.sync(**self.caps, lists=self.confirmed)
        self.check_delay(180, "REPEAT_RECHECK_OK", series="next_ok", copy="active")

    async def test_route_check_never_reuses_ack_stale_or_incomplete_snapshot(self):
        await self.confirmed_recheck()
        self.check_delay(15, "REPEAT_RECHECK_UNAVAILABLE", reason="no_new_snapshot")
        await self.sync(**self.caps, lists=self.confirmed)
        self.bridge.items_at -= 11
        self.check_delay(60, "REPEAT_RECHECK_UNAVAILABLE", reason="stale_snapshot")
        await self.sync(**self.caps, lists=self.confirmed)
        self.assertEqual((await self.active_page(self.active_rows(50), **self.caps))[0], 200)
        self.check_delay(180, "REPEAT_RECHECK_UNAVAILABLE", reason="stale_snapshot")

    async def test_route_check_scope_changes_and_unload(self):
        await self.confirmed_recheck()
        await self.sync(**self.caps, lists=self.confirmed)
        self.entry.options["attribute_lists"] = []
        self.check_delay(15, "REPEAT_RECHECK_UNAVAILABLE", reason="scope_changed")
        self.entry.options["attribute_lists"] = [FIRST]
        await self.sync(**self.caps, sid="0"*32, lists=self.confirmed)
        self.check_delay(60, "REPEAT_RECHECK_UNAVAILABLE", reason="scope_changed")
        last = self.bridge.route_checks._timers[self.ref, 180]
        self.bridge.route_checks.stop()
        last.cancel.assert_called_once()
        fn, *args = self.checks[180]
        count = len(self.events)
        fn(*args)
        self.assertEqual(len(self.events), count)
        self.assertFalse(self.bridge.route_checks._timers)

    async def test_route_check_unconfirmed_writes_never_schedule(self):
        for failure in ("route", "cleanup"):
            await self.confirmed_recheck(failure=failure)
        self.assertNotIn("mac_reminders_bridge_repeat_check", [name for name, _ in self.events])

    async def test_route_check_independent_overlapping_receipts(self):
        await self.confirmed_recheck()
        timers = self.bridge.route_checks
        first = self.ref
        other = dict(self.copy, uid="5"*64)
        timers.schedule({"slot": FIRST, "destination": SECOND}, self.item, self.after, other, self.bridge.last)
        self.assertEqual(len(timers._timers), 6)
        self.assertNotEqual(first, self.events[-1][1]["ref"])
        await self.sync(**self.caps, lists=self.confirmed)
        self.check_delay(15, "REPEAT_RECHECK_OK", series="next_ok", copy="active")
        self.assertEqual(len(timers._timers), 5)
        timers.stop()

    async def test_route_check_event_delivery_failure_is_not_a_route_failure(self):
        await self.cleanup_setup()
        task = await self.queue_cleanup()
        cmd = (await self.sync(**self.caps))[1]["route_repeat_cleanup_command"]
        ack = dict(id=cmd["id"], saved=True, completed_uid="9"*64, copied_uid=self.copy["uid"], deleted_uid="9"*64)
        state = {FIRST: [self.after], SECOND: [self.copy]}

        def fail_check_event(name, _data):
            if name == "mac_reminders_bridge_repeat_check":
                raise RuntimeError("private")

        self.hass.bus.async_fire = fail_check_event
        with self.assertLogs(app.__name__ + ".route_checks", level="WARNING") as output:
            code, _ = await self.sync(**self.caps, lists=state, ack=ack)
        self.assertNotIn("private", repr(output.output))
        self.assertEqual(code, 200)
        await task
        self.assertEqual(len(self.bridge.route_checks._timers), 3)
        self.assertIsNone(self.bridge.pending)
        self.bridge.route_checks.stop()

    async def test_route_check_missing_destination_and_policy_are_not_missing_items(self):
        await self.confirmed_recheck()
        await self.sync(**self.caps, catalog={FIRST: "Repeat"}, lists={FIRST: [self.after]})
        self.check_delay(15, "REPEAT_RECHECK_UNAVAILABLE", reason="stale_snapshot")
        await self.sync(**self.caps, lists=self.confirmed)
        self.bridge.online = False
        self.check_delay(60, "REPEAT_RECHECK_UNAVAILABLE", reason="stale_snapshot")
        self.entry.options["policy"] = "new"
        self.check_delay(180, "REPEAT_RECHECK_UNAVAILABLE", reason="scope_changed")

    async def test_extended_route_verified_cleanup_and_no_replay(self):
        for days in (2, 3, 7, 31, 59, 181, 365, 1461):
            with self.subTest(days=days):
                await self.extended_setup(days)
                task = await self.queue_cleanup()
                reply = (await self.sync(**self.caps))[1]
                cmd = reply['route_repeat_cleanup_command']
                self.assertEqual(cmd['next_ms'], self.item['route_next_ms'])
                self.assertIsNone(reply['repeat_command'])
                proof = '9' * 64
                ack = dict(id=cmd['id'], saved=True, completed_uid=proof, deleted_uid=proof, copied_uid=self.copy['uid'])
                state = {FIRST: [self.after], SECOND: [self.copy]}
                await self.sync(**self.caps, lists=state, ack=ack)
                await task
                with self.assertRaises(HAError): await self.bridge.route_repeat(*self.route_args, delete_completed=True)

    async def test_extended_route_rejects_changed_rule_or_wrong_next(self):
        for case in ('rule', 'wrong_day', 'downgrade'):
            with self.subTest(case=case):
                await self.extended_setup()
                task = await self.queue_route()
                cmd = (await self.sync(**self.caps))[1]['route_repeat_command']
                ack = dict(id=cmd['id'], saved=True, completed_uid='9' * 64, copied_uid=self.copy['uid'])
                if case == 'rule': self.after.update(route_rule='b' * 64)
                if case == 'wrong_day':
                    self.after['alarm'] += 86_400_000
                    self.after['due'] = (datetime.fromisoformat(self.after['due']) + timedelta(days=1)).isoformat()
                if case == 'downgrade':
                    self.after['repeat_next_ms'] = self.after.pop('route_next_ms')
                    self.after.pop('route_rule')
                state = {FIRST: [self.after], SECOND: [self.copy]}
                self.assertEqual((await self.sync(**self.caps, lists=state, ack=ack))[0], 200)
                with self.assertRaisesRegex(HAError, 'Repeat not confirmed'): await task

    async def test_extended_route_stays_separate_from_manual_completion(self):
        entity = await self.extended_setup()
        with self.assertRaisesRegex(HAError, 'daily'):
            await entity.async_update_todo_item(replace(entity._attr_todo_items[0], status=Status.COMPLETED))
        self.assertIsNone(self.bridge.pending)
        self.caps.pop('route_repeat_v1')
        await self.sync(**self.caps)
        entity._refresh()
        self.assertNotIn('repeat_route_token', entity._attr_extra_state_attributes['all_todos'][0])

    async def test_extended_route_rejects_invalid_metadata(self):
        await self.extended_setup()
        for changes in (dict(route_rule=None), dict(route_rule='bad'), dict(route_next_ms=True),
                        dict(route_next_ms=self.item['alarm']), dict(alarm=self.item['alarm']-1000),
                        dict(repeat_next_ms=self.item['route_next_ms']), dict(recurring=False), dict(done=True),
                        dict(due='2026-12-16'), dict(alarm=None)):
            self.assertEqual((await self.sync(**self.caps, lists={FIRST: [dict(self.item, **changes)]}))[0], 400)
        for key in ('route_rule','route_next_ms'):
            bad = self.item.copy()
            bad.pop(key)
            self.assertEqual((await self.sync(**self.caps, lists={FIRST: [bad]}))[0], 400)

    async def test_daily_completion_uses_occurrence_uid_and_dedicated_verified_ack(self):
        self.item = self.daily_item()
        await self.start_history()
        entity = PilotTodo(self.bridge, FIRST, "Test")
        displayed = replace(entity._attr_todo_items[0], status=Status.COMPLETED)
        self.assertNotEqual(displayed.uid, UID)
        request = asyncio.create_task(entity.async_update_todo_item(displayed))
        await asyncio.sleep(0)
        reply = (await self.sync(history_v1=True))[1]
        cmd = reply["repeat_command"]
        self.assertEqual((cmd["uid"], cmd["rev"], cmd["next_ms"]), (UID, self.item["rev"], self.item["repeat_next_ms"]))
        self.assertIsNone(reply["command"])
        self.assertIsNone((await self.sync(history_v1=True))[1]["repeat_command"])
        ack = {"id": cmd["id"], "saved": True, "completed_uid": "9" * 64}
        await self.catalog_only(history_v1=True, policy="test-policy", ack=ack)
        self.assertFalse(request.done())
        next_row = {**self.item, "due": "2026-12-12T14:00:00+08:00", "rev": "5" * 64,
                    "repeat_next_ms": self.item["repeat_next_ms"] + 86_400_000}
        await self.sync(history_v1=True, lists={FIRST: [next_row], SECOND: []}, ack=ack)
        await request
        entity._refresh()
        next_item = entity._attr_todo_items[0]
        self.assertEqual(next_item.status, Status.NEEDS_ACTION)
        self.assertNotEqual(next_item.uid, displayed.uid)
        for stale in (displayed, replace(displayed, uid=UID)):
            with self.assertRaises(HAError):
                await entity.async_update_todo_item(stale)
        self.assertIsNone(self.bridge.pending)

    async def test_daily_completion_accepts_successive_clicks_on_far_future_occurrences(self):
        first_due = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=370)

        def occurrence(days, revision):
            due = first_due + timedelta(days=days)
            return {**self.item, "recurring": True, "rev": revision * 64, "due": due.isoformat(),
                    "repeat_next_ms": int((due + timedelta(days=1)).timestamp()) * 1000}

        self.item = occurrence(0, "1")
        await self.start_history()
        entity = PilotTodo(self.bridge, FIRST, "Test")
        displayed = set()
        command_ids = set()
        for i in range(2):
            click = replace(entity._attr_todo_items[0], status=Status.COMPLETED)
            self.assertNotIn(click.uid, displayed)
            displayed.add(click.uid)
            request = asyncio.create_task(entity.async_update_todo_item(click))
            await asyncio.sleep(0)
            reply = (await self.sync(history_v1=True))[1]
            self.assertIsNone(reply["command"])
            cmd = reply["repeat_command"]
            self.assertEqual((cmd["uid"], cmd["rev"], cmd["next_ms"]),
                             (UID, self.item["rev"], self.item["repeat_next_ms"]))
            self.assertNotIn(cmd["id"], command_ids)
            command_ids.add(cmd["id"])
            self.item = occurrence(i + 1, str(i + 2))
            await self.sync(history_v1=True,
                            ack={"id": cmd["id"], "saved": True, "completed_uid": str(i + 6) * 64})
            await request
            entity._refresh()
            self.assertEqual(entity._attr_todo_items[0].status, Status.NEEDS_ACTION)
            self.assertEqual(entity._attr_todo_items[0].due, first_due + timedelta(days=i + 1))
            with self.assertRaises(HAError):
                await entity.async_update_todo_item(click)  # replay of previous click, not a new click
        self.assertIsNone(self.bridge.pending)

    async def test_daily_completion_fails_closed_on_missing_capability_stale_revision_or_bad_confirmation(self):
        for case in ("old_mac", "revoked", "new_session", "stale", "expired", "no_proof", "old_uid", "active_proof",
                     "save_failed", "no_next", "wrong_next", "unconfirmed_rule"):
            with self.subTest(case=case):
                self.item = self.daily_item()
                await self.start_history()
                entity = PilotTodo(self.bridge, FIRST, "Test")
                request = asyncio.create_task(entity.async_update_todo_item(replace(entity._attr_todo_items[0], status=Status.COMPLETED)))
                await asyncio.sleep(0)
                if case in ("old_mac", "stale", "revoked", "new_session", "expired"):
                    candidate = dict(self.item)
                    if case == "old_mac":
                        candidate.pop("repeat_next_ms")
                    elif case == "stale":
                        candidate["rev"] = "5" * 64
                    elif case == "revoked":
                        self.entry.options["write"] = []
                    scope = {"sid": "3" * 32} if case == "new_session" else {}
                    if case == "expired":
                        self.bridge.pending["command"]["expires"] = app.now_ms() - 1
                    reply = (await self.sync(history_v1=True, lists={FIRST: [candidate], SECOND: []}, **scope))[1]
                    self.assertIsNone(reply["repeat_command"])
                    self.assertIsNone(reply["command"])
                else:
                    cmd = (await self.sync(history_v1=True))[1]["repeat_command"]
                    ack = {"id": cmd["id"], "saved": case != "save_failed"}
                    if case not in ("no_proof", "save_failed"):
                        ack["completed_uid"] = UID if case == "old_uid" else "9" * 64
                    day = "13" if case == "wrong_next" else "12"
                    candidate = {**self.item, "rev": "5" * 64, "due": f"2026-12-{day}T06:00:00Z",
                                 "repeat_next_ms": self.item["repeat_next_ms"] + 2 * 86_400_000}
                    if case == "unconfirmed_rule":
                        candidate.pop("repeat_next_ms")
                    active = [] if case == "no_next" else [candidate]
                    if case == "active_proof":
                        active.append({**self.item, "uid": ack["completed_uid"]})
                    await self.sync(history_v1=True, lists={FIRST: active, SECOND: []}, ack=ack)
                with self.assertRaises(HAError):
                    await request
                self.assertIsNone(self.bridge.pending)

    async def test_daily_metadata_validation_and_recurring_edits_still_blocked(self):
        self.item = self.daily_item()
        await self.start_history()
        for patch in ({"recurring": False}, {"done": True}, {"due": "2026-12-11"}, {"due": None},
                      {"repeat_next_ms": None}, {"repeat_next_ms": 1}, {"repeat_next_ms": self.item["repeat_next_ms"] + 1}):
            row = {**self.item, **patch}
            self.assertEqual((await self.sync(history_v1=True, lists={FIRST: [row], SECOND: []}))[0], 400)
        entity = PilotTodo(self.bridge, FIRST, "Test")
        item = entity._attr_todo_items[0]
        with self.assertRaises(HAError):
            await entity.async_update_todo_item(replace(item, summary="Different"))
        with self.assertRaises(HAError):
            await self.bridge.complete(FIRST, UID)  # never fall back to the legacy path
        self.assertIsNone(self.bridge.pending)

    async def test_reopen_uses_current_history_and_needs_save_ack_and_active_item(self):
        for case in ("confirmed", "no_active", "save_failed", "revoked"):
            with self.subTest(case=case):
                await self.start_history(lists={FIRST: [], SECOND: []})
                row = self.history_row()
                await self.post_history([row])
                request = asyncio.create_task(self.bridge.reopen(FIRST, UID, row["rev"]))
                await asyncio.sleep(0)
                _, reply = await self.sync(history_v1=True, lists={FIRST: [], SECOND: []})
                cmd = reply["reopen_command"]
                self.assertIsNone(reply["command"])
                self.assertEqual((cmd["uid"], cmd["rev"], cmd["completed_ms"]), (UID, row["rev"], row["completed_ms"]))
                self.assertFalse(request.done())
                if case == "revoked":
                    self.entry.options["write"] = []
                ack = {"id": cmd["id"], "saved": case != "save_failed"}
                active = [self.item] if case != "no_active" else []
                await self.sync(history_v1=True, ack=ack, lists={FIRST: active, SECOND: []})
                if case == "confirmed":
                    await request
                    self.assertEqual(self.bridge.history_view(FIRST)["items"], [])
                else:
                    with self.assertRaises(HAError):
                        await request

    async def test_reopen_refuses_wrong_revision_recurring_read_only_or_full_list(self):
        await self.start_history(lists={FIRST: [], SECOND: []})
        row = self.history_row()
        await self.post_history([row])
        with self.assertRaises(HAError):
            await self.bridge.reopen(FIRST, UID, "3" * 64)
        with patch.dict(self.entry.options, write=[]):
            with self.assertRaises(HAError):
                await self.bridge.reopen(FIRST, UID, row["rev"])
        await self.post_history([{**row, "recurring": True}])
        with self.assertRaises(HAError):
            await self.bridge.reopen(FIRST, UID, row["rev"])
        await self.post_history([row])
        await self.sync(history_v1=True, lists={FIRST: [dict(self.item, uid=f"{i:064x}") for i in range(100)], SECOND: []})
        with self.assertRaises(HAError):
            await self.bridge.reopen(FIRST, UID, row["rev"])
        self.assertIsNone(self.bridge.pending)

    async def test_attribute_options_live_and_independent_per_list(self):
        self.setup_ready()
        flow = self.list_options_flow()
        flow.async_show_menu = lambda **kw: kw
        self.assertIn("attributes", (await flow.async_step_init())["menu_options"])
        opt = app.OPT_ATTRIBUTE_LISTS
        self.entry.options.update({app.OPT_SHOW_NATIVE_HISTORY: True, "future_key": "retained"})
        original = deepcopy(self.entry.options)
        form = await flow.async_step_attributes()  # Also works with the Mac offline.
        field = form["data_schema"][(opt, "[]")]
        self.assertEqual({c["value"] for c in field["options"]}, {FIRST, SECOND})
        self.assertTrue(field["multiple"])
        self.assertEqual(field["mode"], "list")
        self.assertEqual(self.entry.options, original)
        self.entry.async_on_unload = Mock()
        self.entry.add_update_listener = Mock()
        self.hass.config_entries.async_schedule_reload = Mock()
        await app._async_setup_editor_options(self.hass, self.entry)
        listener = self.entry.add_update_listener.call_args.args[0]
        await self.sync()
        first, second = PilotTodo(self.bridge, FIRST, "First"), PilotTodo(self.bridge, SECOND, "Second")
        self.assertNotIn("all_todos", first._attr_extra_state_attributes)
        self.assertIn("all_todos", PilotTodo._unrecorded_attributes)
        with patch.object(app, "async_dispatcher_send") as dispatch:
            self.entry.options = await flow.async_step_attributes({opt: [FIRST, FIRST]})
            self.assertEqual(self.entry.options, {**original, opt: [FIRST]})
            self.assertIn((opt, repr([FIRST])), (await flow.async_step_attributes())["data_schema"])
            await listener(self.hass, self.entry)
            await listener(self.hass, self.entry)
            dispatch.assert_called_once_with(self.hass, app.SIGNAL)
            first._refresh()
            second._refresh()
            self.assertEqual(first._attr_extra_state_attributes["all_todos"][0]["todo_id"], UID)
            self.assertNotIn("all_todos", second._attr_extra_state_attributes)
            self.entry.options = await flow.async_step_attributes({opt: [SECOND]})
            await listener(self.hass, self.entry)
            first._refresh()
            second._refresh()
            self.assertNotIn("all_todos", first._attr_extra_state_attributes)
            self.assertEqual(second._attr_extra_state_attributes["all_todos"], [])
            self.assertEqual(second._attr_supported_features, 0)  # No write grant.
            self.assertEqual((await flow.async_step_attributes({opt: []}))[opt], [])
            self.entry.options = await flow.async_step_attributes({})  # Optional field cleared.
            await listener(self.hass, self.entry)
            second._refresh()
            self.assertNotIn("all_todos", second._attr_extra_state_attributes)
            self.assertEqual(dispatch.call_count, 3)
        self.hass.config_entries.async_schedule_reload.assert_not_called()
        self.assertIsNone(self.bridge.pending)

    async def test_attribute_options_reject_unsynced_ids_and_forget_removed_lists(self):
        self.setup_ready()
        await self.sync()
        flow = self.list_options_flow()
        opt = app.OPT_ATTRIBUTE_LISTS
        for malformed in (FIRST, None, [FIRST, {}]):
            with patch.dict(self.entry.options, {opt: malformed}):
                entity = PilotTodo(self.bridge, FIRST, "First")
                self.assertNotIn("all_todos", entity._attr_extra_state_attributes)
        for invalid in ([THIRD], [FIRST, THIRD], FIRST, [None], None):
            with self.subTest(invalid=invalid):
                self.assertEqual((await flow.async_step_attributes({opt: invalid}))["errors"],
                                 {"base": "invalid_attribute_lists"})
        self.entry.options = await flow.async_step_attributes({opt: [FIRST, SECOND]})
        self.entry.options = await flow.async_step_lists({"selected": [SECOND, THIRD]})
        self.assertEqual(self.bridge.attribute_lists, {SECOND})
        self.assertNotIn("all_todos", PilotTodo(self.bridge, FIRST, "Removed")._attr_extra_state_attributes)
        self.entry.options = await flow.async_step_lists({"selected": [FIRST, SECOND]})
        self.assertEqual(self.bridge.attribute_lists, {SECOND})
        self.entry.options = await flow.async_step_lists({"selected": []})
        self.assertFalse(self.bridge.attribute_lists)
        self.assertEqual((await flow.async_step_attributes())["reason"], "no_synced_lists")

    def public_rows(self, slot=FIRST):
        return PilotTodo(self.bridge, slot, "Test")._attr_extra_state_attributes.get("all_todos")

    async def test_diagnostics_weekly_interval_and_legacy_fallback(self):
        await self.extended_setup()
        previous = self.public_rows()[0]
        self.assertNotIn("repeat_route_supported", previous)
        week = dict(frequency="weekly", interval=1, days=["monday", "wednesday", "friday"])
        for raw in (week, dict(frequency="monthly", interval=6, days=[]), dict(frequency="yearly", interval=1, days=[])):
            row = dict(self.item, repeat_diagnostics=raw)
            with patch.object(app, "async_dispatcher_send") as dispatch:
                status, reply = await self.sync(**self.caps, lists={FIRST: [row], SECOND: []})
                self.assertEqual(status, 200)
                self.assertEqual(reply["diagnostic_indices_v1"], [0])
                dispatch.assert_called_once_with(self.hass, app.SIGNAL)
            self.assertEqual(self.public_rows()[0], dict(previous, repeat_frequency=raw["frequency"],
                repeat_interval=raw["interval"], repeat_days=raw["days"], repeat_route_supported=True,
                repeat_route_reason=None))
            self.assertEqual(self.bridge.lists[FIRST][UID], self.item)
        await self.sync(**self.caps)  # Older Mac has no optional metadata.
        self.assertEqual(self.public_rows(), [previous])
        self.assertEqual(self.bridge.repeat_diagnostics, {})

    async def test_diagnostics_opt_in_per_list_and_no_capability(self):
        await self.route_setup()
        data = dict(frequency="daily", interval=1, days=[], notes="private", repeat_route_token="spoof")
        row = dict(self.item, repeat_diagnostics=data)
        lists = {FIRST: [row], SECOND: [dict(row, uid="3" * 64)]}
        self.entry.options[app.OPT_ATTRIBUTE_LISTS] = [FIRST, THIRD]
        reply = (await self.sync(**self.caps, lists=lists))[1]
        self.assertEqual(reply["diagnostic_indices_v1"], [0])
        self.assertIsNone(self.public_rows(SECOND))
        self.assertEqual(set(self.bridge.repeat_diagnostics), {(FIRST, UID)})
        public = self.public_rows()[0]
        self.assertIs(public["repeat_route_supported"], True)  # Single early daily alarm.
        self.assertNotIn("private", json.dumps(public))
        self.assertEqual(public["repeat_route_token"], self.route_args[3])
        self.entry.options[app.OPT_ATTRIBUTE_LISTS] = []
        reply = (await self.sync(**self.caps, lists=lists))[1]
        self.assertNotIn("diagnostic_indices_v1", reply)
        self.assertIsNone(self.public_rows())
        self.assertEqual(self.bridge.repeat_diagnostics, {})
        self.entry.options[app.OPT_ATTRIBUTE_LISTS] = [FIRST]
        await self.sync(lists=lists)
        self.assertNotIn("repeat_frequency", self.public_rows()[0])
        self.assertNotIn("repeat_route_token", self.public_rows()[0])

    async def test_diagnostic_indices_follow_selection_and_fit_mac_reply_with_full_edit(self):
        self.setup_ready()
        slots = [f"{i:064x}" for i in reversed(range(10))]
        self.catalog = {k: "Test" for k in slots}
        self.entry.options.update(names=self.catalog, edit=slots, attribute_lists=[slots[0], slots[4]], policy="0" * 32)
        data = dict(policy="0" * 32, edit_v1=True, route_repeat_v1=True, history_v1=True, active_paging_v1=True,
                    lists={slot: [self.item] if slot == slots[0] else [] for slot in slots})
        reply = (await self.sync(**data))[1]
        self.assertEqual([reply["selection"][i] for i in reply["diagnostic_indices_v1"]], [slots[4], slots[0]])
        self.entry.options[app.OPT_ATTRIBUTE_LISTS] = slots
        # JSON control escapes are larger than four-byte Unicode scalars.
        changes = {"title": "\x01" * 179 + "a", "due": "2030-03-09T12:00:00Z"}
        task = asyncio.create_task(self.bridge.edit(slots[0], UID, changes))
        await asyncio.sleep(0)
        reply = (await self.sync(**data))[1]
        cmd = reply["edit_command"]
        self.assertEqual(cmd["changes"], changes)
        self.assertEqual(reply["diagnostic_indices_v1"], list(range(10)))
        self.assertLessEqual(len(seal(KEY, app.RESPONSE, dict(reply, active_page_accepted=True))), 4096)
        await self.sync(**data, ack=dict(id=cmd["id"], saved=False))
        with self.assertRaises(HAError):
            await task

    async def test_diagnostics_blockers_do_not_create_tokens(self):
        await self.route_setup()
        reasons = ["NO_DUE_DATE", "NO_DUE_TIME", "NO_ALARM", "MULTIPLE_ALARMS", "LOCATION_ALARM",
                   "RELATIVE_ALARM", "EARLY_ALARM", "LATE_ALARM", "UNSUPPORTED_ALARM", "RECURRENCE_END",
                   "TITLE_TOO_LONG", "UNSUPPORTED_RULE", "NON_RECURRING"]
        rows = self.active_rows(len(reasons))
        for row, reason in zip(rows, reasons):
            row.pop("repeat_next_ms")
            row["recurring"] = reason != "NON_RECURRING"
            raw = dict(days=[], reason=reason)
            if reason not in ("NON_RECURRING", "UNSUPPORTED_RULE"):
                raw.update(frequency="weekly", interval=1, days=["monday"])
            row["repeat_diagnostics"] = raw
        self.assertEqual((await self.sync(**self.caps, lists={FIRST: rows, SECOND: []}))[0], 200)
        public = self.public_rows()
        self.assertEqual([r["repeat_route_reason"] for r in public], reasons)
        self.assertTrue(all(r["repeat_route_supported"] is False and "repeat_route_token" not in r for r in public))
        self.assertIsNone(public[-1]["repeat_frequency"])
        self.assertIsNone(public[-1]["repeat_interval"])
        self.assertEqual(public[-1]["repeat_days"], [])
        self.assertIsNone(self.bridge.pending)

    async def test_malformed_diagnostics_cannot_grant_support_or_stop_sync(self):
        await self.route_setup()
        expected = self.public_rows()[0]
        ok = dict(frequency="daily", interval=1, days=[])
        for invalid in (None, [], {}, dict(ok, interval=True), dict(ok, interval=-1), dict(ok, days=[{}]),
                        dict(ok, reason=[]), dict(ok, reason="private"), dict(ok, frequency={}),
                        dict(ok, reason="NON_RECURRING"), dict(ok, days=["monday"]),
                        dict(ok, frequency="weekly", days=["monday", "monday"]), dict(ok, frequency="monthly")):
            with self.subTest(invalid=invalid):
                row = dict(self.item, repeat_diagnostics=invalid)
                self.assertEqual((await self.sync(**self.caps, lists={FIRST: [row], SECOND: []}))[0], 200)
                self.assertEqual(self.public_rows(), [expected])
        row = dict(self.item, repeat_diagnostics=ok)
        row.pop("repeat_next_ms")
        await self.sync(**self.caps, lists={FIRST: [row], SECOND: []})
        self.assertNotIn("repeat_route_supported", self.public_rows()[0])
        self.assertNotIn("repeat_route_token", self.public_rows()[0])
        with self.assertRaises(HAError):
            await self.bridge.route_repeat(*self.route_args)

    async def test_diagnostics_publish_atomically_across_pages_and_expire(self):
        await self.route_setup()
        previous = self.public_rows()
        rows = self.active_rows(107)
        for row in rows:
            row.pop("repeat_next_ms")
            row["repeat_diagnostics"] = dict(frequency="daily", interval=1, days=[], reason="NO_ALARM")
        for offset in (0, 50):
            reply = (await self.active_page(rows[offset:offset+50], offset=offset, **self.caps))[1]
            self.assertTrue(reply["active_page_accepted"])
            self.assertEqual(self.public_rows(), previous)
        await self.active_page(rows[100:], offset=100, last=True, **self.caps)
        self.assertEqual(len(self.public_rows()), 107)
        self.assertTrue(all(r["repeat_route_reason"] == "NO_ALARM" for r in self.public_rows()))
        with patch.object(app.time, "monotonic", return_value=self.bridge.received + 30):
            self.bridge.refresh_availability()
        self.assertIsNone(self.public_rows())
        await self.sync(**self.caps, catalog={SECOND: "Other"}, lists={SECOND: []})
        self.assertFalse(self.bridge.repeat_diagnostics)

    async def test_diagnostics_independent_of_window_and_permissions(self):
        await self.route_setup()
        self.item["repeat_diagnostics"] = dict(frequency="daily", interval=1, days=[])
        self.entry.options["write"] = []
        await self.sync(**self.caps)
        self.assertTrue(self.public_rows()[0]["repeat_route_supported"])
        with self.assertRaises(HAError):
            await self.bridge.route_repeat(*self.route_args)
        self.entry.options["write"] = [FIRST]
        self.item["alarm"] = app.now_ms() - 5000
        await self.sync(**self.caps)
        public = self.public_rows()[0]
        self.assertTrue(public["repeat_route_supported"])
        with self.assertRaises(HAError):
            await self.bridge.route_repeat(FIRST, SECOND, public["todo_id"], public["repeat_route_token"], "交表")
        self.assertIsNone(self.bridge.pending)

    async def test_diagnostic_arrival_does_not_invalidate_pending_route(self):
        await self.route_setup()
        task = await self.queue_route()
        self.item["repeat_diagnostics"] = dict(frequency="daily", interval=1, days=[])
        reply = (await self.sync(**self.caps))[1]
        cmd = reply["route_repeat_command"]
        self.assertNotIn("repeat_diagnostics", cmd)
        self.assertEqual(cmd["rev"], self.item["rev"])
        ack = dict(id=cmd["id"], saved=True, completed_uid="9" * 64, copied_uid=self.copy["uid"])
        await self.sync(**self.caps, lists={FIRST: [self.after], SECOND: [self.copy]}, ack=ack)
        await task
        self.assertNotIn("repeat_frequency", self.public_rows()[0])

    async def test_overdue_minute(self):
        self.setup_ready()
        self.entry.options[app.OPT_ATTRIBUTE_LISTS] = [FIRST]
        rows = [dict(self.item, uid=str(i)*64, due=due, recurring=i==1, done=i==3)
                for i, due in enumerate(["2026-12-18", "2026-12-18T15:59:00Z", "2026-12-17", "2026-12-15"])]
        self.assertEqual((await self.sync(lists={FIRST: rows, SECOND: []}))[0], 200)
        from unittest.mock import patch, Mock
        from homeassistant.util import dt
        now = datetime.fromisoformat("2026-12-18T23:58:00+08:00")
        with patch.object(dt, "now", return_value=now) as clock:
            entity = PilotTodo(self.bridge, FIRST, "Test")
            entity.async_write_ha_state = Mock()
            self.assertNotIn("overdue_todos", PilotTodo(self.bridge, SECOND, "Other")._attr_extra_state_attributes)
            for offset, expected in enumerate([[2], [2, 1], [2, 1, 0]]):
                clock.return_value = now + timedelta(minutes=offset)
                entity._minute(clock.return_value)
                attrs = entity._attr_extra_state_attributes
                self.assertEqual(attrs["overdue_count"], len(expected))
                self.assertEqual([item["due"] for item in attrs["overdue_todos"]], [rows[i]["due"] for i in expected])
            self.assertEqual(entity.async_write_ha_state.call_count, 2)

    async def test_all_todos_allowlist_and_alarm_is_independent_from_due(self):
        self.setup_ready()
        self.entry.options[app.OPT_ATTRIBUTE_LISTS] = [FIRST]
        reminder = datetime.fromisoformat("2026-12-15T09:30:00.123+00:00")
        timed = dict(self.item, title="買牛奶購物車", due="2026-12-15T18:00:00+08:00",
                     alarm=round(reminder.timestamp() * 1000), notes="private", priority=1)
        plain = {k: v for k, v in self.item.items() if k not in ("alarm", "due")}
        rows = [timed, dict(plain, uid="1" * 64), dict(plain, uid="2" * 64, due="2020-01-01"),
                dict(plain, uid="3" * 64, due="2032-01-01T23:59:00Z", recurring=True),
                dict(plain, uid="4" * 64, alarm=0), dict(timed, uid="5" * 64, done=True)]
        self.assertEqual((await self.sync(lists={FIRST: rows, SECOND: []}))[0], 200)
        entity = PilotTodo(self.bridge, FIRST, "Test")
        active = entity._attr_extra_state_attributes["all_todos"]
        self.assertEqual(len(entity._attr_todo_items), 6)  # Includes legacy completed items.
        self.assertEqual(len(active), 5)
        self.assertEqual(active[0], {"subject": "買牛奶購物車", "todo_id": UID, "status": "notStarted",
                                    "completed": False, "is_recurring": False, "due": timed["due"],
                                    "reminder": reminder.isoformat()})
        self.assertEqual([row["due"] for row in active[1:4]], [None, "2020-01-01", "2032-01-01T23:59:00Z"])
        self.assertTrue(all(row["reminder"] is None for row in active[1:4]))
        self.assertTrue(active[3]["is_recurring"])
        self.assertEqual(active[4]["reminder"], "1970-01-01T00:00:00+00:00")
        self.assertEqual(json.loads(json.dumps(active)), active)
        with patch.object(app, "async_dispatcher_send") as dispatch:
            rows[0] = dict(timed, alarm=None)
            await self.sync(lists={FIRST: rows, SECOND: []})
            dispatch.assert_called_once_with(self.hass, app.SIGNAL)
        entity._refresh()
        self.assertIsNone(entity._attr_extra_state_attributes["all_todos"][0]["reminder"])
        self.assertEqual(active[0]["reminder"], reminder.isoformat())  # No mutation of previous state.

    async def test_all_todos_uses_native_occurrence_id_and_never_includes_history(self):
        self.item = self.daily_item()
        await self.start_history()
        self.entry.options.update({app.OPT_ATTRIBUTE_LISTS: [FIRST], app.OPT_SHOW_NATIVE_HISTORY: True})
        self.assertEqual((await self.post_history([self.history_row("6" * 64)]))[0], 200)
        entity = PilotTodo(self.bridge, FIRST, "Test")
        self.assertEqual(len(entity._attr_todo_items), 2)
        active = entity._attr_extra_state_attributes["all_todos"]
        self.assertEqual(len(active), 1)
        self.assertTrue(active[0]["is_recurring"])
        previous = active[0]["todo_id"]
        self.assertNotEqual(previous, UID)
        self.assertEqual(previous, entity._attr_todo_items[0].uid)
        self.item.update(due="2026-12-12T06:00:00Z", repeat_next_ms=self.item["repeat_next_ms"] + 86_400_000)
        await self.sync(history_v1=True)
        entity._refresh()
        self.assertNotEqual(previous, entity._attr_extra_state_attributes["all_todos"][0]["todo_id"])

    async def test_all_todos_complete_pages_only_expiry_recovery_and_removed_list(self):
        self.setup_ready()
        self.entry.options[app.OPT_ATTRIBUTE_LISTS] = [FIRST]
        entity = PilotTodo(self.bridge, FIRST, "Test")
        rows = self.active_rows(137)
        for i, row in enumerate(rows):
            row["title"] = f"同名事項 {i % 2}"
        for offset in (0, 50):
            self.assertEqual((await self.active_page(rows[offset:offset + 50], offset=offset))[0], 200)
            entity._refresh()
            self.assertNotIn("all_todos", entity._attr_extra_state_attributes)
        self.assertEqual((await self.active_page(rows[100:], offset=100, last=True))[0], 200)
        entity._refresh()
        self.assertEqual([item["todo_id"] for item in entity._attr_extra_state_attributes["all_todos"]],
                         [row["uid"] for row in rows])
        with patch.object(app.time, "monotonic", return_value=self.bridge.received + 30):
            self.bridge.refresh_availability()
        entity._refresh()
        self.assertFalse(entity._attr_available)
        self.assertNotIn("all_todos", entity._attr_extra_state_attributes)
        await self.sync()
        entity._refresh()
        self.assertEqual(len(entity._attr_extra_state_attributes["all_todos"]), 1)
        await self.sync(catalog={SECOND: "Other"}, lists={SECOND: []})
        entity._refresh()
        self.assertNotIn("all_todos", entity._attr_extra_state_attributes)

    async def test_native_history_option_is_independent_and_updates_existing_entities(self):
        self.setup_ready()  # No Mac connection needed to configure it.
        self.entry.entry_id = "bridge"
        self.entry.async_on_unload = Mock()
        self.entry.add_update_listener = Mock()
        self.hass.config_entries.async_schedule_reload = Mock()
        await app._async_setup_editor_options(self.hass, self.entry)
        listener = self.entry.add_update_listener.call_args.args[0]
        flow = BridgeOptions()
        flow.config_entry = self.entry
        flow.async_show_menu = lambda **kw: kw
        flow.async_show_form = lambda **kw: kw
        flow.async_create_entry = lambda **kw: kw["data"]
        self.assertIn("native_history", (await flow.async_step_init())["menu_options"])
        opt = app.OPT_SHOW_NATIVE_HISTORY
        self.assertEqual((await flow.async_step_native_history())["data_schema"], {(opt, "False"): bool})
        original = deepcopy(self.entry.options)
        with patch.object(app, "async_dispatcher_send") as dispatch:
            self.entry.options = await flow.async_step_native_history({opt: True})
            self.assertEqual(self.entry.options, {**original, opt: True})
            self.assertIn((opt, "True"), (await flow.async_step_native_history())["data_schema"])
            await listener(self.hass, self.entry)
            await listener(self.hass, self.entry)
            dispatch.assert_called_once_with(self.hass, app.SIGNAL)
            self.entry.options = await flow.async_step_native_history({opt: False})
            await listener(self.hass, self.entry)
            self.assertEqual(dispatch.call_count, 2)
        self.hass.config_entries.async_schedule_reload.assert_not_called()

    async def test_native_history_is_opt_in_per_selected_list_and_expires_without_new_snapshot(self):
        await self.start_history(lists={FIRST: [], SECOND: [self.item]})
        older = self.history_row("8" * 64, completed_ms=self.counter - app.HISTORY_DAYS_MS + 60_000)
        newer = self.history_row("9" * 64)
        page = [older] + [self.history_row(f"{i:064x}", completed_ms=older["completed_ms"] - 1) for i in range(49)]
        self.assertEqual((await self.post_history(page, last=False))[0], 200)
        first = PilotTodo(self.bridge, FIRST, "First")
        second = PilotTodo(self.bridge, SECOND, "Second")
        self.entry.options[app.OPT_SHOW_NATIVE_HISTORY] = True
        first._refresh()
        self.assertEqual(first._attr_todo_items, [])  # An incomplete history scan is not exposed.
        self.assertEqual((await self.post_history([newer], offset=50))[0], 200)
        self.entry.options[app.OPT_SHOW_NATIVE_HISTORY] = False
        first._refresh()
        self.assertEqual(first._attr_todo_items, [])
        self.entry.options[app.OPT_SHOW_NATIVE_HISTORY] = True
        first._refresh()
        self.assertEqual(len(first._attr_todo_items), 51)
        self.assertEqual([item.uid for item in first._attr_todo_items[:2]], [newer["uid"], older["uid"]])
        completed = first._attr_todo_items[0]
        self.assertEqual(completed.status, Status.COMPLETED)
        self.assertEqual(completed.completed, datetime.fromtimestamp(newer["completed_ms"] / 1000, timezone.utc))
        self.assertIsNone(completed.due)
        self.assertFalse(first._attr_supported_features & Feature.DELETE_TODO_ITEM)
        self.assertEqual([item.status for item in second._attr_todo_items], [Status.NEEDS_ACTION])
        self.assertEqual(second._attr_supported_features, 0)
        with patch.object(app, "now_ms", return_value=self.counter + 61_000), patch.object(app, "async_dispatcher_send") as dispatch:
            self.bridge.refresh_availability()
            dispatch.assert_called_once_with(self.hass, app.SIGNAL)
            first._refresh()
        self.assertEqual([item.uid for item in first._attr_todo_items], [newer["uid"]])
        self.bridge.items_at = None
        first._refresh()
        self.assertEqual(first._attr_todo_items, [])

    async def test_native_history_reopen_without_sidebar_and_requires_ack_and_fresh_active_item(self):
        await self.start_history(lists={FIRST: [], SECOND: []})
        self.entry.options[app.OPT_SHOW_EDITOR] = False
        self.entry.options[app.OPT_SHOW_NATIVE_HISTORY] = True
        await self.post_history([self.history_row()])
        entity = PilotTodo(self.bridge, FIRST, "Test")
        # HA merges a partial todo.update_item into the existing item, preserving completed.
        reopened = replace(entity._attr_todo_items[0], status=Status.NEEDS_ACTION)
        request = asyncio.create_task(entity.async_update_todo_item(reopened))
        await asyncio.sleep(0)
        _, reply = await self.sync(history_v1=True, lists={FIRST: [], SECOND: []})
        command = reply["reopen_command"]
        self.assertIsNone(reply["command"])
        self.assertEqual(command["uid"], UID)
        await self.catalog_only(history_v1=True, policy="test-policy", ack={"id": command["id"], "saved": True})
        self.assertFalse(request.done())
        await self.sync(history_v1=True, ack={"id": command["id"], "saved": True})
        await request
        entity._refresh()
        self.assertEqual([(item.uid, item.status) for item in entity._attr_todo_items], [(UID, Status.NEEDS_ACTION)])

    async def test_native_history_refuses_edits_stale_recurring_and_read_only_reopen(self):
        await self.start_history(lists={FIRST: [], SECOND: []})
        self.entry.options[app.OPT_SHOW_NATIVE_HISTORY] = True
        row = self.history_row()
        await self.post_history([row])
        await self.post_history([row], slot=SECOND)
        entity = PilotTodo(self.bridge, FIRST, "Test")
        reopened = replace(entity._attr_todo_items[0], status=Status.NEEDS_ACTION)
        for updates in ({"summary": "Rename"}, {"due": date.today()}, {"completed": None}, {"description": "Note"}):
            with self.subTest(updates=updates), self.assertRaises(HAError):
                await entity.async_update_todo_item(replace(reopened, **updates))
        with self.assertRaises(HAError):
            await PilotTodo(self.bridge, SECOND, "Read only").async_update_todo_item(reopened)
        await self.post_history([{**row, "recurring": True}])
        with self.assertRaises(HAError):
            await entity.async_update_todo_item(reopened)
        self.assertIsNone(self.bridge.pending)

    async def test_native_history_revoking_its_own_switch_cancels_unsent_command(self):
        await self.start_history(lists={FIRST: [], SECOND: []})
        self.entry.options[app.OPT_SHOW_NATIVE_HISTORY] = True
        await self.post_history([self.history_row()])
        entity = PilotTodo(self.bridge, FIRST, "Test")
        reopened = replace(entity._attr_todo_items[0], status=Status.NEEDS_ACTION)
        request = asyncio.create_task(entity.async_update_todo_item(reopened))
        await asyncio.sleep(0)
        self.entry.options[app.OPT_SHOW_NATIVE_HISTORY] = False  # Sidebar remains on.
        _, reply = await self.sync(history_v1=True, lists={FIRST: [], SECOND: []})
        self.assertIsNone(reply["reopen_command"])
        with self.assertRaises(HAError):
            await request
        with self.assertRaises(HAError):
            await entity.async_update_todo_item(reopened)

    async def test_history_websocket_only_for_admin_and_enabled_selected_entities(self):
        await self.start_history(lists={FIRST: [], SECOND: []})
        row = self.history_row()
        await self.post_history([row])
        entity = SimpleNamespace(platform=app.DOMAIN, domain="todo", disabled_by=None, config_entry_id="bridge", unique_id=FIRST)
        self.entry.state, self.entry.runtime_data = app.ConfigEntryState.LOADED, self.bridge
        self.hass.config_entries.async_get_entry = Mock(return_value=self.entry)
        connection = SimpleNamespace(user=SimpleNamespace(is_admin=False), send_error=Mock(), send_result=Mock())
        msg = {"id": 1, "entity_id": "todo.test", "uid": UID, "rev": row["rev"]}
        with patch.object(app.er, "async_get", return_value=SimpleNamespace(async_get=Mock(return_value=entity)), create=True):
            with self.assertRaises(HAError):
                app._ws_history(self.hass, connection, msg)
            with self.assertRaises(HAError):
                app._ws_reopen(self.hass, connection, msg)
            connection.user.is_admin = True
            app._ws_history(self.hass, connection, msg)
            self.assertEqual(connection.send_result.call_args.args[1]["items"], [row])
            entity.unique_id = THIRD
            app._ws_history(self.hass, connection, msg)
            connection.send_error.assert_called_once()
            app._ws_reopen(self.hass, connection, msg)
            with self.assertRaises(HAError):
                await connection.response_task

    def test_due_parser_rejects_fractional_and_non_aware_times(self):
        for bad in (datetime(2028, 3, 1), datetime(2028, 3, 1, microsecond=5, tzinfo=timezone.utc)):
            with self.assertRaises(ValueError):
                editable_due(bad)
        local = datetime.fromisoformat("2026-12-11T18:30:00+08:00")
        self.assertEqual(editable_due(local), "2026-12-11T10:30:00Z")
        self.assertFalse(same_due(local, local.date()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
