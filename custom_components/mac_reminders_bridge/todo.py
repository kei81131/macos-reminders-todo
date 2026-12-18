"""To-do entities with separately permitted completion and reminder edits."""
from datetime import datetime, timezone, time, timedelta

from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from homeassistant.components.todo import TodoItem, TodoItemStatus, TodoListEntity, TodoListEntityFeature
from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from . import SIGNAL
from .protocol import editable_due, next_occurrence_ms, occurrence_uid, parse_due, route_token, same_due


async def async_setup_entry(hass, entry, async_add_entities):
    bridge = entry.runtime_data
    async_add_entities([PilotTodo(bridge, slot, name) for slot, name in bridge.selection.items()])


def _completed_at(row):
    return datetime.fromtimestamp(row["completed_ms"] / 1000, timezone.utc)


def _active_attributes(row, uid):
    """Only expose the public fields; a due date is not an alarm."""
    alarm = row.get("alarm")
    return {
        "subject": row["title"],
        "todo_id": uid,
        "status": "notStarted",
        "completed": False,
        "is_recurring": row["recurring"],
        "due": row.get("due"),
        "reminder": datetime.fromtimestamp(alarm / 1000, timezone.utc).isoformat() if alarm is not None else None,
    }


def _overdue(items, now):
    cutoff = now.timestamp()
    def deadline(item):
        due = parse_due(item["due"])
        if due is None:
            return float("inf")
        if isinstance(due, datetime):
            return due.timestamp()
        if due == due.max:
            return float("inf")
        return datetime.combine(due + timedelta(days=1), time.min, now.tzinfo).timestamp()

    ranked = [(deadline(item), item) for item in items]
    return [item for stamp, item in sorted(ranked, key=lambda pair: pair[0]) if stamp <= cutoff]


class PilotTodo(TodoListEntity):
    _attr_should_poll = False
    _unrecorded_attributes = frozenset({"all_todos", "overdue_todos"})

    def __init__(self, bridge, slot, title):
        self.bridge, self.slot = bridge, slot
        self._attr_unique_id = slot
        self._attr_name = f"iCloud - {title}"
        self._refresh()

    @callback
    def _refresh(self):
        features = TodoListEntityFeature(0)
        if self.slot in self.bridge.writable:
            features |= TodoListEntityFeature.UPDATE_TODO_ITEM
        if self.slot in self.bridge.editable and self.bridge.edit_v1:
            features |= (TodoListEntityFeature.UPDATE_TODO_ITEM | TodoListEntityFeature.SET_DUE_DATE_ON_ITEM
                         | TodoListEntityFeature.SET_DUE_DATETIME_ON_ITEM)
        self._attr_supported_features = features
        self._attr_available = self.bridge.online and self.bridge.items_at is not None and self.slot in self.bridge.lists
        attributes = {
            "mac_reminders_bridge": True,
            "mac_reminders_history_revision": self.bridge.history_revision,
            "mac_reminders_complete": self.slot in self.bridge.writable,
            "mac_reminders_move": self.bridge.move_v1 and self.slot in self.bridge.movable,
        }
        if self.slot in self.bridge.movable and self.bridge._move_rename_allowed(self.slot):
            attributes["mac_reminders_move_rename"] = True
        expose = (self._attr_available and self.slot in self.bridge.selection
                  and self.slot in self.bridge.attribute_lists)
        if expose:
            attributes["all_todos"] = []
            if self.bridge.route_repeat_v1:
                attributes["mac_reminders_route_recheck"] = True
            if self.bridge.cleanup_supported(self.slot):
                attributes["mac_reminders_route_cleanup"] = True
        todos = []
        for row in self.bridge.lists.get(self.slot, {}).values():
            uid = occurrence_uid(row)
            todos.append(TodoItem(uid=uid, summary=row["title"], due=parse_due(row.get("due")),
                                  status=TodoItemStatus.COMPLETED if row["done"] else TodoItemStatus.NEEDS_ACTION))
            if expose and not row["done"]:
                public = _active_attributes(row, uid)
                if self.bridge.route_repeat_v1 and (token := route_token(row)):
                    public["repeat_route_token"] = token
                if self.bridge.route_repeat_v1:
                    public.update(self.bridge.repeat_diagnostics.get((self.slot, row["uid"]), {}))
                attributes["all_todos"].append(public)
        if expose:
            overdue = _overdue(attributes["all_todos"], dt_util.now())
            attributes.update(overdue_todos=overdue, overdue_count=len(overdue))
        self._attr_extra_state_attributes = attributes
        self._attr_todo_items = todos
        if self._attr_available and self.slot in self.bridge.selection and self.bridge.show_native_history:
            self._attr_todo_items.extend(
                TodoItem(uid=row["uid"], summary=row["title"], status=TodoItemStatus.COMPLETED,
                         completed=_completed_at(row))
                for row in self.bridge.history_view(self.slot)["items"]
            )

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL, self._update))
        self.async_on_remove(async_track_time_change(self.hass, self._minute, second=0))
        self._update()

    @callback
    def _minute(self, now):
        attrs = self._attr_extra_state_attributes
        if "all_todos" not in attrs:
            return
        overdue = _overdue(attrs["all_todos"], dt_util.now())
        if overdue != attrs["overdue_todos"]:
            self._attr_extra_state_attributes = dict(attrs, overdue_todos=overdue, overdue_count=len(overdue))
            self.async_write_ha_state()

    @callback
    def _update(self):
        self._refresh()
        self.async_write_ha_state()

    async def async_update_todo_item(self, item):
        rows = self.bridge.lists.get(self.slot, {})
        current = rows.get(item.uid)
        if current is not None and occurrence_uid(current) != item.uid:
            current = None
        if current is None:
            current = next((row for row in rows.values() if next_occurrence_ms(row) is not None
                            and occurrence_uid(row) == item.uid), None)
        if item.status not in (TodoItemStatus.NEEDS_ACTION, TodoItemStatus.COMPLETED) or item.description is not None:
            raise ServiceValidationError("Unsupported reminder change. Use Apple Reminders.")
        if current is None and self.bridge.show_native_history and self.slot in self.bridge.selection:
            row = next((row for row in self.bridge.history_view(self.slot)["items"] if row["uid"] == item.uid), None)
            if row is not None:
                if item.summary != row["title"] or item.due is not None or item.completed != _completed_at(row):
                    raise ServiceValidationError("Completed reminders cannot be edited here. Refresh the list or use Apple Reminders.")
                if item.status == TodoItemStatus.NEEDS_ACTION:
                    await self.bridge.reopen(self.slot, item.uid, row["rev"], from_native=True)
                return
        if current is None or getattr(item, "completed", None) is not None:
            raise ServiceValidationError("Unsupported reminder change. Use Apple Reminders.")

        changes = {}
        if item.summary != current["title"]:
            if not isinstance(item.summary, str) or not item.summary.strip() or len(item.summary) > 180:
                raise ServiceValidationError("Use a non-empty reminder title (up to 180 characters).")
            changes["title"] = item.summary
        try:
            if not same_due(item.due, parse_due(current.get("due"))):
                changes["due"] = editable_due(item.due)
        except (ValueError, OverflowError, OSError) as err:
            raise ServiceValidationError("Unsupported due date or time. Use Apple Reminders for this date.") from err

        complete = item.status == TodoItemStatus.COMPLETED
        if changes:
            if (not self.bridge.edit_v1 or self.slot not in self.bridge.editable
                or current["done"] or current["recurring"]):
                raise ServiceValidationError("Editing requires the updated Mac bridge and list permission, and an incomplete, non-recurring reminder.")
            if complete:
                raise ServiceValidationError("Save the title or time change first, then mark the reminder complete separately.")
            await self.bridge.edit(self.slot, item.uid, changes)
        elif complete and not current["done"]:
            if self.slot not in self.bridge.writable:
                raise ServiceValidationError("Completion is not allowed for this list.")
            if current["recurring"]:
                await self.bridge.complete_occurrence(self.slot, current["uid"], item.uid)
            else:
                await self.bridge.complete(self.slot, item.uid)
        elif not complete and current["done"]:
            raise ServiceValidationError("Reopening reminders is not supported. Use Apple Reminders.")
