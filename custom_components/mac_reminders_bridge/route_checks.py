"""Short-lived, read-only checks against already authenticated HA snapshots."""
import asyncio
from dataclasses import dataclass
from datetime import datetime
import logging
import secrets
import time

from .protocol import next_occurrence_ms, parse_due

EVENT = "mac_reminders_bridge_repeat_check"
DELAYS = (15, 60, 180)
MAX_AGE = 10  # Seconds. A stale snapshot is not evidence of a missing item.
_LOGGER = logging.getLogger(__name__)


def _fields(row):
    """Compare the fields that the route verified, not the UTC offset spelling."""
    return (row["title"], parse_due(row.get("due")), row.get("alarm"), row["recurring"],
            row.get("route_rule"), next_occurrence_ms(row))


@dataclass(frozen=True, slots=True, repr=False)
class _Receipt:
    ref: str
    scope: tuple
    timestamp: int
    source: str
    destination: str
    original_due: datetime
    series_id: str
    series_rev: str
    series_fields: tuple
    copy_id: str
    copy_rev: str
    copy_fields: tuple


def _copy_status(bridge, receipt):
    current = bridge.lists[receipt.destination].get(receipt.copy_id)
    if current is not None:
        if _fields(current) != receipt.copy_fields:
            return "changed"
        return "active" if current["rev"] == receipt.copy_rev else "version_changed"
    # History is a separate, bounded, asynchronous stream. Only positive proof
    # from a later history snapshot can confirm completion. Do not infer deletion.
    if bridge.history_last.get(receipt.destination, 0) > receipt.timestamp:
        rows = bridge.history_view(receipt.destination)["items"]
        if any(row["uid"] == receipt.copy_id for row in rows):
            return "completed"
    return "not_active"


def _series_status(bridge, receipt):
    current = bridge.lists[receipt.source].get(receipt.series_id)
    if current is None:
        return "not_active"
    if parse_due(current.get("due")) == receipt.original_due:
        return "original_returned"
    if _fields(current) != receipt.series_fields:
        return "next_changed"
    return "next_ok" if current["rev"] == receipt.series_rev else "version_changed"


def _result(bridge, receipt):
    def unavailable(reason):
        return {"status": "REPEAT_RECHECK_UNAVAILABLE", "reason": reason}

    if ((bridge.sid, bridge.policy) != receipt.scope or receipt.source not in bridge.attribute_lists
            or receipt.destination not in bridge.selection):
        return unavailable("scope_changed")
    if (not bridge.online or bridge.items_at is None or not bridge.route_repeat_v1
            or bridge.history_scope != receipt.scope or bridge.active_scan is not None
            or not all(k in bridge.catalog and k in bridge.lists for k in (receipt.source, receipt.destination))):
        return unavailable("stale_snapshot")
    if bridge.last is None or bridge.last <= receipt.timestamp:
        return unavailable("no_new_snapshot")
    if time.monotonic() - bridge.items_at > MAX_AGE:
        return unavailable("stale_snapshot")

    series = _series_status(bridge, receipt)
    copy = _copy_status(bridge, receipt)
    status = "REPEAT_RECHECK_REQUIRED"
    if series == "next_ok":
        if copy == "active":
            status = "REPEAT_RECHECK_OK"
        elif copy == "completed":
            status = "REPEAT_RECHECK_COMPLETED"
    return {"status": status, "series": series, "copy": copy}


class RouteChecks:
    """The checker never calls a bridge command or issues a new fetch."""

    def __init__(self, bridge):
        self._bridge = bridge
        self._timers = {}
        self._stopped = False

    def stop(self):
        self._stopped = True
        for handle in self._timers.values():
            handle.cancel()
        self._timers.clear()

    def schedule(self, cmd, before, series, copy, timestamp):
        if self._stopped:
            return
        # No command, token, user-defined title or reminder identifier on the
        # event bus. Keep only the two verified baselines in memory until +180s.
        try:
            bridge = self._bridge
            receipt = _Receipt(
                secrets.token_hex(6), (bridge.sid, bridge.policy), timestamp,
                cmd["slot"], cmd["destination"], parse_due(before["due"]),
                series["uid"], series["rev"], _fields(series),
                copy["uid"], copy["rev"], _fields(copy),
            )
            loop = asyncio.get_running_loop()
            for delay in DELAYS:
                self._timers[receipt.ref, delay] = loop.call_later(delay, self._run, receipt, delay)
            self._emit(receipt, 0, {"status": "REPEAT_RECHECK_SCHEDULED"})
        except Exception:
            # A reporting failure must never turn an accepted write into a retry.
            _LOGGER.warning("Could not schedule all read-only Repeat checks; do not repeat the action")

    def _run(self, receipt, delay):
        if self._timers.pop((receipt.ref, delay), None) is None or self._stopped:
            return
        try:
            result = _result(self._bridge, receipt)
        except Exception:
            result = {"status": "REPEAT_RECHECK_UNAVAILABLE", "reason": "check_failed"}
        self._emit(receipt, delay, result)

    def _emit(self, receipt, delay, result):
        try:
            self._bridge.hass.bus.async_fire(EVENT, {
                "version": 1, "ref": receipt.ref, "delay_s": delay, **result,
            })
        except Exception:
            _LOGGER.warning("Could not publish the Repeat check at +%ds; no retry", delay)
