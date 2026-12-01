"""
RESQ 4.0 Dispatch delivery.
Builds the department message from a fixed template (not AI-written) and delivers it to that
department's Telegram group. Without a bot token it does a clearly labelled simulated delivery.
"""
import asyncio
import os
from typing import Tuple, Callable, Awaitable, Optional

import httpx

from backend.models.incident import IncidentRecord, CoordinationAction
from backend.models.enums import VerificationStatus, ActionStatus
from backend.core.persistence import db_engine
from backend.core.security import daily

# Simulated units each department can assign (the demo has no real fleet data)
UNITS = {
    "DISPATCH_EMS": ["108-A1", "108-A2", "108-A3"],
    "NOTIFY_FIRE_RESCUE": ["Fire-T1", "Fire-T2"],
    "ALERT_POLICE": ["Patrol-P1", "Patrol-P2", "Patrol-P3"],
    "ALERT_TRAFFIC_POLICE": ["Traffic-T1", "Traffic-T2"],
}
DECLINE_REASONS = {"NOUNIT": "No unit available", "FAR": "Too far / outside our area", "OTHER": "Other reason"}
STAGE_TEXT = {"ACKNOWLEDGED": "Acknowledged", "ASSIGNED": "Unit assigned", "EN_ROUTE": "En route",
              "ON_SCENE": "On scene", "COMPLETED": "Completed", "DECLINED": "Cannot respond"}

# action_type -> .env variable holding that department's Telegram chat id
CHAT_ENV = {
    "DISPATCH_EMS": "TELEGRAM_CHAT_AMBULANCE",
    "NOTIFY_FIRE_RESCUE": "TELEGRAM_CHAT_FIRE",
    "ALERT_POLICE": "TELEGRAM_CHAT_POLICE",
    "ALERT_TRAFFIC_POLICE": "TELEGRAM_CHAT_POLICE",
}


def format_message(incident: IncidentRecord, action: CoordinationAction, pre_alert: bool = False) -> str:
    loc = incident.locations.incident_location
    f = incident.fields
    if loc.latitude is not None and loc.verification_status == VerificationStatus.INDEPENDENTLY_VERIFIED:
        where = f"{loc.description} (confirmed)\nhttps://maps.google.com/?q={loc.latitude},{loc.longitude}"
    elif loc.latitude is not None:
        where = f"{loc.description} (SUGGESTED by map search, NOT confirmed)\nhttps://maps.google.com/?q={loc.latitude},{loc.longitude}"
    else:
        where = f"{loc.description} (caller's words, NOT confirmed)"
    injuries = f["reported_injuries"].current_value if "reported_injuries" in f else "none reported"
    if "affected_count" in f:
        injuries += f" ({f['affected_count'].current_value} people)"
    hazards = f["immediate_danger"].current_value if "immediate_danger" in f else "none reported"
    caller = "at the scene" if not incident.locations.is_separated else f"NOT at scene ({incident.locations.caller_location.description})"
    unknown = ", ".join(incident.reasoning.missing_critical_fields) or "nothing flagged"
    header = (["RESQ PRE-ALERT - SIMULATION (demo)", "Get ready: an operator is reviewing this call. A CONFIRMED DISPATCH will follow."]
              if pre_alert else ["RESQ CONFIRMED DISPATCH - SIMULATION (demo, not a real emergency)"])
    return "\n".join(header + [
        f"To: {action.target_agency}",
        f"Type: {incident.category.value} | Urgency: {incident.urgency.value}",
        f"Location: {where}",
        f"Injuries: {injuries}",
        f"Hazards: {hazards}",
        f"Caller: {caller}; callback {incident.caller_phone or 'unknown'}",
        f"Still unknown: {unknown}",
        f"Incident {incident.incident_id} | " + ("routed automatically, awaiting operator confirmation" if pre_alert else f"confirmed by {action.operator_id}"),
    ])


def _chat_for(action: CoordinationAction) -> Tuple[Optional[str], Optional[str]]:
    chat_env = CHAT_ENV.get(action.action_type)
    return chat_env, (os.getenv(chat_env) if chat_env else None)


async def _send(token: str, chat_id: str, text: str, reply_to: Optional[int] = None, keyboard: Optional[dict] = None) -> Tuple[bool, str, Optional[int]]:
    if not daily.take("telegram"):
        return False, "Daily Telegram message limit reached", None
    payload = {"chat_id": chat_id, "text": text}
    if reply_to:
        payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
    if keyboard:
        payload["reply_markup"] = keyboard
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            r = await client.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload)
        body = r.json()
    except Exception as e:
        return False, f"Telegram unreachable ({type(e).__name__})", None  # never echo the URL: it contains the token
    if body.get("ok"):
        return True, "sent", body["result"]["message_id"]
    return False, f"Telegram refused: {body.get('description', r.status_code)}", None


async def deliver(incident: IncidentRecord, action: CoordinationAction, pre_alert: bool = False) -> Tuple[bool, str, Optional[int]]:
    """
    Returns (delivered, note, telegram_message_id). Never raises; the note is shown to the operator.
    A confirmed dispatch replies to the department's pre-alert and carries the Acknowledge button.
    """
    kind = "pre-alert" if pre_alert else "dispatch"
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        return True, f"Simulated {kind} (Telegram not configured)", None
    chat_env, chat_id = _chat_for(action)
    if not chat_id:
        return False, f"No Telegram chat configured for {action.target_agency} ({chat_env or action.action_type})", None
    keyboard = None if pre_alert else response_keyboard(incident.incident_id, action)
    ok, note, message_id = await _send(token, chat_id, format_message(incident, action, pre_alert),
                                       None if pre_alert else action.pre_alert_message_id, keyboard)
    if ok:
        note = f"{kind.capitalize()} delivered to {action.target_agency} on Telegram (message {message_id})"
    return ok, note, message_id


async def send_note(action: CoordinationAction, text: str) -> Tuple[bool, str]:
    """A short follow-up in the department's chat (e.g. a cancellation), as a reply to the pre-alert."""
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_env, chat_id = _chat_for(action)
    if not token or not chat_id:
        return False, "Telegram not configured"
    ok, note, _ = await _send(token, chat_id, text, action.pre_alert_message_id)
    return ok, ("Sent" if ok else note)


def _busy_units() -> set:
    """Units already out on another open call (simulated availability)."""
    busy = set()
    for inc in db_engine.list_incidents():
        if inc.state.value in ("RESOLUTION_REVIEW", "CLOSED"):
            continue
        for a in inc.coordination_actions:
            if a.unit and a.field_stage in ("ASSIGNED", "EN_ROUTE", "ON_SCENE"):
                busy.add(a.unit)
    return busy


def response_keyboard(incident_id: str, action: CoordinationAction) -> dict:
    """The department's buttons: only the next valid step, plus a status line once they've started."""
    ids = f"{incident_id}:{action.action_id}"
    info = {"text": "❓ Need more info", "callback_data": f"in:{ids}"}
    decline = {"text": "⛔ Cannot respond", "callback_data": f"dq:{ids}"}
    stage = action.field_stage
    rows = []
    if stage:
        parts = [STAGE_TEXT.get(stage, stage)]
        if action.acknowledgment_reference:
            parts[0] += f" by {action.acknowledgment_reference}"
        if action.unit:
            parts.append(f"Unit {action.unit}")
        if stage == "DECLINED" and action.decline_reason:
            parts.append(action.decline_reason)
        rows.append([{"text": "✅ " + " · ".join(parts), "callback_data": "done"}])
    if stage is None:
        rows += [[{"text": "✅ Acknowledge", "callback_data": f"ack:{ids}"}, decline], [info]]
    elif stage == "ACKNOWLEDGED":
        units = UNITS.get(action.action_type, ["Unit-1", "Unit-2"])
        busy = _busy_units()
        free = [u for u in units if u not in busy] or units
        rows.append([{"text": f"🚑 Assign {u}" + (" (busy)" if u in busy else ""), "callback_data": f"un:{ids}:{u}"} for u in free])
        rows.append([decline, info])
    elif stage == "ASSIGNED":
        rows += [[{"text": "🚨 En route", "callback_data": f"st:{ids}:EN_ROUTE"}], [info]]
    elif stage == "EN_ROUTE":
        rows += [[{"text": "📍 On scene", "callback_data": f"st:{ids}:ON_SCENE"}], [info]]
    elif stage == "ON_SCENE":
        rows += [[{"text": "🏁 Completed", "callback_data": f"st:{ids}:COMPLETED"}], [info]]
    return {"inline_keyboard": rows}


def _decline_keyboard(incident_id: str, action_id: str) -> dict:
    ids = f"{incident_id}:{action_id}"
    return {"inline_keyboard": [
        [{"text": f"⛔ {text}", "callback_data": f"dc:{ids}:{code}"}] for code, text in DECLINE_REASONS.items()
    ] + [[{"text": "↩ Back", "callback_data": f"bk:{ids}"}]]}


# on_tap(incident_id, action_id, op, value, who) -> confirmation text; raises if refused.
# op is a stage (ACKNOWLEDGED, ASSIGNED, EN_ROUTE, ON_SCENE, COMPLETED, DECLINED) or INFO.
TapHandler = Callable[[str, str, str, Optional[str], str], Awaitable[str]]


def _parse(data: str):
    """'op:INC:ACT[:value]' -> (op, incident_id, action_id, value). Incident ids contain no ':'."""
    parts = data.split(":")
    if len(parts) < 3:
        return None
    return parts[0], parts[1], parts[2], (":".join(parts[3:]) or None)


async def handle_update(client: httpx.AsyncClient, base: str, update: dict, on_tap: TapHandler) -> None:
    """One Telegram button tap from a department, applied to the incident; the buttons move to the next step."""
    cq = update.get("callback_query")
    if not cq:
        return
    note = ""
    msg = cq.get("message") or {}
    sender = cq.get("from", {})
    who = sender.get("first_name") or sender.get("username") or "department"
    parsed = _parse(str(cq.get("data", "")))

    async def edit(keyboard):
        if msg:
            await client.post(f"{base}/editMessageReplyMarkup", json={
                "chat_id": msg["chat"]["id"], "message_id": msg["message_id"], "reply_markup": keyboard})

    if parsed:
        op, incident_id, action_id, value = parsed
        inc = db_engine.get_incident(incident_id)
        act = next((a for a in inc.coordination_actions if a.action_id == action_id), None) if inc else None
        _, own_chat = _chat_for(act) if act else (None, None)
        if not act:
            note = "This dispatch no longer exists."
        elif own_chat and msg and str(msg.get("chat", {}).get("id")) != str(own_chat):
            note = "This button belongs to another department's group."
        elif op == "dq":
            await edit(_decline_keyboard(incident_id, action_id))
            note = "Why can't you respond?"
        elif op == "bk":
            await edit(response_keyboard(incident_id, act))
        else:
            stage, val = {
                "ack": ("ACKNOWLEDGED", None), "un": ("ASSIGNED", value), "st": (value, None),
                "dc": ("DECLINED", DECLINE_REASONS.get(value or "", "Other reason")), "in": ("INFO", None),
            }.get(op, (None, None))
            if stage:
                try:
                    note = await on_tap(incident_id, action_id, stage, val, who)
                    fresh = db_engine.get_incident(incident_id)
                    fresh_act = next(a for a in fresh.coordination_actions if a.action_id == action_id)
                    if stage != "INFO":
                        await edit(response_keyboard(incident_id, fresh_act))
                except Exception as e:
                    note = f"{'Not acknowledged' if stage == 'ACKNOWLEDGED' else 'Not updated'}: {e}"
    await client.post(f"{base}/answerCallbackQuery", json={"callback_query_id": cq["id"], "text": note[:190]})


async def poll_acknowledgements(on_ack: TapHandler) -> None:
    """Long-polls Telegram for Acknowledge taps for the life of the server (no public URL needed)."""
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        return
    base = f"https://api.telegram.org/bot{token}"
    offset = 0
    async with httpx.AsyncClient(timeout=40) as client:
        while True:
            try:
                r = await client.get(f"{base}/getUpdates", params={"timeout": 30, "offset": offset, "allowed_updates": '["callback_query"]'})
                for update in r.json().get("result", []):
                    offset = update["update_id"] + 1  # advance first so one bad update can't loop forever
                    await handle_update(client, base, update, on_ack)
            except Exception:
                await asyncio.sleep(5)  # network blip or Telegram hiccup: keep polling
