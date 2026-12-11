"""To-do entities with separately permitted completion and reminder edits."""
from homeassistant.components.todo import TodoItem, TodoItemStatus, TodoListEntity, TodoListEntityFeature
from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from . import SIGNAL
from .protocol import editable_due, parse_due, same_due


async def async_setup_entry(hass, entry, async_add_entities):
    bridge = entry.runtime_data
    async_add_entities([PilotTodo(bridge, slot, name) for slot, name in bridge.selection.items()])


class PilotTodo(TodoListEntity):
    _attr_should_poll = False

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
        self._attr_extra_state_attributes = {
            "mac_reminders_bridge": True,
            "mac_reminders_history_revision": self.bridge.history_revision,
            "mac_reminders_complete": self.slot in self.bridge.writable,
            "mac_reminders_move": self.bridge.move_v1 and self.slot in self.bridge.movable,
        }
        self._attr_todo_items = [TodoItem(uid=item["uid"], summary=item["title"], due=parse_due(item.get("due")),
            status=TodoItemStatus.COMPLETED if item["done"] else TodoItemStatus.NEEDS_ACTION)
            for item in self.bridge.lists.get(self.slot, {}).values()]

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL, self._update))
        self._update()

    @callback
    def _update(self):
        self._refresh()
        self.async_write_ha_state()

    async def async_update_todo_item(self, item):
        current = self.bridge.lists.get(self.slot, {}).get(item.uid)
        if (not current or item.status not in (TodoItemStatus.NEEDS_ACTION, TodoItemStatus.COMPLETED)
            or item.description is not None or getattr(item, "completed", None) is not None):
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
            await self.bridge.complete(self.slot, item.uid)
        elif not complete and current["done"]:
            raise ServiceValidationError("Reopening reminders is not supported. Use Apple Reminders.")
