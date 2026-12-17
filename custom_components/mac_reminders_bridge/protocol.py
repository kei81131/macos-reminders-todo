"""Shared wire rules for the local encrypted pilot. No HA imports."""
import base64
from datetime import UTC, date, datetime
from hashlib import sha256
import hmac
import json
import os
import re

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAX_BOX = 350_000
MAX_ITEMS = 100  # Legacy unpaged limit per list.
ACTIVE_PAGE_SIZE = 50
ACTIVE_PAGE_TTL = 10  # Maximum silence between pages, not a cap on scan length.
HISTORY_DAYS_MS = 30 * 86_400_000
HISTORY_PAGE = 50
HISTORY_MAX = 1000
HISTORY_TTL = 120
FRESH_MS = 18_000
COMMAND_MS = 10_000
MAX_LISTS = 10
HEX_ID = re.compile(r"[a-f0-9]{64}\Z")
REQ_ID = re.compile(r"[a-f0-9]{32}\Z")


def seal(key, direction, payload):
    nonce = os.urandom(12)
    content = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    return base64.b64encode(nonce + AESGCM(key).encrypt(nonce, content, direction))


def unseal(key, direction, box):
    if not 0 < len(box) <= MAX_BOX:
        raise ValueError("box size")
    raw = base64.b64decode(box, validate=True)
    if len(raw) < 29:
        raise ValueError("box incomplete")
    return json.loads(AESGCM(key).decrypt(raw[:12], raw[12:], direction))


def _match(expr, value):
    return isinstance(value, str) and expr.fullmatch(value) is not None


def parse_due(value):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("due")
    if len(value) == 10:
        return date.fromisoformat(value)
    due = datetime.fromisoformat(value)
    if due.tzinfo is None:
        raise ValueError("due offset")
    return due

def editable_due(value):
    """Encode a calendar day or a whole-second instant for a Mac edit."""
    if isinstance(value, datetime):
        if value.utcoffset() is None or value.microsecond:
            raise ValueError("expected a whole-second due time with a time zone")
        value = value.astimezone(UTC)
        if not 0 <= value.timestamp() < 253402300799:
            raise ValueError("due time out of range")
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, date):
        return value.isoformat()
    if value is not None:
        raise ValueError("due date")
    return None


def same_due(a, b):
    # Comparing local datetimes sharing a ZoneInfo can ignore the DST fold.
    if isinstance(a, datetime) and isinstance(b, datetime):
        return a.utcoffset() is not None and b.utcoffset() is not None and a.astimezone(UTC) == b.astimezone(UTC)
    return a == b


def next_occurrence_ms(row):
    """Extended rules are route-only. Never advertise them as manual daily completions."""
    return row.get("repeat_next_ms", row.get("route_next_ms"))


def occurrence_uid(row):
    """Bind HA clicks to the displayed occurrence, not Apple's reusable series UID."""
    if next_occurrence_ms(row) is None:
        return row["uid"]
    due = parse_due(row["due"]).astimezone(UTC).isoformat()
    if "route_next_ms" in row:
        return sha256(f"route-occurrence:{row['uid']}:{due}".encode()).hexdigest()
    return sha256(f"daily-occurrence:{row['uid']}:{due}".encode()).hexdigest()


def route_token(row):
    """Bind automation to this occurrence and revision, including edits to title/alarm."""
    if next_occurrence_ms(row) is None or row.get("alarm") is None:
        return None
    return sha256(f"route-v1:{occurrence_uid(row)}:{row['rev']}:{row['alarm']}".encode()).hexdigest()


_REPEAT_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_REPEAT_REASONS = frozenset({
    "NON_RECURRING", "NO_DUE_DATE", "NO_DUE_TIME", "RECURRENCE_END", "NO_ALARM",
    "MULTIPLE_ALARMS", "LOCATION_ALARM", "RELATIVE_ALARM", "UNSUPPORTED_ALARM",
    "EARLY_ALARM", "LATE_ALARM", "UNSUPPORTED_RULE", "TITLE_TOO_LONG",
})


def repeat_diagnostics(row, raw):
    """Allowlist optional snapshot metadata. Missing/invalid is unknown, not a denial."""
    if not isinstance(raw, dict) or row["done"]:
        return None
    frequency, interval = raw.get("frequency"), raw.get("interval")
    days, reason = raw.get("days"), raw.get("reason")
    if (reason is not None and (not isinstance(reason, str) or reason not in _REPEAT_REASONS)
        or (reason == "NON_RECURRING") != (not row["recurring"])
        or not isinstance(days, list) or len(days) > 7
        or any(day not in _REPEAT_DAYS for day in days) or len(set(days)) != len(days)
        or (days and frequency != "weekly")):
        return None
    if frequency is None:
        if reason not in ("NON_RECURRING", "UNSUPPORTED_RULE") or interval is not None:
            return None
    elif (not row["recurring"] or frequency not in ("daily", "weekly", "monthly", "yearly")
          or type(interval) is not int or not 1 <= interval <= 2_147_483_647):
        return None
    if reason is None:
        # Success needs independent occurrence metadata, not a claim in the diagnostic payload.
        if (route_token(row) is None or interval > 999
            or (frequency == "daily" and interval == 1) != ("repeat_next_ms" in row)
            or (frequency == "weekly" and (not days or (interval > 1 and len(days) > 1)))):
            return None
    return {"repeat_frequency": frequency, "repeat_interval": interval, "repeat_days": list(days),
            "repeat_route_supported": reason is None, "repeat_route_reason": reason}


def route_window(alarm, now):
    # Same minute-aligned window as the count sensors; never duplicate a fired alarm.
    return type(alarm) is int and now < alarm < (now // 60_000 + 11) * 60_000


def repeat_completion_matches(row, before, completed_uid):
    if (not row or row["done"] or next_occurrence_ms(row) is None or row["rev"] == before["rev"]
        or row.get("route_rule") != before.get("route_rule")
        or row["title"] != before["title"] or not valid_id(completed_uid) or completed_uid == before["uid"]):
        return False
    return int(parse_due(row["due"]).timestamp()) * 1_000 == next_occurrence_ms(before)


def edit_matches(row, changes, before):
    if not row or row["done"] or row["recurring"] or row["title"] != changes.get("title", before["title"]):
        return False
    expected = parse_due(changes.get("due", before.get("due")))
    if "due" not in changes:
        alarm = before.get("alarm")
    else:
        alarm = int(expected.timestamp()) * 1000 if isinstance(expected, datetime) else None
    return same_due(parse_due(row.get("due")), expected) and row.get("alarm") == alarm


PAIR = b"mac-reminders-bridge/v2/enroll"
REQUEST = b"mac-reminders-bridge/v2/request"
RESPONSE = b"mac-reminders-bridge/v2/response"


def derive_key(token, client):
    return hmac.digest(token, b"mac-reminders-bridge/v2/key:" + client.encode("ascii"), "sha256")


def valid_id(value):
    return _match(HEX_ID, value)


def validate_header(payload, now):
    if not isinstance(payload, dict) or payload.get("v") != 2:
        raise ValueError("version")
    ts = payload.get("ts")
    if type(ts) is not int or not now - 10_000 <= ts <= now + 3_000:
        raise ValueError("clock")
    if not all(_match(REQ_ID, payload.get(k)) for k in ("rid", "sid")):
        raise ValueError("request identifiers")


def validate_catalog(value):
    if not isinstance(value, dict) or len(value) > 150 or any(
        not valid_id(k) or not isinstance(v, str) or not 1 <= len(v) <= 180 for k, v in value.items()
    ):
        raise ValueError("catalog")
    return value


def validate_lists(value, allowed, *, limit=MAX_ITEMS):
    if not isinstance(value, dict) or not value.keys() <= allowed.keys():
        raise ValueError("not selected")
    for items in value.values():
        if not isinstance(items, list) or len(items) > limit:
            raise ValueError("list size")
        ids = set()
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("item")
            uid, rev, title = (item.get(k) for k in ("uid", "rev", "title"))
            done, recur, alarm = (item.get(k) for k in ("done", "recurring", "alarm"))
            if (not valid_id(uid) or uid in ids or not valid_id(rev)
                or not isinstance(title, str) or len(title) > 180 or type(done) is not bool
                or type(recur) is not bool or (alarm is not None and (type(alarm) is not int or not 0 <= alarm < 253402300799000))):
                raise ValueError("item fields")
            due = parse_due(item.get("due"))
            extended = "route_next_ms" in item
            if extended != ("route_rule" in item):
                raise ValueError("incomplete route metadata")
            if extended or "repeat_next_ms" in item:
                next_ms = next_occurrence_ms(item)
                if (not recur or done or not isinstance(due, datetime) or due.microsecond
                    or type(next_ms) is not int or next_ms % 1_000 != 0
                    or not 0 <= int(due.timestamp()) * 1_000 < next_ms < 253402300799000):
                    raise ValueError("recurrence")
                if extended and ("repeat_next_ms" in item or not valid_id(item["route_rule"])
                                 or alarm != int(due.timestamp()) * 1_000):
                    raise ValueError("invalid route-only recurrence")
            ids.add(uid)
    return value


def validate_active_page(page, lists):
    if not isinstance(page, dict) or page.keys() != {"scan", "offset", "last"}:
        raise ValueError("active page fields")
    scan, offset, last = page["scan"], page["offset"], page["last"]
    count = sum(map(len, lists.values()))
    if (not _match(REQ_ID, scan) or type(offset) is not int or offset < 0 or offset % ACTIVE_PAGE_SIZE
        or type(last) is not bool or count > ACTIVE_PAGE_SIZE or (not last and count != ACTIVE_PAGE_SIZE)
        or (offset and not count)):
        raise ValueError("active page bounds")
    return scan, offset, last


def valid_ack(value):
    return (isinstance(value, dict) and _match(REQ_ID, value.get("id")) and type(value.get("saved")) is bool
            and ("deleted_uid" not in value or ("copied_uid" in value and "completed_uid" in value
                                                and value["deleted_uid"] == value["completed_uid"]))
            and not {"moved_uid", "completed_uid"} <= value.keys()
            and ("copied_uid" not in value or ("completed_uid" in value and value["copied_uid"] != value["completed_uid"]))
            and all(value["saved"] and valid_id(value[field])
                    for field in ("moved_uid", "completed_uid", "copied_uid") if field in value))


def validate_history(page, ts):
    if not isinstance(page, dict) or not valid_id(page.get("slot")) or not _match(REQ_ID, page.get("scan")):
        raise ValueError("history identifiers")
    offset, rows, last, more = (page.get(k) for k in ("offset", "rows", "last", "more"))
    if (type(offset) is not int or not 0 <= offset < HISTORY_MAX or offset % HISTORY_PAGE
        or type(last) is not bool or type(more) is not bool or not isinstance(rows, list)
        or len(rows) > HISTORY_PAGE or (not last and len(rows) != HISTORY_PAGE)
        or (not rows and offset != 0) or (not last and offset + len(rows) == HISTORY_MAX)
        or (more and (not last or offset + len(rows) != HISTORY_MAX))):
        raise ValueError("history page bounds")
    for row in rows:
        if not isinstance(row, dict) or row.keys() != {"uid", "title", "completed_ms", "rev", "recurring"}:
            raise ValueError("history fields")
        uid, title, done_at = row["uid"], row["title"], row["completed_ms"]
        if (not valid_id(uid) or not valid_id(row["rev"]) or type(row["recurring"]) is not bool or not isinstance(title, str) or len(title) > 180
            or type(done_at) is not int or not ts - HISTORY_DAYS_MS - HISTORY_TTL * 1000 <= done_at <= ts):
            raise ValueError("history row")
    return page
