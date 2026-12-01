"""
RESQ FastAPI application.
- Operator dashboard API: needs an operator login (session cookie).
- Caller API (/api/calls/...): public, but each call has its own secret token; a caller only ever sees their own call.
- Live voice calls over a WebSocket (/ws/live/{id}) bridged to Gemini Live.
- Department buttons on Telegram, and live updates over Server-Sent Events.
"""
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass
import asyncio
import csv
import importlib
import io
import json
import os
import statistics
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.agents.coordination_agent import coordination_agent
from backend.agents.reasoning_agent import place_words, reasoning_agent
from backend.agents.voice_agent import voice_agent
from backend.core import events, security
from backend.core.orchestrator import CLOSED_STATES, Conflict, NotFound, STAGE_LABEL, orchestrator
from backend.core.persistence import db_engine
from backend.core.security import require_operator
from backend.models.enums import ActionStatus, VerificationStatus
from backend.models.incident import TimelineEvent
from backend.services import band_service, dispatch_service, live_agent, lyzr_service
from backend.services.gemini_service import transcribe_audio as gemini_transcribe, warm_up as gemini_warm_up
from backend.services.geocoding_service import find_candidates

app = FastAPI(title="RESQ Emergency Intelligence Platform", version="4.1.0", docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(NotFound)
async def _not_found(_: Request, exc: NotFound):
    return JSONResponse({"detail": str(exc)}, status_code=404)


@app.exception_handler(Conflict)
async def _conflict(_: Request, exc: Conflict):
    return JSONResponse({"detail": str(exc)}, status_code=409)


_ALLOWED_ORIGINS = [o.strip() for o in os.getenv(
    "ALLOWED_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware, allow_origins=_ALLOWED_ORIGINS, allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["Content-Type", "X-Caller-Token", "X-Incident-Id"],
)

DISPATCH_MODE = os.getenv("DISPATCH_MODE", "simulation")
ACK_TIMEOUT_S = int(os.getenv("ACK_TIMEOUT_SECONDS", "120"))
UPDATE_NOTE_GAP_S = 20
broadcast_event = events.broadcast

# Background work runs after the response so nobody is kept waiting
_background_tasks = set()


def _spawn(coro):
    task = asyncio.create_task(coro)
    _background_tasks.add(task)  # keep a reference so the task isn't garbage-collected mid-flight
    task.add_done_callback(_background_tasks.discard)


async def _after_intake(incident_id: str, action_ids: List[str]):
    """Map suggestion (~3 s on Nominatim), then pre-alerts, which therefore already carry the suggested map link."""
    try:
        inc = orchestrator.get_incident(incident_id)
        if await _suggest_location(inc):
            await broadcast_event("LOCATION_SUGGESTED", reasoning_agent.evaluate_incident(inc))
        for action_id in action_ids:
            await orchestrator.pre_alert(incident_id, action_id)
        if action_ids:
            await broadcast_event("PRE_ALERT", db_engine.get_incident(incident_id))
    except Exception as e:
        print(f"[after-intake] {incident_id}: {type(e).__name__}: {e}")


async def _after_dispatch(incident_id: str, action_id: str):
    """The Lyzr crew brief follows the dispatch; the dispatch never waits for it."""
    try:
        if await orchestrator.send_handover_brief(incident_id, action_id):
            await broadcast_event("HANDOVER_BRIEF", db_engine.get_incident(incident_id))
    except Exception as e:
        print(f"[after-dispatch] {incident_id}: {type(e).__name__}: {e}")


def _dispatched(inc) -> list:
    return [a for a in inc.coordination_actions
            if a.status in (ActionStatus.SENT, ActionStatus.ACKNOWLEDGED, ActionStatus.ACCEPTED_OR_ASSIGNED)
            and a.field_stage not in ("COMPLETED", "DECLINED")]


async def _notify_update(incident_id: str, text: str):
    """New details reach departments already dispatched, in the same Telegram thread (at most one per 20 s each)."""
    try:
        inc = orchestrator.get_incident(incident_id)
        now = datetime.utcnow()
        for act in _dispatched(inc):
            last = act.last_update_note_at
            if last and (now - datetime.fromisoformat(last)).total_seconds() < UPDATE_NOTE_GAP_S:
                continue
            ok, note = await dispatch_service.send_note(act, f"UPDATE (SIMULATION) {incident_id}: {text[:300]}")
            act.last_update_note_at = now.isoformat()
            db_engine.save_action(act)
            db_engine.save_incident(inc)
            db_engine.log_event(TimelineEvent(
                incident_id=incident_id, event_type="DEPARTMENT_UPDATE_SENT", actor="Dispatch Service",
                summary=f"{act.target_agency}: update {'sent' if ok else 'not sent (' + note + ')'}: {text[:120]}",
                details={"action_id": act.action_id}, is_failure_event=not ok))
    except Exception as e:
        print(f"[notify-update] {incident_id}: {type(e).__name__}: {e}")


NOMINATIM_GAP_S = 1.1  # Nominatim usage policy: at most 1 request per second


async def _suggest_location(inc) -> bool:
    """
    Look up the spoken place and show it as a SUGGESTED (unconfirmed) pin. Returns True if the pin changed.
    Detailed descriptions ("US Consulate, Gemini Flyover") often have no exact map match, so simpler parts are tried too.
    """
    loc = inc.locations.incident_location
    query = loc.search_query
    if loc.verification_status != VerificationStatus.UNCERTAIN or not query or loc.suggested_for == query:
        return False
    parts = [p.strip() for p in query.split(",") if p.strip() and p.strip().lower() not in ("chennai", "tamil nadu", "india")]
    match = None
    for i, attempt in enumerate(list(dict.fromkeys([query] + parts))[:3]):
        if i:
            await asyncio.sleep(NOMINATIM_GAP_S)
        try:
            candidates = await find_candidates(attempt, limit=1)
        except Exception:
            return False  # the map is a convenience; the call carries on without it
        if candidates:
            match = candidates[0]
            break
    keep = match is None and loc.latitude is not None and bool(place_words(query) & place_words(loc.suggested_for))
    orchestrator.suggest_incident_location(inc, query, match, keep_existing=keep)
    return True


async def _run_intake(inc, text: str, language: str):
    """One caller statement through the agents: understand, assess, route (rules), then follow-ups in the background."""
    inc = await voice_agent.process_utterance(inc, text, language)
    inc = reasoning_agent.evaluate_incident(inc)
    new_actions = coordination_agent.auto_propose(inc)
    _spawn(_after_intake(inc.incident_id, [a.action_id for a in new_actions]))
    if _dispatched(inc):
        _spawn(_notify_update(inc.incident_id, f"Caller said: {text}"))
    await broadcast_event("INCIDENT_UPDATED", inc)
    return inc


# ----------------- Request models -----------------

class LoginRequest(BaseModel):
    name: str = Field("Operator", max_length=40)
    password: str = Field(..., max_length=200)

class CreateIncidentRequest(BaseModel):
    category: str = "Other Emergency"
    language: str = "en"

class NewCallRequest(BaseModel):
    language: str = Field("ta", pattern="^(ta|en)$")

class VoiceIntakeRequest(BaseModel):
    transcript: str = Field(..., max_length=security.MAX_STATEMENT_CHARS)
    language: str = "en"

class DisconnectRequest(BaseModel):
    reason: str = Field("Caller network dropped unexpectedly", max_length=200)

class FieldOverrideRequest(BaseModel):
    field_name: str = Field(..., max_length=60)
    new_value: Any
    reason: str = Field(..., max_length=300)

class ProposeActionRequest(BaseModel):
    action_type: str
    target_agency: str
    idempotency_key: Optional[str] = None

class ActionRequest(BaseModel):
    action_id: str

class StageRequest(BaseModel):
    action_id: str
    stage: str
    unit: Optional[str] = Field(None, max_length=40)
    reason: Optional[str] = Field(None, max_length=200)

class ConfirmLocationRequest(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    label: Optional[str] = Field(None, max_length=300)

class CallerLocationRequest(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    accuracy_m: float = Field(ge=0, le=100000)

class MergeRequest(BaseModel):
    target_id: str

class CloseRequest(BaseModel):
    outcome: str
    note: Optional[str] = Field(None, max_length=300)


# ----------------- Pages -----------------

static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")


def _page(name: str) -> HTMLResponse:
    with open(os.path.join(static_dir, name), "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())


def _operator_page(request: Request, name: str):
    return _page(name) if security.operator_from(request) else RedirectResponse(f"/login?next={request.url.path}")


@app.get("/", response_class=HTMLResponse)
async def serve_index(request: Request):
    return _operator_page(request, "index.html")


@app.get("/bridge", response_class=HTMLResponse)
async def serve_bridge(request: Request):
    """The AI phone line: the operator's laptop bridges a phone call to the live voice agent."""
    return _operator_page(request, "bridge.html")


@app.get("/metrics", response_class=HTMLResponse)
async def serve_metrics(request: Request):
    return _operator_page(request, "metrics.html")


@app.get("/login", response_class=HTMLResponse)
async def serve_login():
    return _page("login.html")


@app.get("/caller", response_class=HTMLResponse)
async def serve_caller():
    """Public caller screen (a web call to the AI, or typing as a fallback)."""
    return _page("caller.html")


@app.get("/openapi.json")
async def openapi_schema(operator: str = Depends(require_operator)):
    return app.openapi()


@app.get("/docs", response_class=HTMLResponse)
async def api_docs(operator: str = Depends(require_operator)):
    return get_swagger_ui_html(openapi_url="/openapi.json", title="RESQ API")


# ----------------- Login -----------------

@app.post("/api/login")
async def login(req: LoginRequest, request: Request):
    security.rate_limit("login", request)
    if not security.check_password(req.password):
        raise HTTPException(status_code=401, detail="Wrong password")
    name = req.name.strip() or "Operator"
    resp = JSONResponse({"name": name})
    resp.set_cookie(security.COOKIE, security.make_session(name), max_age=security.SESSION_HOURS * 3600,
                    httponly=True, samesite="lax", secure=security.is_https(request))
    return resp


@app.post("/api/logout")
async def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(security.COOKIE)
    return resp


@app.get("/api/me")
async def me(operator: str = Depends(require_operator)):
    return {"name": operator}


@app.get("/api/health")
async def health_check():
    return {"status": "healthy"}  # public: nothing about calls or keys


@app.get("/api/status")
async def status(operator: str = Depends(require_operator)):
    return {
        "integrations": {
            "gemini": bool(os.getenv("GEMINI_API_KEY")),
            "live_voice": bool(os.getenv("GEMINI_API_KEY")),
            "lyzr": lyzr_service.enabled(),
            "band": band_service.status,
            "telegram": bool(os.getenv("TELEGRAM_BOT_TOKEN")),
        },
        "live_calls": len(live_agent.active_calls),
        "dispatch_mode": DISPATCH_MODE,
    }


# ----------------- Caller API (public; each call has its own token) -----------------

def _caller_check(incident_id: str, token: Optional[str]):
    security.require_caller(incident_id, token)
    return orchestrator.get_incident(incident_id)


@app.post("/api/calls")
async def new_call(req: NewCallRequest, request: Request):
    security.rate_limit("new_call", request)
    if not security.daily.take("calls"):
        raise HTTPException(status_code=503, detail="The demo line has reached today's call limit.")
    inc = orchestrator.create_incident("Other Emergency", req.language)
    token = security.new_caller_token()
    db_engine.set_caller_token(inc.incident_id, security.hash_token(token))
    await broadcast_event("INCIDENT_CREATED", inc)
    return {"incident_id": inc.incident_id, "caller_token": token}


@app.post("/api/calls/{incident_id}/say")
async def caller_say(incident_id: str, req: VoiceIntakeRequest, request: Request, x_caller_token: Optional[str] = Header(None)):
    inc = _caller_check(incident_id, x_caller_token)
    security.rate_limit("statement", request)
    if inc.state in CLOSED_STATES:
        raise HTTPException(status_code=409, detail="This call has ended")
    if len(db_engine.get_turns(incident_id)) >= security.MAX_STATEMENTS_PER_CALL * 2:
        raise HTTPException(status_code=429, detail="This call has too many messages; an operator will follow up.")
    if not req.transcript.strip():
        raise HTTPException(status_code=400, detail="Empty statement")
    inc = await _run_intake(inc, req.transcript, req.language)
    return events.caller_view(inc)


@app.post("/api/calls/{incident_id}/location")
async def caller_shares_location(incident_id: str, req: CallerLocationRequest, x_caller_token: Optional[str] = Header(None)):
    _caller_check(incident_id, x_caller_token)
    inc = orchestrator.set_caller_device_location(incident_id, req.lat, req.lon, req.accuracy_m)
    await broadcast_event("CALLER_LOCATION_SHARED", inc)
    return {"ok": True}


@app.post("/api/calls/{incident_id}/hangup")
async def caller_hangup(incident_id: str, x_caller_token: Optional[str] = Header(None)):
    _caller_check(incident_id, x_caller_token)
    inc = orchestrator.handle_caller_disconnection(incident_id, "Caller hung up")
    await broadcast_event("CALLER_DISCONNECTED", inc)
    return {"ok": True}


@app.get("/api/calls/{incident_id}/stream")
async def caller_stream(incident_id: str, request: Request, token: Optional[str] = Query(None)):
    inc = _caller_check(incident_id, token)
    queue: asyncio.Queue = asyncio.Queue()
    events.caller_queues.setdefault(incident_id, set()).add(queue)
    await queue.put(json.dumps({"event": "SNAPSHOT", "data": events.caller_view(inc)}))

    def close():
        subs = events.caller_queues.get(incident_id, set())
        subs.discard(queue)
        if not subs:
            events.caller_queues.pop(incident_id, None)
    return StreamingResponse(events.stream(request, queue, close), media_type="text/event-stream")


MAX_AUDIO_BYTES = 10 * 1024 * 1024


@app.post("/api/transcribe")
async def transcribe_audio(request: Request, x_caller_token: Optional[str] = Header(None), x_incident_id: Optional[str] = Header(None)):
    """Audio to text for push-to-talk. Operators, or a caller with their call's token."""
    if not security.operator_from(request):
        security.require_caller(x_incident_id or "", x_caller_token)
    security.rate_limit("transcribe", request)
    if int(request.headers.get("content-length") or 0) > MAX_AUDIO_BYTES + 64 * 1024:
        raise HTTPException(status_code=413, detail="Audio too large (10 MB max)")
    form = await request.form()
    audio_file = form.get("audio")
    if not audio_file:
        raise HTTPException(status_code=400, detail="No audio file provided")
    audio_bytes = await audio_file.read()
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="Audio too large (10 MB max)")
    try:
        transcript = await gemini_transcribe(audio_bytes, audio_file.content_type or "audio/webm")
    except Exception as e:
        print(f"[transcribe] {type(e).__name__}: {e}")
        transcript = None
    if not transcript:
        return {"transcript": None, "error": "Transcription unavailable. Please type instead.", "fallback": "manual"}
    return {"transcript": transcript, "source": "gemini_audio"}


# ----------------- Operator API (login required) -----------------

@app.get("/api/incidents")
async def list_incidents(view: str = "all", q: Optional[str] = None, operator: str = Depends(require_operator)):
    incidents = db_engine.list_incidents()
    if view == "open":
        incidents = [i for i in incidents if i.state.value != "CLOSED"]
    elif view == "closed":
        incidents = [i for i in incidents if i.state.value == "CLOSED"]
    if q:
        needle = q.lower()
        incidents = [i for i in incidents if needle in i.incident_id.lower()
                     or needle in i.locations.incident_location.description.lower() or needle in i.category.value.lower()]
    return incidents


@app.post("/api/incidents")
async def create_incident(req: CreateIncidentRequest, operator: str = Depends(require_operator)):
    inc = orchestrator.create_incident(req.category, req.language)
    await broadcast_event("INCIDENT_CREATED", inc)
    return inc


@app.get("/api/incidents/{incident_id}")
async def get_incident(incident_id: str, operator: str = Depends(require_operator)):
    return orchestrator.get_incident(incident_id)


@app.post("/api/incidents/{incident_id}/voice-intake")
async def process_voice_intake(incident_id: str, req: VoiceIntakeRequest, operator: str = Depends(require_operator)):
    return await _run_intake(orchestrator.get_incident(incident_id), req.transcript, req.language)


@app.get("/api/incidents/{incident_id}/conversation")
async def get_conversation(incident_id: str, operator: str = Depends(require_operator)):
    orchestrator.get_incident(incident_id)
    return db_engine.get_turns(incident_id)


@app.post("/api/incidents/{incident_id}/disconnect")
async def simulate_disconnect(incident_id: str, req: DisconnectRequest, operator: str = Depends(require_operator)):
    inc = orchestrator.handle_caller_disconnection(incident_id, req.reason)
    await broadcast_event("CALLER_DISCONNECTED", inc)
    return inc


@app.post("/api/incidents/{incident_id}/acknowledge")
async def operator_acknowledge(incident_id: str, operator: str = Depends(require_operator)):
    inc = orchestrator.operator_acknowledge(incident_id, operator)
    await broadcast_event("OPERATOR_ACKNOWLEDGED", inc)
    return inc


@app.post("/api/incidents/{incident_id}/override-field")
async def override_field(incident_id: str, req: FieldOverrideRequest, operator: str = Depends(require_operator)):
    inc = orchestrator.operator_override_field(incident_id=incident_id, field_name=req.field_name,
                                               new_value=req.new_value, reason=req.reason, operator_id=operator)
    inc = reasoning_agent.evaluate_incident(inc)
    await broadcast_event("FIELD_OVERRIDDEN", inc)
    return inc


@app.post("/api/incidents/{incident_id}/propose-action")
async def propose_coordination_action(incident_id: str, req: ProposeActionRequest, operator: str = Depends(require_operator)):
    inc = orchestrator.get_incident(incident_id)
    action = coordination_agent.create_action_proposal(incident=inc, action_type=req.action_type,
                                                       target_agency=req.target_agency, custom_idempotency_key=req.idempotency_key)
    if action.status == ActionStatus.CREATED and not action.pre_alert_note:
        _spawn(_after_intake(incident_id, [action.action_id]))
    await broadcast_event("ACTION_PROPOSED", db_engine.get_incident(incident_id))
    return action


@app.post("/api/incidents/{incident_id}/approve-action")
async def approve_coordination_action(incident_id: str, req: ActionRequest, operator: str = Depends(require_operator)):
    action = await orchestrator.approve_and_dispatch(incident_id, req.action_id, operator)
    action.is_simulation = (DISPATCH_MODE != "live")
    action.dispatch_mode = DISPATCH_MODE
    db_engine.save_action(action)
    if action.status == ActionStatus.SENT:
        _spawn(_after_dispatch(incident_id, action.action_id))
    await broadcast_event("ACTION_APPROVED", db_engine.get_incident(incident_id))
    return {**action.model_dump(), "_simulation_warning": "SIMULATION: no real dispatch occurred" if action.is_simulation else ""}


@app.post("/api/incidents/{incident_id}/simulate-stage")
async def simulate_stage(incident_id: str, req: StageRequest, operator: str = Depends(require_operator)):
    """The department's next step from the dashboard, for demos without Telegram (marked as simulated)."""
    who = f"{operator} (simulated)"
    if req.stage == "INFO":
        act = orchestrator.department_info_request(incident_id, req.action_id, who)
    else:
        act = orchestrator.record_field_stage(incident_id, req.action_id, req.stage, who, unit=req.unit, reason=req.reason)
    await broadcast_event("DEPARTMENT_UPDATE", db_engine.get_incident(incident_id))
    return act


@app.post("/api/incidents/{incident_id}/simulate-ack")
async def simulate_agency_ack(incident_id: str, req: ActionRequest, operator: str = Depends(require_operator)):
    action = orchestrator.record_agency_acknowledgment(incident_id, req.action_id, f"{operator} (simulated)")
    await broadcast_event("AGENCY_ACKNOWLEDGED", db_engine.get_incident(incident_id))
    return action


@app.get("/api/incidents/{incident_id}/location-candidates")
async def location_candidates(incident_id: str, operator: str = Depends(require_operator)):
    """Map search for the spoken location. Candidates only; the operator confirms one."""
    loc = orchestrator.get_incident(incident_id).locations.incident_location
    if loc.verification_status == VerificationStatus.MISSING:
        return []
    for i, query in enumerate(dict.fromkeys(q for q in (loc.search_query, loc.description) if q)):
        if i:
            await asyncio.sleep(1)
        try:
            candidates = await find_candidates(query)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Map search unavailable ({type(e).__name__})")
        if candidates:
            return candidates
    return []


@app.post("/api/incidents/{incident_id}/confirm-location")
async def confirm_location(incident_id: str, req: ConfirmLocationRequest, operator: str = Depends(require_operator)):
    inc = orchestrator.confirm_incident_location(incident_id, req.lat, req.lon, operator, req.label)
    inc = reasoning_agent.evaluate_incident(inc)
    if _dispatched(inc):
        _spawn(_notify_update(incident_id, f"Location confirmed: {inc.locations.incident_location.description} "
                                           f"https://maps.google.com/?q={req.lat},{req.lon}"))
    await broadcast_event("LOCATION_CONFIRMED", inc)
    return inc


@app.post("/api/incidents/{incident_id}/caller-location")
async def caller_location(incident_id: str, req: CallerLocationRequest, operator: str = Depends(require_operator)):
    inc = orchestrator.set_caller_device_location(incident_id, req.lat, req.lon, req.accuracy_m)
    await broadcast_event("CALLER_LOCATION_SHARED", inc)
    return inc


@app.post("/api/incidents/{incident_id}/merge-into")
async def merge_into(incident_id: str, req: MergeRequest, operator: str = Depends(require_operator)):
    """Operator marks this report as the same emergency as target_id (never automatic)."""
    dup = orchestrator.merge_incident(incident_id, req.target_id, operator)
    for act in dup.coordination_actions:
        if act.status == ActionStatus.CANCELLED and act.pre_alert_message_id:
            ok, note = await dispatch_service.send_note(
                act, f"CANCELLED (SIMULATION): {act.target_agency} is not needed for {incident_id}; "
                     f"it is the same emergency as {req.target_id}.")
            db_engine.log_event(TimelineEvent(
                incident_id=incident_id, event_type="PRE_ALERT_CANCELLED", actor="Dispatch Service",
                summary=f"{act.target_agency}: cancellation {'sent' if ok else 'not sent (' + note + ')'}",
                details={"action_id": act.action_id}, is_failure_event=not ok))
    await broadcast_event("INCIDENT_MERGED", dup)
    return dup


@app.post("/api/incidents/{incident_id}/close")
async def close_incident(incident_id: str, req: CloseRequest, operator: str = Depends(require_operator)):
    inc, tell = orchestrator.close_incident(incident_id, req.outcome, req.note, operator)
    for act in tell:
        what = "Stand down" if act.status == ActionStatus.CANCELLED else "Incident closed by the operator"
        ok, note = await dispatch_service.send_note(
            act, f"CLOSED (SIMULATION) {incident_id}: {what}. Outcome: {req.outcome.replace('_', ' ').lower()}.")
        db_engine.log_event(TimelineEvent(
            incident_id=incident_id, event_type="DEPARTMENT_TOLD_CLOSED", actor="Dispatch Service",
            summary=f"{act.target_agency}: closing note {'sent' if ok else 'not sent (' + note + ')'}",
            details={"action_id": act.action_id}, is_failure_event=not ok))
    await broadcast_event("INCIDENT_CLOSED", orchestrator.get_incident(incident_id))
    return orchestrator.get_incident(incident_id)


@app.post("/api/incidents/{incident_id}/reopen")
async def reopen_incident(incident_id: str, operator: str = Depends(require_operator)):
    inc = orchestrator.reopen_incident(incident_id, operator)
    await broadcast_event("INCIDENT_REOPENED", inc)
    return inc


@app.post("/api/incidents/{incident_id}/human-handled")
async def human_handled(incident_id: str, operator: str = Depends(require_operator)):
    inc = orchestrator.resolve_needs_human(incident_id, operator)
    await broadcast_event("INCIDENT_UPDATED", inc)
    return inc


@app.post("/api/incidents/{incident_id}/retry-ai")
async def retry_ai(incident_id: str, operator: str = Depends(require_operator)):
    """Read the whole call again with the AI, e.g. after Gemini was busy. Operator-verified values are kept."""
    inc = orchestrator.get_incident(incident_id)
    if not inc.raw_transcript.strip():
        raise HTTPException(status_code=409, detail="Nothing has been said on this call yet")
    inc = await voice_agent.reprocess(inc)
    inc = reasoning_agent.evaluate_incident(inc)
    new_actions = coordination_agent.auto_propose(inc)
    _spawn(_after_intake(incident_id, [a.action_id for a in new_actions]))
    await broadcast_event("INCIDENT_UPDATED", inc)
    return inc


@app.get("/api/incidents/{incident_id}/recording")
async def get_recording(incident_id: str, operator: str = Depends(require_operator)):
    path = live_agent.recording_path(orchestrator.get_incident(incident_id).recording_file)
    if not path:
        raise HTTPException(status_code=404, detail="No recording for this call")
    return FileResponse(path, media_type="audio/wav")


@app.get("/api/incidents/{incident_id}/timeline")
async def get_incident_timeline(incident_id: str, operator: str = Depends(require_operator)):
    return db_engine.get_events(incident_id)


@app.get("/api/events/stream")
async def event_stream(request: Request, operator: str = Depends(require_operator)):
    queue: asyncio.Queue = asyncio.Queue()
    events.operator_queues.add(queue)
    return StreamingResponse(events.stream(request, queue, lambda: events.operator_queues.discard(queue)),
                             media_type="text/event-stream")


# ----------------- Metrics and export -----------------

def _seconds(a: Optional[str], b: Optional[str]) -> Optional[float]:
    try:
        return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()
    except (TypeError, ValueError):
        return None


def _median(values: List[float]) -> Optional[float]:
    values = [v for v in values if v is not None and v >= 0]
    return round(statistics.median(values), 1) if values else None


@app.get("/api/metrics")
async def metrics(operator: str = Depends(require_operator)):
    incidents = db_engine.list_incidents()
    by_category: Dict[str, int] = {}
    by_outcome: Dict[str, int] = {}
    first_notice, first_pre_alert, ack_times = [], [], []
    with_speech = fallback = corrections = needs_human = disagreements = 0
    for inc in incidents:
        by_category[inc.category.value] = by_category.get(inc.category.value, 0) + 1
        if inc.outcome:
            by_outcome[inc.outcome] = by_outcome.get(inc.outcome, 0) + 1
        sent = sorted(a.transmitted_at for a in inc.coordination_actions if a.transmitted_at)
        if sent:
            first_notice.append(_seconds(inc.created_at, sent[0]))
        ack_times += [_seconds(a.transmitted_at, a.acknowledged_at) for a in inc.coordination_actions if a.acknowledged_at]
        evts = db_engine.get_events(inc.incident_id)
        types = [e.event_type for e in evts]
        pre = [e.timestamp for e in evts if e.event_type == "PRE_ALERT_SENT"]
        if pre:
            first_pre_alert.append(_seconds(inc.created_at, min(pre)))
        if inc.raw_transcript.strip():
            with_speech += 1
            fallback += "AI_SERVICE_FAILURE" in types
        corrections += types.count("OPERATOR_FIELD_OVERRIDE")
        needs_human += types.count("NEEDS_HUMAN")
        disagreements += bool(inc.second_pass and inc.second_pass.get("disagreements"))
    return {
        "calls": len(incidents),
        "open": sum(i.state.value != "CLOSED" for i in incidents),
        "live_voice_calls": sum(i.call_mode == "live" for i in incidents),
        "by_category": by_category,
        "by_outcome": by_outcome,
        "median_seconds_to_first_pre_alert": _median(first_pre_alert),
        "median_seconds_to_first_dispatch": _median(first_notice),
        "median_seconds_to_acknowledge": _median(ack_times),
        "ai_fallback_rate": round(fallback / with_speech, 2) if with_speech else None,
        "operator_corrections": corrections,
        "needs_human_alerts": needs_human,
        "recording_disagreements": disagreements,
    }


@app.get("/api/export/timeline.csv")
async def export_timeline(operator: str = Depends(require_operator)):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["incident_id", "timestamp_utc", "event_type", "actor", "summary", "is_failure"])
    for inc in db_engine.list_incidents():
        for e in db_engine.get_events(inc.incident_id):
            w.writerow([e.incident_id, e.timestamp, e.event_type, e.actor, e.summary, int(e.is_failure_event)])
    return PlainTextResponse(out.getvalue(), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=resq-timeline.csv"})


# ----------------- Live voice calls -----------------

class _WSBrowser:
    def __init__(self, ws: WebSocket):
        self.ws = ws

    async def recv(self):
        msg = await self.ws.receive()
        if msg.get("type") == "websocket.disconnect":
            return "close", None
        if msg.get("bytes"):
            return "audio", msg["bytes"]
        return "text", msg.get("text") or ""

    async def send_bytes(self, data: bytes):
        try:
            await self.ws.send_bytes(data)
        except Exception:
            pass

    async def send_json(self, data: dict):
        try:
            await self.ws.send_json(data)
        except Exception:
            pass


async def _live_updated(incident_id: str, new_action_ids: List[str], changed: List[str]):
    _spawn(_after_intake(incident_id, new_action_ids))
    inc = orchestrator.get_incident(incident_id)
    material = [c for c in changed if c in ("reported_injuries", "affected_count", "immediate_danger", "location", "category")]
    if material and _dispatched(inc):
        loc = inc.locations.incident_location.description
        hurt = inc.fields["reported_injuries"].current_value if "reported_injuries" in inc.fields else "not stated"
        danger = inc.fields["immediate_danger"].current_value if "immediate_danger" in inc.fields else "not stated"
        _spawn(_notify_update(incident_id, f"New details from the caller. Place: {loc}. Hurt: {hurt}. Danger: {danger}."))
    await broadcast_event("INCIDENT_UPDATED", inc)


async def _live_ended(incident_id: str):
    async def check():
        if await live_agent.second_pass(incident_id) is not None:
            await broadcast_event("SECOND_PASS", orchestrator.get_incident(incident_id))
    _spawn(check())


@app.websocket("/ws/live/{incident_id}")
async def live_call(ws: WebSocket, incident_id: str, token: Optional[str] = None):
    """Audio in and out for one call. The operator's bridge page (login) or the caller's own page (call token)."""
    allowed = security.operator_from(ws) or (token and security.caller_token_ok(incident_id, token))
    if not allowed or not db_engine.get_incident(incident_id):
        await ws.close(code=4403)
        return
    await ws.accept()
    try:
        security.rate_limit("live", ws)
    except HTTPException as e:
        await ws.send_json({"type": "error", "message": e.detail})
        await ws.close()
        return
    if not os.getenv("GEMINI_API_KEY"):
        await ws.send_json({"type": "error", "message": "AI voice is not configured. Please type instead."})
        await ws.close()
        return
    if not live_agent.can_start() or incident_id in live_agent.active_calls:
        await ws.send_json({"type": "error", "message": "All AI lines are busy. Please type instead; an operator will help."})
        await ws.close()
        return
    hooks = {"updated": _live_updated, "broadcast": broadcast_event, "ended": _live_ended}
    await live_agent.LiveCall(incident_id, _WSBrowser(ws), hooks).run()
    try:
        await ws.close()
    except Exception:
        pass


@app.post("/api/incidents/{incident_id}/stop-ai")
async def stop_ai(incident_id: str, operator: str = Depends(require_operator)):
    """The operator takes over: the AI stops talking and the operator handles the call."""
    call = live_agent.active_calls.get(incident_id)
    if call:
        call.stop()
    return {"ok": True, "was_live": bool(call)}


# ----------------- Telegram department buttons -----------------

async def _on_telegram_tap(incident_id: str, action_id: str, stage: str, value: Optional[str], who: str) -> str:
    """A department tapped one of its buttons on the dispatch message."""
    if stage == "INFO":
        act = orchestrator.department_info_request(incident_id, action_id, who)
        await broadcast_event("DEPARTMENT_UPDATE", db_engine.get_incident(incident_id))
        return f"The operator has been asked to send more information to {act.target_agency}."
    act = orchestrator.record_field_stage(
        incident_id, action_id, stage, f"Telegram ({who})" if stage == "ACKNOWLEDGED" else who,
        unit=value if stage == "ASSIGNED" else None, reason=value if stage == "DECLINED" else None)
    await broadcast_event("DEPARTMENT_UPDATE", db_engine.get_incident(incident_id))
    if stage == "ACKNOWLEDGED":
        return f"Acknowledged: {act.target_agency}, incident {incident_id}"
    return f"{STAGE_LABEL[stage]}: {act.target_agency}" + (f" (unit {act.unit})" if stage == "ASSIGNED" else "")


async def _watch_departments():
    """Warns the operator when a department hasn't acknowledged a confirmed dispatch in time."""
    while True:
        await asyncio.sleep(15)
        try:
            now = datetime.utcnow()
            for inc in db_engine.list_incidents():
                if inc.state in CLOSED_STATES:
                    continue
                for act in inc.coordination_actions:
                    age = _seconds(act.transmitted_at, now.isoformat())
                    if act.status == ActionStatus.SENT and not act.no_response_warned and age and age > ACK_TIMEOUT_S:
                        orchestrator.mark_no_response(inc.incident_id, act.action_id, int(age))
                        await broadcast_event("NO_RESPONSE", orchestrator.get_incident(inc.incident_id))
        except Exception as e:
            print(f"[watch-departments] {type(e).__name__}: {e}")


@app.on_event("startup")
async def startup_event():
    security.operator_password()  # prints a generated password if none is configured
    live_agent.delete_old_recordings()
    app.state.telegram_task = asyncio.create_task(dispatch_service.poll_acknowledgements(_on_telegram_tap))
    app.state.band_task = asyncio.create_task(band_service.run())
    app.state.watch_task = asyncio.create_task(_watch_departments())
    if os.getenv("GEMINI_API_KEY"):
        await asyncio.to_thread(importlib.import_module, "google.genai")
        _spawn(gemini_warm_up())


@app.on_event("shutdown")
async def shutdown_event():
    for name in ("telegram_task", "band_task", "watch_task"):
        task = getattr(app.state, name, None)
        if task:
            task.cancel()
    for call in list(live_agent.active_calls.values()):
        call.stop()
