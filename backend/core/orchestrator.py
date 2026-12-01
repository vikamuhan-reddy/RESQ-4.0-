"""
RESQ 4.0 Central Orchestration & Safety Engine
The authoritative controller enforcing state transitions, authorization policies,
safety constraints, failure continuity, and human-in-the-loop governance.
"""
from typing import Dict, Any, List, Optional
from datetime import datetime

from backend.models.incident import (
    IncidentRecord,
    TimelineEvent,
    FieldProvenance,
    ProvenanceHistory,
    CoordinationAction,
    LocationRecord
)
from backend.models.enums import (
    IncidentState,
    VerificationStatus,
    ProvenanceSource,
    ActionStatus,
    ConnectionState,
    IncidentCategory
)
from backend.core.persistence import db_engine
from backend.services import dispatch_service, lyzr_service

class NotFound(Exception):
    """Maps to HTTP 404."""

class Conflict(Exception):
    """Maps to HTTP 409: the request is illegal in the current state."""

CLOSED_STATES = (IncidentState.RESOLUTION_REVIEW, IncidentState.CLOSED)

# Valid allowed state transitions
VALID_TRANSITIONS: Dict[IncidentState, List[IncidentState]] = {
    IncidentState.RECEIVED: [IncidentState.INFORMATION_GATHERING, IncidentState.OPERATOR_REVIEW, IncidentState.ESCALATION_PENDING],
    IncidentState.INFORMATION_GATHERING: [IncidentState.VALIDATION, IncidentState.OPERATOR_REVIEW, IncidentState.ESCALATION_PENDING],
    IncidentState.VALIDATION: [IncidentState.OPERATOR_REVIEW, IncidentState.ESCALATION_PENDING],
    IncidentState.OPERATOR_REVIEW: [IncidentState.ESCALATION_PENDING, IncidentState.ESCALATION_SENT, IncidentState.RESOLUTION_REVIEW, IncidentState.CLOSED],
    IncidentState.ESCALATION_PENDING: [IncidentState.ESCALATION_SENT, IncidentState.OPERATOR_REVIEW],
    IncidentState.ESCALATION_SENT: [IncidentState.ACKNOWLEDGED, IncidentState.OPERATOR_REVIEW],
    IncidentState.ACKNOWLEDGED: [IncidentState.ASSIGNED, IncidentState.ACTIVE_MONITORING],
    IncidentState.ASSIGNED: [IncidentState.ACTIVE_MONITORING, IncidentState.RESOLUTION_REVIEW],
    IncidentState.ACTIVE_MONITORING: [IncidentState.RESOLUTION_REVIEW, IncidentState.OPERATOR_REVIEW],
    IncidentState.RESOLUTION_REVIEW: [IncidentState.CLOSED, IncidentState.ACTIVE_MONITORING],
    IncidentState.CLOSED: [IncidentState.OPERATOR_REVIEW] # Allow reopening
}

class OrchestrationEngine:
    def create_incident(self, category_str: str = "Road Accident", language: str = "en") -> IncidentRecord:
        matched_category = IncidentCategory.ROAD_ACCIDENT
        for cat in IncidentCategory:
            if cat.value.lower() == category_str.lower() or cat.name.lower() == category_str.lower():
                matched_category = cat
                break
        incident = IncidentRecord(category=matched_category, language=language)
        incident = db_engine.save_incident(incident)
        
        evt = TimelineEvent(
            incident_id=incident.incident_id,
            event_type="INTAKE_INITIATED",
            actor="Central Orchestration Engine",
            summary=f"New emergency incident initialized with ID: {incident.incident_id}",
            details={"language": language, "initial_state": incident.state.value}
        )
        db_engine.log_event(evt)
        return incident

    def get_incident(self, incident_id: str) -> IncidentRecord:
        incident = db_engine.get_incident(incident_id)
        if not incident:
            raise NotFound(f"Incident {incident_id} not found")
        return incident

    def can_advance(self, incident: IncidentRecord, new_state: IncidentState) -> bool:
        return new_state in VALID_TRANSITIONS.get(incident.state, [])

    def advance(self, incident: IncidentRecord, new_state: IncidentState, actor: str, reason: str) -> None:
        """The only place incident.state changes. Logs the change; the caller saves the incident."""
        if incident.state == new_state:
            return
        if not self.can_advance(incident, new_state):
            raise Conflict(f"Illegal state transition {incident.state.value} -> {new_state.value}")
        old = incident.state
        incident.state = new_state
        db_engine.log_event(TimelineEvent(
            incident_id=incident.incident_id,
            event_type="STATE_CHANGE",
            actor=actor,
            summary=f"State {old.value} -> {new_state.value}: {reason}",
            details={"from_state": old.value, "to_state": new_state.value, "reason": reason}
        ))

    def handle_caller_disconnection(self, incident_id: str, reason: str = "Abrupt line termination detected") -> IncidentRecord:
        """
        Core Innovation: A communication failure is an incident event, NEVER an incident termination.
        Persists available data, marks interruption, alerts human operator.
        """
        incident = self.get_incident(incident_id)
        
        incident.connection_state = ConnectionState.DISCONNECTED
        
        # Check if incident location is still uncertain or missing
        if incident.locations.incident_location.verification_status in [VerificationStatus.MISSING, VerificationStatus.UNCERTAIN]:
            incident.reasoning.missing_critical_fields.append("Exact Incident Location (Call Interrupted)")
            
        incident.reasoning.operator_action_recommendations.append("URGENT: Caller disconnected prematurely. Operator review and cross-referencing required.")
        
        # Safely transition to OPERATOR_REVIEW so human operator has immediate review control
        if incident.state in [IncidentState.RECEIVED, IncidentState.INFORMATION_GATHERING, IncidentState.VALIDATION, IncidentState.ESCALATION_PENDING]:
            self.advance(incident, IncidentState.OPERATOR_REVIEW, "Continuity Engine (Disconnection Handler)", reason)
            
        db_engine.save_incident(incident)
        
        evt = TimelineEvent(
            incident_id=incident_id,
            event_type="COMMUNICATION_INTERRUPTION",
            actor="Continuity Engine (Disconnection Handler)",
            summary="Caller disconnected. State persisted; incomplete intake flagged for Operator Review.",
            details={"reason": reason, "missing_fields": incident.reasoning.missing_critical_fields},
            is_failure_event=True
        )
        db_engine.log_event(evt)
        return incident

    def handle_ai_service_failure(self, incident: IncidentRecord, agent_name: str, error_msg: str) -> IncidentRecord:
        """
        Gracefully absorbs AI timeouts or crashes without terminating incident.
        Takes the caller's incident object so it can't save over in-flight changes with a stale copy.
        """
        error_msg = error_msg[:300]
        incident.ai_fallback = True
        incident.reasoning.uncertain_fields.append(f"AI Service Failure ({agent_name})")
        incident.reasoning.operator_action_recommendations.append(f"Manual operator verification needed due to {agent_name} failure.")
        if self.can_advance(incident, IncidentState.OPERATOR_REVIEW):
            self.advance(incident, IncidentState.OPERATOR_REVIEW, "Continuity Engine (Agent Watchdog)", f"{agent_name} failed")
        db_engine.save_incident(incident)
        
        evt = TimelineEvent(
            incident_id=incident.incident_id,
            event_type="AI_SERVICE_FAILURE",
            actor="Continuity Engine (Agent Watchdog)",
            summary=f"{agent_name} encountered an error: {error_msg}. Preserving record and escalating to Operator.",
            details={"agent": agent_name, "error": error_msg},
            is_failure_event=True
        )
        db_engine.log_event(evt)
        return incident

    def operator_override_field(
        self,
        incident_id: str,
        field_name: str,
        new_value: Any,
        reason: str,
        operator_id: str = "Operator-1"
    ) -> IncidentRecord:
        """
        Allows human operator to correct or verify extracted information with full audit provenance.
        """
        incident = self.get_incident(incident_id)
        
        now = datetime.utcnow().isoformat()
        
        if field_name in incident.fields:
            existing = incident.fields[field_name]
            # Record in history
            existing.history.append(ProvenanceHistory(
                timestamp=now,
                previous_value=existing.current_value,
                updated_by=operator_id,
                reason=reason
            ))
            existing.current_value = new_value
            existing.source = ProvenanceSource.OPERATOR_OVERRIDE
            existing.verification_status = VerificationStatus.INDEPENDENTLY_VERIFIED
            existing.confidence = 1.0
        else:
            # New field entered by operator
            incident.fields[field_name] = FieldProvenance(
                field_name=field_name,
                current_value=new_value,
                original_value=None,
                source=ProvenanceSource.OPERATOR_OVERRIDE,
                timestamp=now,
                confidence=1.0,
                verification_status=VerificationStatus.INDEPENDENTLY_VERIFIED,
                extraction_method=f"Direct Operator Verification ({operator_id})"
            )
            
        incident.updated_at = now
        db_engine.save_incident(incident)
        
        evt = TimelineEvent(
            incident_id=incident_id,
            event_type="OPERATOR_FIELD_OVERRIDE",
            actor=operator_id,
            summary=f"Operator verified/overrode '{field_name}' to '{new_value}'",
            details={"field": field_name, "new_value": new_value, "reason": reason}
        )
        db_engine.log_event(evt)
        return incident

    def suggest_incident_location(self, incident: IncidentRecord, query: str, match: Optional[Dict[str, Any]], keep_existing: bool = False) -> None:
        """
        A map-search guess for the spoken place: a SUGGESTED pin, still UNCERTAIN until an operator confirms.
        No match: keep the current pin if the caller only refined the same place, otherwise clear it.
        """
        loc = incident.locations.incident_location
        loc.suggested_for = query
        if keep_existing:
            pass
        elif match:
            loc.latitude, loc.longitude = match["lat"], match["lon"]
            loc.precision = "Suggested by map search (not confirmed)"
            loc.notes = f"Map search matched: {match['name']}. Confirm before relying on it."
        else:
            loc.latitude = loc.longitude = None
            loc.precision = "Caller's words (no map match)"
            loc.notes = f"No map match for '{query}'. Use Find on map or click the map."
        db_engine.save_incident(incident)

    def confirm_incident_location(self, incident_id: str, lat: float, lon: float, operator_id: str, label: Optional[str] = None) -> IncidentRecord:
        """The only way an incident gets a map pin: an operator confirms the point."""
        incident = self.get_incident(incident_id)
        old = incident.locations.incident_location
        incident.locations.incident_location = LocationRecord(
            description=old.description if old.verification_status != VerificationStatus.MISSING else (label or "Operator-placed pin"),
            latitude=lat,
            longitude=lon,
            source=ProvenanceSource.OPERATOR_OVERRIDE,
            timestamp=datetime.utcnow().isoformat(),
            precision="Operator-confirmed pin",
            verification_status=VerificationStatus.INDEPENDENTLY_VERIFIED,
            confidence=1.0,
            notes=f"Confirmed by {operator_id}" + (f" as {label}" if label else ""),
            search_query=old.search_query,
        )
        db_engine.save_incident(incident)
        db_engine.log_event(TimelineEvent(
            incident_id=incident_id,
            event_type="OPERATOR_LOCATION_CONFIRMED",
            actor=operator_id,
            summary=f"Confirmed incident location at {lat:.5f}, {lon:.5f}" + (f" ({label})" if label else ""),
            details={"previous": old.description, "previous_status": old.verification_status.value, "lat": lat, "lon": lon}
        ))
        return incident

    def set_caller_device_location(self, incident_id: str, lat: float, lon: float, accuracy_m: float) -> IncidentRecord:
        """Location shared by the caller's device. Describes the caller, not necessarily the incident."""
        incident = self.get_incident(incident_id)
        incident.locations.caller_location = LocationRecord(
            description=f"Caller's device location (±{accuracy_m:.0f} m)",
            latitude=lat,
            longitude=lon,
            source=ProvenanceSource.DEVICE_GPS,
            timestamp=datetime.utcnow().isoformat(),
            precision=f"Device GPS ±{accuracy_m:.0f} m",
            verification_status=VerificationStatus.CALLER_REPORTED,
            confidence=0.9 if accuracy_m <= 100 else 0.5,
            notes="Shared by the caller's device; not independently verified.",
        )
        db_engine.save_incident(incident)
        db_engine.log_event(TimelineEvent(
            incident_id=incident_id, event_type="CALLER_LOCATION_SHARED", actor="Caller device",
            summary=f"Caller's device shared its location (±{accuracy_m:.0f} m)",
            details={"lat": lat, "lon": lon, "accuracy_m": accuracy_m}
        ))
        return incident

    def merge_incident(self, duplicate_id: str, target_id: str, operator_id: str) -> IncidentRecord:
        """
        An operator decides two reports are the same emergency (never automatic). The duplicate's
        pending dispatches are cancelled so the emergency is not dispatched twice; its report is kept on the target.
        """
        if duplicate_id == target_id:
            raise Conflict("Cannot merge an incident into itself")
        dup, target = self.get_incident(duplicate_id), self.get_incident(target_id)
        if dup.is_merged:
            raise Conflict(f"{duplicate_id} is already merged into {dup.merged_into_id}")
        if target.is_merged:
            raise Conflict(f"{target_id} is itself merged into {target.merged_into_id}; merge into that one")

        cancelled, already_sent = [], []
        for act in dup.coordination_actions:
            if act.status in (ActionStatus.CREATED, ActionStatus.FAILED):
                act.status = ActionStatus.CANCELLED
                act.delivery_note = f"Cancelled: same emergency as {target_id}"
                db_engine.save_action(act)
                cancelled.append(act.target_agency)
            elif act.status != ActionStatus.CANCELLED:
                already_sent.append(act.target_agency)
        dup.is_merged = True
        dup.merged_into_id = target_id
        dup.operator_notes.append(f"Merged into {target_id} by {operator_id}")
        target.operator_notes.append(f"Second report {duplicate_id}: {dup.raw_transcript[:300]}")
        db_engine.save_incident(dup)
        db_engine.save_incident(target)

        db_engine.log_event(TimelineEvent(
            incident_id=duplicate_id, event_type="INCIDENT_MERGED", actor=operator_id,
            summary=f"Merged into {target_id} (same emergency). Cancelled pending dispatch: {', '.join(cancelled) or 'none'}"
                    + (f". Already sent, not undone: {', '.join(already_sent)}" if already_sent else ""),
            details={"target": target_id, "cancelled": cancelled, "already_sent": already_sent}
        ))
        db_engine.log_event(TimelineEvent(
            incident_id=target_id, event_type="DUPLICATE_REPORT_MERGED", actor=operator_id,
            summary=f"Second report {duplicate_id} merged into this incident",
            details={"duplicate": duplicate_id}
        ))
        return dup

    def operator_acknowledge(self, incident_id: str, operator_id: str = "Operator-1") -> IncidentRecord:
        incident = self.get_incident(incident_id)
        
        incident.operator_acknowledged = True
        incident.assigned_operator = operator_id
        if incident.state in (IncidentState.RECEIVED, IncidentState.VALIDATION):
            self.advance(incident, IncidentState.OPERATOR_REVIEW, operator_id, "Operator acknowledged")
            
        db_engine.save_incident(incident)
        
        evt = TimelineEvent(
            incident_id=incident_id,
            event_type="OPERATOR_ACKNOWLEDGED",
            actor=operator_id,
            summary=f"Incident acknowledged and assigned to {operator_id}",
            details={"operator_id": operator_id}
        )
        db_engine.log_event(evt)
        return incident

    def _find_action(self, incident: IncidentRecord, action_id: str) -> CoordinationAction:
        for act in incident.coordination_actions:
            if act.action_id == action_id:
                return act
        raise NotFound(f"Action {action_id} not found on incident {incident.incident_id}")

    def operator_approve_action(self, incident_id: str, action_id: str, operator_id: str = "Operator-1") -> CoordinationAction:
        """
        Human authorization. Marks the action QUEUED; it only becomes SENT once delivery succeeds.
        A FAILED action can be approved again (retry).
        """
        incident = self.get_incident(incident_id)
        target_action = self._find_action(incident, action_id)
        if incident.state in CLOSED_STATES:
            raise Conflict(f"Incident {incident_id} is {incident.state.value}; cannot dispatch")
        if incident.is_merged:
            raise Conflict(f"Incident {incident_id} was merged into {incident.merged_into_id}; dispatch from that incident")
        if target_action.status not in (ActionStatus.CREATED, ActionStatus.FAILED):
            raise Conflict(f"Action {action_id} is already {target_action.status.value}")

        if target_action.status == ActionStatus.FAILED:
            target_action.retry_count += 1
        target_action.operator_approved = True
        target_action.operator_id = operator_id
        target_action.status = ActionStatus.QUEUED
        db_engine.save_incident(incident)
        db_engine.save_action(target_action)

        db_engine.log_event(TimelineEvent(
            incident_id=incident_id,
            event_type="COORDINATION_APPROVED",
            actor=operator_id,
            summary=f"Operator approved dispatch of '{target_action.action_type}' to '{target_action.target_agency}'",
            details={"action_id": target_action.action_id, "agency": target_action.target_agency, "attempt": target_action.retry_count + 1}
        ))
        return target_action

    def record_delivery(self, incident_id: str, action_id: str, delivered: bool, note: str) -> CoordinationAction:
        """The system never assumes a dispatch went out: SENT only on confirmed delivery, otherwise FAILED."""
        incident = self.get_incident(incident_id)
        act = self._find_action(incident, action_id)
        act.delivery_note = note
        if delivered:
            act.status = ActionStatus.SENT
            act.transmitted_at = datetime.utcnow().isoformat()
            # A second department's dispatch must not move the incident backwards
            if self.can_advance(incident, IncidentState.ESCALATION_SENT):
                self.advance(incident, IncidentState.ESCALATION_SENT, act.operator_id or "Operator", f"Dispatched {act.action_type}")
        else:
            act.status = ActionStatus.FAILED
            incident.reasoning.operator_action_recommendations.append(
                f"Dispatch to {act.target_agency} failed ({note}). Retry or call the department directly."
            )
        db_engine.save_incident(incident)
        db_engine.save_action(act)
        db_engine.log_event(TimelineEvent(
            incident_id=incident_id,
            event_type="DISPATCH_DELIVERED" if delivered else "DISPATCH_FAILED",
            actor="Dispatch Service",
            summary=f"{act.target_agency}: {note}",
            details={"action_id": act.action_id, "delivered": delivered},
            is_failure_event=not delivered
        ))
        return act

    async def approve_and_dispatch(self, incident_id: str, action_id: str, operator_id: str = "Operator-1") -> CoordinationAction:
        action = self.operator_approve_action(incident_id, action_id, operator_id)
        delivered, note, _ = await dispatch_service.deliver(self.get_incident(incident_id), action)
        return self.record_delivery(incident_id, action_id, delivered, note)

    async def send_handover_brief(self, incident_id: str, action_id: str) -> bool:
        """
        After a confirmed dispatch: the Lyzr agent writes a crew brief, sent as a follow-up in the
        department's thread and kept on the timeline. Returns True if a brief was produced.
        """
        if not lyzr_service.enabled():
            return False
        incident = self.get_incident(incident_id)
        act = self._find_action(incident, action_id)
        transcript = "\n".join(f"{'Caller' if t['speaker'] == 'caller' else 'RESQ'}: {t['text']}" for t in db_engine.get_turns(incident_id))
        try:
            brief = await lyzr_service.handover_brief(incident_id, dispatch_service.format_message(incident, act), transcript)
        except Exception as e:
            brief, error = None, type(e).__name__
        else:
            error = None if brief else "empty reply"
        if not brief:
            db_engine.log_event(TimelineEvent(
                incident_id=incident_id, event_type="HANDOVER_BRIEF_FAILED", actor="Lyzr Handover Agent",
                summary=f"No crew brief for {act.target_agency} ({error}); the dispatch itself went out",
                details={"action_id": action_id}, is_failure_event=True,
            ))
            return False
        sent, note = await dispatch_service.send_note(act, f"RESQ HANDOVER BRIEF (AI-written by Lyzr agent, check against the dispatch)\n{brief}")
        db_engine.log_event(TimelineEvent(
            incident_id=incident_id, event_type="HANDOVER_BRIEF", actor="Lyzr Handover Agent",
            summary=f"Crew brief for {act.target_agency}: {brief}",
            details={"action_id": action_id, "telegram": note if sent else f"not sent ({note})"},
        ))
        return True

    async def pre_alert(self, incident_id: str, action_id: str) -> CoordinationAction:
        """Heads-up to the department as soon as the call is routed. Not a dispatch: the operator still confirms."""
        act = self._find_action(self.get_incident(incident_id), action_id)
        if act.pre_alert_note or act.status != ActionStatus.CREATED:
            return act
        delivered, note, message_id = await dispatch_service.deliver(self.get_incident(incident_id), act, pre_alert=True)
        incident = self.get_incident(incident_id)  # re-read: the operator may have acted while we were sending
        act = self._find_action(incident, action_id)
        act.pre_alert_note, act.pre_alert_message_id = note, message_id
        db_engine.save_incident(incident)
        db_engine.save_action(act)
        db_engine.log_event(TimelineEvent(
            incident_id=incident_id,
            event_type="PRE_ALERT_SENT" if delivered else "PRE_ALERT_FAILED",
            actor="Dispatch Service",
            summary=f"{act.target_agency}: {note}",
            details={"action_id": action_id},
            is_failure_event=not delivered
        ))
        return act

    def record_agency_acknowledgment(self, incident_id: str, action_id: str, responder_ref: str = "DISPATCH-UNIT-704") -> CoordinationAction:
        """
        Simulates agency response lifecycle: SENT -> ACKNOWLEDGED -> ASSIGNED
        """
        act = self._find_action(self.get_incident(incident_id), action_id)
        if not act.operator_approved or act.status != ActionStatus.SENT:
            raise Conflict(f"Action {action_id} must be operator-approved and SENT before an agency can acknowledge it (status: {act.status.value})")
        return self.record_field_stage(incident_id, action_id, "ACKNOWLEDGED", responder_ref)

    # ----------------- The department's own response (Telegram buttons) -----------------

    def record_field_stage(self, incident_id: str, action_id: str, stage: str, who: str,
                           unit: Optional[str] = None, reason: Optional[str] = None) -> CoordinationAction:
        """
        One step of a department's response, in order: Acknowledged -> Unit assigned -> En route -> On scene
        -> Completed, or Cannot respond. A repeated or out-of-order tap is refused.
        """
        incident = self.get_incident(incident_id)
        act = self._find_action(incident, action_id)
        if act.status not in (ActionStatus.SENT, ActionStatus.ACKNOWLEDGED, ActionStatus.ACCEPTED_OR_ASSIGNED):
            raise Conflict(f"{act.target_agency} has no confirmed dispatch to respond to (status: {act.status.value})")
        if stage not in FIELD_NEXT.get(act.field_stage, []):
            done = STAGE_LABEL.get(act.field_stage, "waiting")
            raise Conflict(f"{act.target_agency} is already at '{done}'; '{STAGE_LABEL.get(stage, stage)}' isn't the next step")
        now = datetime.utcnow().isoformat()
        act.field_stage = stage
        act.stage_times[stage] = now
        summary = f"{act.target_agency}: {STAGE_LABEL[stage]} ({who})"
        event_type = f"DEPARTMENT_{stage}"
        failure = False

        if stage == "ACKNOWLEDGED":
            act.status = ActionStatus.ACKNOWLEDGED
            act.acknowledged_at = now
            act.acknowledgment_reference = who
            event_type = "AGENCY_ACKNOWLEDGED"
            summary = f"Agency '{act.target_agency}' acknowledged dispatch with ref: {who}"
            if self.can_advance(incident, IncidentState.ACKNOWLEDGED):
                self.advance(incident, IncidentState.ACKNOWLEDGED, act.target_agency, f"ACK ref {who}")
        elif stage == "ASSIGNED":
            act.unit = unit or "Unit"
            act.status = ActionStatus.ACCEPTED_OR_ASSIGNED
            act.assigned_at = now
            summary = f"{act.target_agency}: unit {act.unit} assigned ({who})"
            if self.can_advance(incident, IncidentState.ASSIGNED):
                self.advance(incident, IncidentState.ASSIGNED, act.target_agency, f"Unit {act.unit} assigned")
        elif stage in ("EN_ROUTE", "ON_SCENE"):
            if self.can_advance(incident, IncidentState.ACTIVE_MONITORING):
                self.advance(incident, IncidentState.ACTIVE_MONITORING, act.target_agency, STAGE_LABEL[stage])
        elif stage == "COMPLETED":
            active = [a for a in incident.coordination_actions if a.status != ActionStatus.CANCELLED and a.operator_approved]
            if active and all(a.field_stage == "COMPLETED" for a in active):
                incident.reasoning.operator_action_recommendations.append(
                    "Every dispatched department reports Completed. Review the call and close it.")
        elif stage == "DECLINED":
            act.decline_reason = reason or "No reason given"
            failure = True
            summary = f"{act.target_agency} cannot respond: {act.decline_reason} ({who})"
            self._flag(incident, f"{act.target_agency} cannot respond ({act.decline_reason}). Reassign or call them directly.")

        db_engine.save_incident(incident)
        db_engine.save_action(act)
        db_engine.log_event(TimelineEvent(
            incident_id=incident_id, event_type=event_type, actor=act.target_agency, summary=summary,
            details={"action_id": action_id, "stage": stage, "unit": act.unit, "ref": who, "reason": reason},
            is_failure_event=failure,
        ))
        return act

    def department_info_request(self, incident_id: str, action_id: str, who: str) -> CoordinationAction:
        incident = self.get_incident(incident_id)
        act = self._find_action(incident, action_id)
        act.info_requested_at = datetime.utcnow().isoformat()
        self._flag(incident, f"{act.target_agency} asks for more information about this incident.")
        db_engine.save_incident(incident)
        db_engine.save_action(act)
        db_engine.log_event(TimelineEvent(
            incident_id=incident_id, event_type="DEPARTMENT_INFO_REQUEST", actor=act.target_agency,
            summary=f"{act.target_agency} asks for more information ({who})", details={"action_id": action_id},
            is_failure_event=True,
        ))
        return act

    def mark_no_response(self, incident_id: str, action_id: str, after_s: int) -> CoordinationAction:
        incident = self.get_incident(incident_id)
        act = self._find_action(incident, action_id)
        act.no_response_warned = True
        self._flag(incident, f"{act.target_agency} has not acknowledged after {after_s // 60} min {after_s % 60} s. Call them directly.")
        db_engine.save_incident(incident)
        db_engine.save_action(act)
        db_engine.log_event(TimelineEvent(
            incident_id=incident_id, event_type="NO_RESPONSE", actor="Dispatch Service",
            summary=f"{act.target_agency} has not acknowledged the dispatch after {after_s} s",
            details={"action_id": action_id}, is_failure_event=True,
        ))
        return act

    # ----------------- A human is needed -----------------

    def _flag(self, incident: IncidentRecord, reason: str):
        incident.needs_human = True
        incident.needs_human_reason = reason
        incident.reasoning.operator_action_recommendations.append(reason)

    def flag_needs_human(self, incident: IncidentRecord, reason: str, actor: str = "Voice Agent") -> IncidentRecord:
        """The AI can't go on safely by itself: alert the operator (the caller is never left alone)."""
        self._flag(incident, reason)
        db_engine.save_incident(incident)
        db_engine.log_event(TimelineEvent(
            incident_id=incident.incident_id, event_type="NEEDS_HUMAN", actor=actor,
            summary=f"Operator needed: {reason}", details={"reason": reason}, is_failure_event=True,
        ))
        return incident

    def resolve_needs_human(self, incident_id: str, operator_id: str) -> IncidentRecord:
        incident = self.get_incident(incident_id)
        reason = incident.needs_human_reason
        incident.needs_human = False
        incident.needs_human_reason = None
        db_engine.save_incident(incident)
        db_engine.log_event(TimelineEvent(
            incident_id=incident_id, event_type="OPERATOR_TOOK_OVER", actor=operator_id,
            summary=f"Operator handled the alert: {reason or 'no reason recorded'}", details={},
        ))
        return incident

    # ----------------- Finishing the call -----------------

    def close_incident(self, incident_id: str, outcome: str, note: Optional[str], operator_id: str):
        """
        Operator closes the call with an outcome. Departments not yet sent are cancelled.
        Returns (incident, actions whose department should be told).
        """
        if outcome not in OUTCOMES:
            raise Conflict(f"Unknown outcome '{outcome}'. Use one of: {', '.join(OUTCOMES)}")
        incident = self.get_incident(incident_id)
        if incident.state == IncidentState.CLOSED:
            raise Conflict(f"Incident {incident_id} is already closed")
        tell = []
        for act in incident.coordination_actions:
            if act.status in (ActionStatus.CREATED, ActionStatus.QUEUED, ActionStatus.FAILED, ActionStatus.RETRY_SCHEDULED):
                act.status = ActionStatus.CANCELLED
                db_engine.save_action(act)
                if act.pre_alert_message_id:
                    tell.append(act)
            elif act.status in (ActionStatus.SENT, ActionStatus.ACKNOWLEDGED, ActionStatus.ACCEPTED_OR_ASSIGNED) and act.field_stage != "COMPLETED":
                tell.append(act)
        old = incident.state
        incident.state = IncidentState.CLOSED  # the operator may close from any state
        incident.outcome, incident.outcome_note = outcome, (note or None)
        incident.closed_at, incident.closed_by = datetime.utcnow().isoformat(), operator_id
        incident.needs_human, incident.needs_human_reason = False, None
        db_engine.save_incident(incident)
        db_engine.log_event(TimelineEvent(
            incident_id=incident_id, event_type="INCIDENT_CLOSED", actor=operator_id,
            summary=f"Closed as {OUTCOMES[outcome]} (was {old.value})" + (f": {note}" if note else ""),
            details={"outcome": outcome, "from_state": old.value, "told": [a.target_agency for a in tell]},
        ))
        return incident, tell

    def reopen_incident(self, incident_id: str, operator_id: str) -> IncidentRecord:
        incident = self.get_incident(incident_id)
        if incident.state != IncidentState.CLOSED:
            raise Conflict(f"Incident {incident_id} is not closed")
        self.advance(incident, IncidentState.OPERATOR_REVIEW, operator_id, "Reopened")
        incident.outcome = incident.outcome_note = incident.closed_at = incident.closed_by = None
        db_engine.save_incident(incident)
        return incident


OUTCOMES = {"RESOLVED": "Resolved", "FALSE_ALARM": "False alarm", "DUPLICATE": "Duplicate report", "UNABLE_TO_REACH": "Unable to reach"}
STAGE_LABEL = {
    None: "waiting for acknowledgement", "ACKNOWLEDGED": "Acknowledged", "ASSIGNED": "Unit assigned",
    "EN_ROUTE": "En route", "ON_SCENE": "On scene", "COMPLETED": "Completed", "DECLINED": "Cannot respond",
}
FIELD_NEXT = {
    None: ["ACKNOWLEDGED", "DECLINED"],
    "ACKNOWLEDGED": ["ASSIGNED", "DECLINED"],
    "ASSIGNED": ["EN_ROUTE"],
    "EN_ROUTE": ["ON_SCENE"],
    "ON_SCENE": ["COMPLETED"],
}

orchestrator = OrchestrationEngine()
