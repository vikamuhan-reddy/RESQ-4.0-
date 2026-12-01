"""
RESQ live updates (Server-Sent Events).
Operators get every incident in full. A caller's page gets only their own call, and only what a caller
should see: the next question and the status of help. Never another caller's data.
"""
import asyncio
import json
from datetime import datetime
from typing import Any, Dict, Set

operator_queues: Set[asyncio.Queue] = set()
caller_queues: Dict[str, Set[asyncio.Queue]] = {}

CLOSED = ("RESOLUTION_REVIEW", "CLOSED")


def _plain(data: Any) -> Dict[str, Any]:
    return data.model_dump(mode="json") if hasattr(data, "model_dump") else data


def caller_view(data: Any) -> Dict[str, Any]:
    """What the caller's screen may show about their own call."""
    d = _plain(data)
    queue = d.get("follow_up_queue") or []
    return {
        "incident_id": d.get("incident_id"),
        "closed": d.get("state") in CLOSED,
        "merged": bool(d.get("is_merged")),  # no other incident IDs leave the server
        "live_status": d.get("live_status"),
        "help": [
            {
                "action_type": a.get("action_type"),
                "agency": a.get("target_agency"),
                "status": a.get("status"),
                "stage": a.get("field_stage"),
                "pre_alerted": bool(a.get("pre_alert_note")),
            }
            for a in d.get("coordination_actions") or [] if a.get("status") != "CANCELLED"
        ],
        "question": {"text": queue[0].get("question_text"), "language": queue[0].get("language")} if queue else None,
    }


async def broadcast(event_type: str, data: Any):
    d = _plain(data) if data is not None else {}
    now = datetime.utcnow().isoformat()
    message = json.dumps({"event": event_type, "data": d, "timestamp": now}, default=str)
    for q in list(operator_queues):
        await q.put(message)
    incident_id = d.get("incident_id") if isinstance(d, dict) else None
    if incident_id and caller_queues.get(incident_id) and "follow_up_queue" in d:
        caller_message = json.dumps({"event": event_type, "data": caller_view(d), "timestamp": now}, default=str)
        for q in list(caller_queues[incident_id]):
            await q.put(caller_message)


async def stream(request, queue: asyncio.Queue, on_close):
    """Yields SSE lines until the browser goes away."""
    try:
        yield f"data: {json.dumps({'event': 'CONNECTED', 'timestamp': datetime.utcnow().isoformat()})}\n\n"
        while not await request.is_disconnected():
            try:
                message = await asyncio.wait_for(queue.get(), timeout=15)
                yield f"data: {message}\n\n"
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"  # also lets us notice a closed browser
    except asyncio.CancelledError:
        pass
    finally:
        on_close()
