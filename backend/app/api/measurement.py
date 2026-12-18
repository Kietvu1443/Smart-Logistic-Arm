"""Persist measurements and verify quality against stored evidence."""

from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import Field
from sqlalchemy import and_, func, or_, select

from ..auth import Database
from ..inspection_contracts import DamageCheck, Decision, MeasurementSubmission, WeightCheck
from ..models import Inspection, InspectionCheck, SystemEvent, WeightMeasurement
from ..services.inspection_state import (
    TERMINAL, advance, ensure_open, enter_hold, invalidate, json_row, lock_inspection, log_event, registered,
    require_simulated, summary,
)
from ..services.operations import OperationKey, execute_once
from ..services.quality import weight_matches
from .inspections import Brain

router = APIRouter()
WEIGHT_WINDOW = timedelta(seconds=2)
DAMAGE_WINDOW = timedelta(seconds=2)
SAMPLE_FIELDS = ("session_token", "scale_cycle_token", "sample_token")
CheckRequest = Annotated[WeightCheck | DamageCheck, Field(discriminator="check_type")]


def measurement_view(row: WeightMeasurement) -> dict:
    result = json_row(row, "id inspection_id session_token scale_cycle_token sample_token stable "
                      "evidence_source captured_at persisted_at")
    return {**result, "measurement_id": result["id"], "measured_weight_g": format(row.measured_weight_g, ".3f"),
            "persisted": True}


def check_view(row: InspectionCheck) -> dict:
    result = json_row(row, "id inspection_id check_type status reason_code source measurement_id "
                      "model_version evidence_ref captured_at")
    return {**result, "confidence": str(row.confidence) if row.confidence is not None else None,
            "metadata": row.details}


def measurement_matches(row: WeightMeasurement, data: MeasurementSubmission) -> bool:
    return (row.measured_weight_g, row.stable, row.evidence_source, row.captured_at) == (
        data.measured_weight_g, data.stable, data.evidence_source, data.captured_at,
    )


@router.post("/inspections/{id}/measurements")
def measurements(id: UUID, data: MeasurementSubmission, actor: Brain, key: OperationKey, db: Database):
    sample = {field: getattr(data, field) for field in SAMPLE_FIELDS}

    def sample_conflict(inspection):
        reason = "MEASUREMENT_SAMPLE_CONFLICT"
        recorded = db.scalar(select(SystemEvent.id).where(
            SystemEvent.inspection_id == id, SystemEvent.actor_id == actor.principal.id,
            SystemEvent.operation_id == key, SystemEvent.event_type == reason,
        ).limit(1))
        if inspection.operational_status not in TERMINAL and recorded is None:
            enter_hold(inspection, reason)
            invalidate(db, inspection, reason)
            advance(db, inspection)
            log_event(db, inspection, actor, key, reason, {**sample, "source": data.evidence_source}, severity="WARN")
        return {"id": str(id), "error": reason}

    def changed_operation(previous):
        if (previous.resource_id == id and previous.response.get("persisted") is True
                and all(previous.response.get(field) == value for field, value in sample.items())):
            inspection, _, _ = lock_inspection(db, id, actor)
            require_simulated(inspection)
            # Keep the existing operation response and commit the fault before returning the conflict.
            sample_conflict(inspection)
            return {"error": "IDEMPOTENCY_CONFLICT"}
        return None

    def replay(original):
        if original.get("evidence_mode") == "PHYSICAL":
            raise HTTPException(409, "PHYSICAL_PROGRESSION_DISABLED")

    def persist():
        inspection, _, _ = lock_inspection(db, id, actor)
        source = "SIMULATED" if inspection.evidence_mode == "SIMULATED" else "SENSOR"
        if data.evidence_source != source:
            raise HTTPException(409, "MEASUREMENT_PROVENANCE_MISMATCH")
        require_simulated(inspection)
        existing = db.scalar(select(WeightMeasurement).where(
            WeightMeasurement.inspection_id == id, WeightMeasurement.session_token == data.session_token,
            WeightMeasurement.scale_cycle_token == data.scale_cycle_token,
            WeightMeasurement.sample_token == data.sample_token,
        ))
        if existing and measurement_matches(existing, data):
            return {**measurement_view(existing), "id": str(id), "tracking_id": inspection.tracking_id.hex,
                    "evidence_mode": inspection.evidence_mode}
        if existing:
            return sample_conflict(inspection)
        ensure_open(inspection)
        now = db.scalar(select(func.clock_timestamp()))
        error = None
        if not data.stable:
            error = "MEASUREMENT_UNSTABLE"
        elif not timedelta(0) <= now - data.captured_at < WEIGHT_WINDOW:
            error = "MEASUREMENT_OUTSIDE_FRESHNESS_WINDOW"
        if error:
            log_event(db, inspection, actor, key, error, {
                "session_token": data.session_token, "scale_cycle_token": data.scale_cycle_token,
                "sample_token": data.sample_token, "source": data.evidence_source,
            }, severity="WARN")
            return {"id": str(id), "error": error}
        row = WeightMeasurement(inspection_id=id, **data.model_dump())
        db.add(row)
        db.flush()
        log_event(db, inspection, actor, key, "MEASUREMENT_PERSISTED",
                  {"measurement_id": str(row.id), "source": row.evidence_source})
        return {**measurement_view(row), "id": str(id), "tracking_id": inspection.tracking_id.hex,
                "evidence_mode": inspection.evidence_mode}

    result = execute_once(db, actor.principal.id, key, "persist-measurement",
                          {"id": str(id), **data.model_dump(mode="json")}, persist,
                          on_conflict=changed_operation, on_replay=replay)
    if "error" in result:
        raise HTTPException(409, result["error"])
    return result


def reconciliation_cutoff(db: Database, inspection: Inspection):
    if inspection.reconciliation_event_id is not None:
        return db.scalar(select(SystemEvent.created_at).where(SystemEvent.id == inspection.reconciliation_event_id))
    return None


def weight_check(db: Database, inspection: Inspection, data: WeightCheck, cutoff) -> InspectionCheck:
    measured = db.scalar(select(WeightMeasurement).where(
        WeightMeasurement.id == data.measurement_id, WeightMeasurement.inspection_id == inspection.id,
    ))
    if measured is None or not measured.stable or measured.evidence_source != data.source:
        raise HTTPException(409, "WEIGHT_EVIDENCE_MISMATCH")
    if cutoff and measured.captured_at <= cutoff:
        raise HTTPException(409, "WEIGHT_REACQUISITION_REQUIRED")
    if inspection.specification_id is None:
        if inspection.qr_status not in ("UNREADABLE", "MALFORMED") or inspection.quality_verdict != "REJECT":
            raise HTTPException(409, "SPECIFICATION_REQUIRED")
        status, reason = "NOT_APPLICABLE", "QR_QUALITY_REJECTED"
    elif weight_matches(measured.measured_weight_g, inspection.expected_weight_g, inspection.tolerance_g):
        status, reason = "PASS", "WEIGHT_WITHIN_TOLERANCE"
    else:
        status, reason = "FAIL", "WEIGHT_OUTSIDE_TOLERANCE"
    inspection.selected_measurement_id = measured.id
    return InspectionCheck(inspection_id=inspection.id, check_type="WEIGHT", status=status, reason_code=reason,
                           source=data.source, measurement_id=measured.id, captured_at=measured.captured_at)


def attempt_id(inspection: Inspection) -> UUID:
    return inspection.reconciliation_event_id or inspection.id


def damage_floor(db: Database, inspection: Inspection, cutoff):
    evidence_floor = db.scalar(select(func.max(InspectionCheck.captured_at)).where(
        InspectionCheck.inspection_id == inspection.id,
        or_(InspectionCheck.check_type == "QR", and_(
            InspectionCheck.check_type == "WEIGHT",
            InspectionCheck.measurement_id == inspection.selected_measurement_id,
        )),
    ))
    return max(time for time in (inspection.created_at, cutoff, evidence_floor) if time is not None)


def latest_damage(db: Database, inspection: Inspection) -> InspectionCheck | None:
    return db.scalar(select(InspectionCheck).where(
        InspectionCheck.inspection_id == inspection.id, InspectionCheck.check_type == "DAMAGE",
        InspectionCheck.source == "SIMULATED",
        InspectionCheck.details["tracking_id"].astext == str(inspection.tracking_id),
        InspectionCheck.details["attempt_id"].astext == str(attempt_id(inspection)),
    ).order_by(InspectionCheck.captured_at.desc(), InspectionCheck.id).limit(1))


def damage_is_fresh(db: Database, captured_at, floor) -> bool:
    now = db.scalar(select(func.clock_timestamp()))
    return floor < captured_at <= now and now - captured_at < DAMAGE_WINDOW


def hold_for_camera2(db: Database, inspection: Inspection, actor: Brain, key: UUID, reason: str) -> None:
    enter_hold(inspection, reason)
    invalidate(db, inspection, reason)
    advance(db, inspection)
    log_event(db, inspection, actor, key, reason, {}, severity="WARN")


def damage_check(inspection: Inspection, data: DamageCheck) -> InspectionCheck:
    if data.assessment == "UNAVAILABLE" or data.capability != "DAMAGE_CLASSIFIER":
        status, reason = "UNKNOWN", "CAMERA_OR_DAMAGE_MODEL_UNAVAILABLE"
    elif data.confidence is None:
        raise HTTPException(422, "DAMAGE_CONFIDENCE_REQUIRED")
    elif data.assessment == "DAMAGED":
        status, reason = "FAIL", "DAMAGE_CONFIRMED"
    else:
        status, reason = "PASS", "DAMAGE_NOT_FOUND"
    return InspectionCheck(inspection_id=inspection.id, check_type="DAMAGE", status=status, reason_code=reason,
                           source=data.source, confidence=data.confidence, model_version=data.model_version,
                           evidence_ref=data.evidence_ref,
                           details={"capability": data.capability, "tracking_id": str(data.tracking_id),
                                    "attempt_id": str(data.attempt_id)},
                           captured_at=data.captured_at)


@router.post("/inspections/{id}/checks")
def checks(id: UUID, data: CheckRequest, actor: Brain, key: OperationKey, db: Database):
    def evaluate():
        inspection, _, _ = lock_inspection(db, id, actor)
        ensure_open(inspection, data.revision)
        if (data.source == "SIMULATED") != (inspection.evidence_mode == "SIMULATED"):
            if inspection.evidence_mode == "SIMULATED" and data.check_type == "DAMAGE":
                hold_for_camera2(db, inspection, actor, key, "CHECK_PROVENANCE_MISMATCH")
                return {"id": str(id), "error": "CHECK_PROVENANCE_MISMATCH"}
            raise HTTPException(409, "CHECK_PROVENANCE_MISMATCH")
        require_simulated(inspection)
        cutoff = reconciliation_cutoff(db, inspection)
        if data.check_type == "DAMAGE":
            reason = None
            if data.tracking_id != inspection.tracking_id or data.attempt_id != attempt_id(inspection):
                reason = "DAMAGE_CORRELATION_MISMATCH"
            else:
                prior = latest_damage(db, inspection)
                floor = damage_floor(db, inspection, cutoff)
                if prior is not None:
                    floor = max(floor, prior.captured_at)
                if not damage_is_fresh(db, data.captured_at, floor):
                    reason = "DAMAGE_CAPTURE_OUTSIDE_CURRENT_ATTEMPT"
            if reason:
                hold_for_camera2(db, inspection, actor, key, reason)
                return {"id": str(id), "error": reason}
        if inspection.stage in ("SORT_AUTHORIZED", "PLACEMENT_UNCERTAIN"):
            raise HTTPException(409, "SORT_OPERATION_IN_PROGRESS")
        check = (weight_check(db, inspection, data, cutoff) if data.check_type == "WEIGHT"
                 else damage_check(inspection, data))
        db.add(check)
        if check.status == "FAIL":
            inspection.quality_verdict = "REJECT"
        elif inspection.quality_verdict == "PASS":
            inspection.quality_verdict = "PENDING"
        inspection.stage = "INSPECTING"
        if check.status == "UNKNOWN":
            enter_hold(inspection, check.reason_code)
        advance(db, inspection)
        db.flush()
        log_event(db, inspection, actor, key, "CHECK_RECORDED", {"check_id": str(check.id), "source": check.source})
        return {**summary(inspection), "check": check_view(check)}

    result = execute_once(db, actor.principal.id, key, "record-check",
                        {"id": str(id), **data.model_dump(mode="json")}, evaluate)
    if "error" in result:
        raise HTTPException(409, result["error"])
    return result


def assessed_verdict(db: Database, inspection: Inspection) -> str | None:
    qr_checks = db.scalars(select(InspectionCheck).where(
        InspectionCheck.inspection_id == inspection.id, InspectionCheck.check_type == "QR",
        InspectionCheck.source == "SIMULATED",
    )).all()
    weight = db.scalar(select(InspectionCheck).where(
        InspectionCheck.inspection_id == inspection.id, InspectionCheck.check_type == "WEIGHT",
        InspectionCheck.measurement_id == inspection.selected_measurement_id, InspectionCheck.source == "SIMULATED",
    ).order_by(InspectionCheck.captured_at.desc(), InspectionCheck.id).limit(1))
    damage = latest_damage(db, inspection)
    cutoff = reconciliation_cutoff(db, inspection)
    qr_ok = (inspection.qr_status == "RESOLVED" and inspection.specification_id is not None
             and any(check.status == "PASS" for check in qr_checks))
    qr_fail = (inspection.parcel_id is None and inspection.qr_status in ("UNREADABLE", "MALFORMED")
               and any(check.status == "FAIL" for check in qr_checks))
    if damage is None or damage.status not in ("PASS", "FAIL") or weight is None:
        return None
    if not damage_is_fresh(db, damage.captured_at, damage_floor(db, inspection, cutoff)):
        return None
    if not ((qr_ok and weight.status in ("PASS", "FAIL")) or (qr_fail and weight.status == "NOT_APPLICABLE")):
        return None
    if inspection.quality_verdict == "REJECT" or qr_fail or "FAIL" in (weight.status, damage.status):
        return "REJECT"
    return "PASS"


@router.post("/inspections/{id}/decision")
def decision(id: UUID, data: Decision, actor: Brain, key: OperationKey, db: Database):
    def decide():
        inspection, parcel, product = lock_inspection(db, id, actor)
        ensure_open(inspection, data.revision)
        require_simulated(inspection)
        if inspection.stage in ("SORT_AUTHORIZED", "PLACEMENT_UNCERTAIN"):
            raise HTTPException(409, "SORT_OPERATION_IN_PROGRESS")
        calculated = assessed_verdict(db, inspection)
        if inspection.parcel_id is not None and not registered(parcel, product):
            enter_hold(inspection, "REGISTRATION_UNAVAILABLE")
        elif calculated is None:
            enter_hold(inspection, "MANDATORY_EVIDENCE_MISSING")
        elif data.quality_verdict != calculated:
            raise HTTPException(409, "QUALITY_VERDICT_MISMATCH")
        else:
            inspection.quality_verdict = calculated
            inspection.stage = "DECIDED"
        advance(db, inspection)
        log_event(db, inspection, actor, key, "QUALITY_DECISION",
                  {"verdict": inspection.quality_verdict, "status": inspection.operational_status})
        return summary(inspection)

    return execute_once(db, actor.principal.id, key, "quality-decision",
                        {"id": str(id), **data.model_dump(mode="json")}, decide)
