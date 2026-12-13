"""Lead lifecycle rules: stage, follow-up scheduling, dormancy, queue bucketing, pipeline summary.

Ported from backend/leadLifecycle.js. Pure functions. Persistence, ids and sending stay in Node:
`plan_lead_update` returns *what to create* and Node mints ids / timestamps and writes the lead.
Time is always passed in (`now_ms`) so results are reproducible.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ._js import is_finite, js_number, js_or, js_truthy

MS_HOUR = 60 * 60 * 1000
MS_DAY = 24 * MS_HOUR
FOLLOWUP_HOURS = {"hot": 24, "warm": 48, "cold": 72, "very_hot": 12}
DORMANT_DAYS = 7
REACTIVATION_DAYS = 14
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def iso_from_ms(ms: int) -> str:
    """Date.prototype.toISOString for an integer millisecond timestamp."""
    dt = _EPOCH + timedelta(milliseconds=int(ms))
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def ms_from_iso(value: Any) -> float:
    """new Date(value).getTime() for ISO-8601 strings; NaN when unparseable."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, str):
        return math.nan
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return math.nan
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)  # date-only / naive ISO strings are UTC in JS
    return (dt - _EPOCH) // timedelta(milliseconds=1)


def _first_name(author: Any) -> str:
    return str(js_or(author, "there")).split(" ")[0]


def build_follow_up_draft(lead: dict, brand: str) -> str:
    nba = f" {lead['nextBestAction']}." if js_truthy(lead.get("nextBestAction")) else ""
    return f"Hi {_first_name(lead.get('author'))}, following up from {brand}.{nba} Would you like to continue the conversation?"


def normalize_follow_ups(raw: Any) -> list[dict]:
    if not isinstance(raw, list):
        return []
    return [f for f in raw if isinstance(f, dict) and js_truthy(f.get("id"))]


def _has_pending(follow_ups: list[dict], type_: str) -> bool:
    return any(f.get("status") == "pending" and f.get("type") == type_ for f in follow_ups)


def hours_until_follow_up(lead: dict) -> int:
    band = js_or(lead.get("scoreBand"), js_or(lead.get("temperature"), "warm"))
    if band == "very_hot" or lead.get("temperature") == "hot":
        return FOLLOWUP_HOURS["hot"]
    if lead.get("temperature") == "cold":
        return FOLLOWUP_HOURS["cold"]
    return FOLLOWUP_HOURS["warm"]


def plan_lead_update(lead: dict | None, now_ms: int, last_message_at_ms: float | None, brand: str, reason: str | None = None) -> dict:
    """Decide the lifecycle changes for a lead (JS: onLeadUpdated).

    Returns {"skip": True} when nothing should change (no lead / closed / nothing to add).
    Otherwise {"skip": False, "patch": {...}, "newFollowUps": [...]}, where newFollowUps are listed
    in the order they must appear at the head of the lead's followUps (newest first).
    """
    if not lead or lead.get("status") == "closed":
        return {"skip": True}

    follow_ups = normalize_follow_ups(lead.get("followUps"))
    patch: dict[str, Any] = {"lifecycleStage": js_or(lead.get("lifecycleStage"), "captured")}

    raw_score = lead.get("score")
    score = 0 if raw_score is None else js_number(raw_score)
    if score >= 70 or lead.get("status") == "qualified":
        patch["lifecycleStage"] = "qualified"
    elif js_truthy(lead.get("suggestedReply")) or js_truthy(lead.get("lastMessageAt")):
        patch["lifecycleStage"] = "engaged"

    created: list[dict] = []
    channel = js_or(lead.get("channel"), "manual")
    paused = js_truthy(lead.get("autoReplyPaused"))

    if not paused and lead.get("status") != "handed_off" and not _has_pending(follow_ups, "follow_up"):
        title = js_or(lead.get("nextBestAction"), "Follow up on conversation")
        due = iso_from_ms(now_ms + hours_until_follow_up(lead) * MS_HOUR)
        created.append({
            "type": "follow_up", "status": "pending", "title": title,
            "draft": build_follow_up_draft(lead, brand), "dueAt": due, "channel": channel,
            "owner": "ai", "reason": reason or "auto_after_engagement",
        })
        patch["nextFollowUpAt"] = due

    last_at = last_message_at_ms if last_message_at_ms and is_finite(last_message_at_ms) else 0
    if last_at and now_ms - last_at > DORMANT_DAYS * MS_DAY and not _has_pending(follow_ups, "reactivation"):
        due = iso_from_ms(now_ms)
        created.insert(0, {
            "type": "reactivation", "status": "pending", "title": "Re-engage dormant lead",
            "draft": f"Hi {_first_name(lead.get('author'))}, we noticed it has been a while since we connected. Still interested in learning more from {brand}?",
            "dueAt": due, "channel": channel, "owner": "ai", "reason": "dormant_detected",
        })
        patch["reactivationEligible"] = True
        patch["nextFollowUpAt"] = patch.get("nextFollowUpAt") or due
        patch["lifecycleStage"] = "dormant"

    if not created:
        return {"skip": True}
    return {"skip": False, "patch": patch, "newFollowUps": created}


# ------------------------------------------------------------------- queue
def _tz(name: str | None):
    try:
        return ZoneInfo(name) if name else timezone.utc
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def _start_of_day_ms(ms: float, tz) -> int:
    local = datetime.fromtimestamp(ms / 1000, tz)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return (start - _EPOCH) // timedelta(milliseconds=1)


def _end_of_day_ms(ms: float, tz) -> int:
    local = datetime.fromtimestamp(ms / 1000, tz)
    end = local.replace(hour=23, minute=59, second=59, microsecond=999000)
    return (end - _EPOCH) // timedelta(milliseconds=1)


def bucket_for_due(due_ms: float, now_ms: int, tz) -> str:
    if due_ms < _start_of_day_ms(now_ms, tz):
        return "overdue"
    if due_ms <= _end_of_day_ms(now_ms, tz):
        return "today"
    return "upcoming"


def badge_for_bucket(bucket: str, due_ms: float, now_ms: int, tz) -> str:
    if bucket == "overdue":
        diff = _start_of_day_ms(now_ms, tz) - _start_of_day_ms(due_ms, tz)
        days = max(1, diff // MS_DAY)
        return f"⏰ {days} day{'' if days == 1 else 's'} overdue"
    if bucket == "today":
        return "📅 Due today"
    days = max(1, -((-(int(due_ms) - now_ms)) // MS_DAY))
    return f"🗓 Upcoming (in {days} day{'' if days == 1 else 's'})"


def _channel_label(lead: dict) -> str:
    ch = js_or(lead.get("channel"), js_or(lead.get("source"), "manual"))
    return {"whatsapp": "WhatsApp", "instagram": "Instagram", "facebook": "Facebook", "email": "Email", "web": "Website"}.get(ch, "Manual")


def flatten_queue(leads: list[dict], now_ms: int, tz_name: str | None = None) -> list[dict]:
    tz = _tz(tz_name)
    rows: list[dict] = []
    for lead in leads:
        for fu in normalize_follow_ups(lead.get("followUps")):
            if fu.get("status") not in ("pending", "done"):
                continue
            due_ms = ms_from_iso(fu.get("dueAt"))
            if fu["status"] == "done":
                bucket, badge = "done", "✓ Completed"
            elif is_finite(due_ms):
                bucket = bucket_for_due(due_ms, now_ms, tz)
                badge = badge_for_bucket(bucket, due_ms, now_ms, tz)
            else:  # unparseable due date: JS compares NaN -> falls through to "upcoming"
                bucket, badge = "upcoming", "🗓 Upcoming (in 1 day)"
            rows.append({
                "id": fu["id"], "leadId": lead.get("id"), "status": bucket, "badge": badge,
                "company": js_or(lead.get("platform"), js_or(lead.get("channel"), "Inbound")),
                "contactName": js_or(lead.get("author"), js_or(lead.get("phone"), "Lead")),
                "channel": _channel_label(lead),
                "owner": "🤖 AI" if fu.get("owner") == "ai" else "👤 You",
                "task": fu.get("title"), "draft": js_or(fu.get("draft"), ""),
                "dueAt": fu.get("dueAt"), "type": fu.get("type"),
                "temperature": lead.get("temperature"), "score": lead.get("score"),
                "_dueMs": due_ms,
            })
    order = {"overdue": 0, "today": 1, "upcoming": 2, "done": 3}
    rows.sort(key=lambda r: (order.get(r["status"], 9), r["_dueMs"] if is_finite(r["_dueMs"]) else 0))
    for r in rows:
        del r["_dueMs"]
    return rows


def pipeline_summary(leads: list[dict], now_ms: int, tz_name: str | None = None) -> dict:
    channels = {"whatsapp": 0, "instagram": 0, "facebook": 0, "email": 0, "web": 0, "manual": 0}
    stages = {"captured": 0, "engaged": 0, "qualified": 0, "dormant": 0, "reactivated": 0}
    for l in leads:
        ch = js_or(l.get("channel"), "manual")
        channels[ch if ch in channels else "manual"] += 1
        st = js_or(l.get("lifecycleStage"), "captured")
        stages[st if st in stages else "captured"] += 1
    queue = flatten_queue(leads, now_ms, tz_name)
    return {
        "channels": channels,
        "stages": stages,
        "pendingFollowUps": sum(1 for q in queue if q["status"] != "done"),
        "overdueFollowUps": sum(1 for q in queue if q["status"] == "overdue"),
        "reactivationPending": sum(1 for q in queue if q["type"] == "reactivation" and q["status"] != "done"),
    }
