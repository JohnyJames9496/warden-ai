from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from backend.models.enums import ActionType


class AlertEventIn(BaseModel):
    event: Literal["alert_fired", "alert_resolved"]
    fingerprint: str
    alertname: str
    service: str
    namespace: str = "warden-demo"
    severity: str
    summary: str | None = None
    description: str | None = None
    started_at: datetime
    resolved_at: datetime | None = None
    slo: str | None = None
    burn: float | None = None
    
class IncidentIn(BaseModel):
    fingerprint: str
    alertname: str
    service: str
    severity: str          # mapped to IncidentSeverity in services/ingest.py
    status: str            # "firing" / "resolved", mapped in services/ingest.py
    summary: str | None = None
    description: str | None = None
    slo: str | None = None
    burn: float | None = None
    started_at: datetime
    resolved_at: datetime | None = None


class DiagnosisIn(BaseModel):
    action: ActionType     # rejects anything outside the whitelist
    target: str
    namespace: str
    reason: str | None = None
    confidence: float | None = None
    risk: str | None = None
    desired_replicas: int | None = None
    current_replicas: int | None = None


class PolicyIn(BaseModel):
    allowed: bool
    policy_status: str     # "needs_approval" / "approved" / "denied"
    policy_reasons: list[str] = []


class IngestPayload(BaseModel):
    incident: IncidentIn
    diagnosis: DiagnosisIn | None = None
    policy: PolicyIn | None = None

class DiagnosisEventIn(BaseModel):
    fingerprint: str
    diagnosis: DiagnosisIn
    policy: PolicyIn | None = None