"""Validated M4 inspection observations and actions."""

from datetime import UTC
from decimal import Decimal
import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, StringConstraints, field_validator, model_validator

from .schemas import Grams, Input

Token = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
EvidenceRef = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")]
Code = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")]
Destination = Literal["A", "B"]
ConfirmationSource = Literal["SIMULATED", "SENSOR_CONFIRMED", "OPERATOR_CONFIRMED"]


class InspectionStart(Input):
    tracking_id: UUID
    evidence_mode: Literal["SIMULATED", "PHYSICAL"]


class MeasurementSubmission(Input):
    session_token: Token
    scale_cycle_token: Token
    sample_token: Token
    measured_weight_g: Grams
    stable: StrictBool
    evidence_source: Literal["SIMULATED", "SENSOR"]
    captured_at: AwareDatetime

    @field_validator("measured_weight_g", mode="before")
    @classmethod
    def measurement_precision(cls, value) -> Decimal:
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,3})?", value):
            raise ValueError("require positive decimal-string grams with at most three fractional digits")
        result = Decimal(value)
        if result <= 0:
            raise ValueError("measured grams must be positive")
        return result.quantize(Decimal("0.001"))

    @field_validator("captured_at")
    @classmethod
    def normalize_time(cls, value):
        return value.astimezone(UTC)


class Transition(Input):
    revision: Annotated[int, Field(ge=0)]


class WeightCheck(Transition):
    check_type: Literal["WEIGHT"]
    measurement_id: UUID
    source: Literal["SIMULATED", "SENSOR"]


class DamageCheck(Transition):
    check_type: Literal["DAMAGE"]
    tracking_id: UUID
    attempt_id: UUID
    source: Literal["SIMULATED", "MODEL"]
    assessment: Literal["CLEAR", "DAMAGED", "UNAVAILABLE"]
    capability: Literal["DAMAGE_CLASSIFIER", "BOX_DETECTOR"]
    model_version: EvidenceRef
    evidence_ref: EvidenceRef
    confidence: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] | None = None
    captured_at: AwareDatetime


class Decision(Transition):
    quality_verdict: Literal["PASS", "REJECT", "INCONCLUSIVE"]


class SortRequest(Transition):
    destination: Destination


class HoldRequest(Transition):
    reason: Code


class Placement(Transition):
    authorization_id: UUID
    placement_completed: StrictBool
    destination: Destination | None = None
    source: Literal["SIMULATED", "SENSOR_CONFIRMED"] | None = None
    confirmed_at: AwareDatetime | None = None
    evidence_ref: EvidenceRef | None = None

    @model_validator(mode="after")
    def complete_evidence(self):
        fields = (self.destination, self.source, self.confirmed_at, self.evidence_ref)
        if any(value is not None for value in fields):
            if not self.placement_completed or any(value is None for value in fields):
                raise ValueError("destination evidence requires a completed placement and all evidence fields")
        return self


class Reconcile(Transition):
    action: Literal["RESUME", "ABORT", "CONFIRM_PLACEMENT"]
    custody_confirmed: StrictBool
    reason: Code
    authorization_id: UUID | None = None
    destination: Destination | None = None
    source: Literal["SIMULATED", "OPERATOR_CONFIRMED"] | None = None
    evidence_ref: EvidenceRef | None = None

    @model_validator(mode="after")
    def reconciliation_evidence(self):
        fields = (self.authorization_id, self.destination, self.source, self.evidence_ref)
        if self.action == "CONFIRM_PLACEMENT":
            if not self.custody_confirmed or any(value is None for value in fields):
                raise ValueError("placement reconciliation requires observed destination and evidence")
        elif any(value is not None for value in fields):
            raise ValueError("destination evidence is accepted with placement reconciliation only")
        if self.action == "RESUME" and not self.custody_confirmed:
            raise ValueError("resuming requires confirmed custody")
        return self


class EventSubmission(Input):
    event_type: Literal["BACKEND_RECOVERED", "OBSERVATION_RECORDED"]
    reason: Code
