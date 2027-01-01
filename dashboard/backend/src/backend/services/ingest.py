import re
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.audit import AuditLogEntry
from backend.models.enums import (
    ActionType,
    ApprovalStatus,
    IncidentSeverity,
    IncidentStatus,
    PolicyVerdict,
)
from backend.models.incident import (
    AgentDecision,
    ApprovalRequest,
    Detection,
    Incident,
    PolicyCheck,
)
from backend.schemas.ingest import DiagnosisIn, IngestPayload, PolicyIn
from backend.services import executor_queue
from backend.services.auto_execute import try_auto_execute

POD_RE = re.compile(r"Pod (\S+?)-[a-z0-9]{8,10}-[a-z0-9]{5}\b")
DEFAULT_NAMESPACE = "warden-demo"

STATUS_MAP = {
    "firing": IncidentStatus.active,
    "resolved": IncidentStatus.resolved,
}

# Alertmanager uses "warning"/"info", which your enum doesn't have
SEVERITY_MAP = {
    "critical": IncidentSeverity.critical,
    "high": IncidentSeverity.high,
    "warning": IncidentSeverity.medium,
    "medium": IncidentSeverity.medium,
    "info": IncidentSeverity.low,
    "low": IncidentSeverity.low,
}

VERDICT_MAP = {
    "allowed": PolicyVerdict.approved,
    "approved": PolicyVerdict.approved,
    "needs_approval": PolicyVerdict.needs_approval,
    "denied": PolicyVerdict.denied,
    "auto_executable": PolicyVerdict.approved,
}


def _lookup(mapping: dict, key: str, field: str):
    try:
        return mapping[key.lower()]
    except KeyError:
        raise ValueError(f"Unknown {field}: {key!r}")


def ingest(db: Session, payload: IngestPayload) -> Incident:
    i = payload.incident
    status = _lookup(STATUS_MAP, i.status, "status")
    severity = _lookup(SEVERITY_MAP, i.severity, "severity")

    inc = db.scalar(select(Incident).where(Incident.fingerprint == i.fingerprint))

    if inc is None:
        inc = Incident(
            fingerprint=i.fingerprint,
            alertname=i.alertname,
            title=i.summary or i.alertname,
            service=i.service,
            namespace=DEFAULT_NAMESPACE,
            severity=severity,
            status=status,
            summary=i.summary,
            description=i.description,
            slo=i.slo,
            burn=i.burn,
            started_at=i.started_at,
        )
        db.add(inc)
        db.flush()
        db.add(
            AuditLogEntry(
                incident_id=inc.id,
                actor="alert-receiver",
                action="incident_created",
                detail={"fingerprint": i.fingerprint,"service":inc.service},
            )
        )
    else:
        # same fingerprint = alert re-fired or resolved: update, don't duplicate
        inc.severity = severity
        inc.status = status
        if i.burn is not None:
            inc.burn = i.burn
        if status == IncidentStatus.resolved:
            inc.resolved_at = i.resolved_at or datetime.now(UTC)
        else:
            inc.resolved_at = None

    # keep every webhook call as raw evidence
    db.add(
        Detection(
            incident_id=inc.id,
            source="alertmanager",
            signal=i.alertname,
            raw_payload=i.model_dump(mode="json"),
        )
    )

    if payload.diagnosis:
        d = payload.diagnosis
        dec = AgentDecision(
            incident_id=inc.id,
            proposed_action=d.action,
            target=d.target,
            namespace=d.namespace,
            reason=d.reason,
            risk=d.risk,
            confidence=d.confidence or 0.0,
            reasoning_trace=[{"step": "diagnosis", "reason": d.reason}],
        )
        db.add(dec)
        db.flush()

        if payload.policy:
            p = payload.policy
            verdict = _lookup(VERDICT_MAP, p.policy_status, "policy_status")
            db.add(
                PolicyCheck(
                    incident_id=inc.id,
                    agent_decision_id=dec.id,
                    verdict=verdict,
                    reason="\n".join(p.policy_reasons) or p.policy_status,
                    policy_name="opa",
                )
            )
            if verdict == PolicyVerdict.needs_approval:
                inc.status = IncidentStatus.awaiting_approval

    db.commit()
    db.refresh(inc)
    return inc

def _service_name(e) -> str:
    # workaround: the receiver sends the kube-state-metrics target as "service"
    if e.service.startswith("prometheus-kube-state-metrics") and e.summary:
        m = POD_RE.search(e.summary)
        if m:
            return m.group(1)
    return e.service


def ingest_alert(db: Session, e) -> Incident:
    resolved = e.event == "alert_resolved"
    severity = _lookup(SEVERITY_MAP, e.severity, "severity")
    inc = db.scalar(select(Incident).where(Incident.fingerprint == e.fingerprint))

    if inc is None:
        inc = Incident(
            fingerprint=e.fingerprint,
            alertname=e.alertname,
            title=e.summary or e.alertname,
            service=_service_name(e),
            namespace=e.namespace,
            severity=severity,
            status=IncidentStatus.resolved if resolved else IncidentStatus.active,
            summary=e.summary,
            description=e.description,
            slo=e.slo,
            burn=e.burn,
            started_at=e.started_at,
            resolved_at=(e.resolved_at or datetime.now(UTC)) if resolved else None,
        )
        db.add(inc)
        db.flush()
        db.add(AuditLogEntry(incident_id=inc.id, actor="alert-receiver",
                             action="incident_created",
                             detail={"fingerprint": e.fingerprint,"service":inc.service}))
    else:
        inc.severity = severity
        if resolved:
            # while the executor is working, it decides when the incident is resolved
            if inc.status != IncidentStatus.remediating:
                inc.status = IncidentStatus.resolved
                inc.resolved_at = e.resolved_at or datetime.now(UTC)
        elif inc.status == IncidentStatus.resolved:   # re-fired after resolve
            pending = db.scalar(
                select(ApprovalRequest.id).where(
                    ApprovalRequest.incident_id == inc.id,
                    ApprovalRequest.status == ApprovalStatus.pending,
                ).limit(1)
            )
            inc.status = IncidentStatus.awaiting_approval if pending else IncidentStatus.active
            inc.resolved_at = None
        # otherwise keep status: don't knock an awaiting_approval incident back to active
        if e.burn is not None:
            inc.burn = e.burn

    db.add(Detection(incident_id=inc.id, source="alertmanager", signal=e.alertname,
                     raw_payload=e.model_dump(mode="json")))
    db.commit()
    db.refresh(inc)
    return inc



def record_diagnosis(
    db: Session, fingerprint: str, d: DiagnosisIn, p: PolicyIn | None
) -> Incident:
    inc = db.scalar(select(Incident).where(Incident.fingerprint == fingerprint))
    if inc is None:
        raise ValueError(f"Unknown fingerprint: {fingerprint!r}")

    dec = AgentDecision(
        incident_id=inc.id,
        proposed_action=d.action,
        target=d.target,
        namespace=d.namespace,
        reason=d.reason,
        risk=d.risk,
        confidence=d.confidence or 0.0,
        reasoning_trace=[{"step": "diagnosis", "output": d.reason or ""}]
        + (
            [{"step": "params", "desired_replicas": d.desired_replicas, "current_replicas": d.current_replicas}]
            if d.desired_replicas is not None
            else []
        ),
    )
    db.add(dec)
    db.flush()

    if p:
        allowed = bool(p.allowed)
        check = PolicyCheck(
            incident_id=inc.id,
            agent_decision_id=dec.id,
            verdict=PolicyVerdict.approved if allowed else PolicyVerdict.denied,
            reason="; ".join(p.policy_reasons)
            or (
                "Allowed by policy, human approval required"
                if allowed and p.policy_status.lower() == "needs_approval"
                else "Allowed by policy"
                if allowed
                else "Denied by policy"
            ),
            policy_name="opa",
        )
        db.add(check)
        db.flush()
        status = p.policy_status.lower()
        runnable = d.action in executor_queue.ACTION_MAP
        auto_done = False
        # only one action per service at a time
        other = db.scalar(
            select(Incident.id).where(
                Incident.service == inc.service,
                Incident.namespace == inc.namespace,
                Incident.id != inc.id,
                Incident.status.in_(
                    [IncidentStatus.awaiting_approval, IncidentStatus.remediating]
                ),
            ).limit(1)
        )
        busy = other is not None or inc.status == IncidentStatus.remediating
        if busy:
            db.add(
                AuditLogEntry(
                    incident_id=inc.id,
                    actor="warden",
                    action="action_held",
                    detail={"reason": "an action is already open for this service"},
                )
            )
        if allowed and status == "auto_executable" and runnable and not busy:
            auto_done, why = try_auto_execute(db, inc, dec, check, d)
            if not auto_done:
                db.add(
                    AuditLogEntry(
                        incident_id=inc.id,
                        actor="warden:auto",
                        action="auto_execute_skipped",
                        detail={"reason": why},
                    )
                )
        needs_human = (
            allowed
            and not auto_done
            and not busy
            and (
                status == "needs_approval"
                or (status == "auto_executable"
                    and (runnable or d.action == ActionType.rollback_deployment))
            )
        )
        if needs_human:
            inc.status = IncidentStatus.awaiting_approval
            pending = db.scalar(
                select(ApprovalRequest).where(
                    ApprovalRequest.incident_id == inc.id,
                    ApprovalRequest.status == ApprovalStatus.pending,
                )
            )
            if pending is None:
                db.add(
                    ApprovalRequest(
                        incident_id=inc.id,
                        policy_check_id=check.id,
                        status=ApprovalStatus.pending,
                    )
                )
    db.add(
        AuditLogEntry(
            incident_id=inc.id,
            actor="agent",
            action="diagnosis_recorded",
            detail={"action": d.action.value, "target": d.target},
        )
    )
    db.commit()
    db.refresh(inc)
    return inc