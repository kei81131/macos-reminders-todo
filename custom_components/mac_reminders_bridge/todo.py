"""Pilot To-do entities. Only status->completed is writable."""
from homeassistant.components.todo import TodoItem, TodoItemStatus, TodoListEntity, TodoListEntityFeature
from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from . import SIGNAL
from .protocol import parse_due


async def async_setup_entry(hass, entry, async_add_entities):
    bridge = entry.runtime_data
    async_add_entities([PilotTodo(bridge, slot, name) for slot, name in bridge.selection.items()])


class PilotTodo(TodoListEntity):
    _attr_should_poll = False

    def __init__(self, bridge, slot, title):
        self.bridge, self.slot = bridge, slot
        self._attr_unique_id = slot
        self._attr_name = f"iCloud - {title}"
        self._attr_supported_features = TodoListEntityFeature.UPDATE_TODO_ITEM if slot in bridge.writable else TodoListEntityFeature(0)
        self._refresh()

    @callback
    def _refresh(self):
        self._attr_available = self.bridge.online and self.bridge.items_at is not None and self.slot in self.bridge.lists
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
        if (self.slot not in self.bridge.writable or not current or item.status != TodoItemStatus.COMPLETED
            or item.summary != current["title"]
            or item.due != parse_due(current.get("due"))
            or item.description is not None or getattr(item, "completed", None) is not None):
            raise ServiceValidationError("This pilot supports checking complete only, in permitted lists. Use Apple Reminders for any other edit.")
        await self.bridge.complete(self.slot, item.uid)
