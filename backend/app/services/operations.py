"""Serialize idempotent actions and commit the response with the domain write."""

from hashlib import sha256
import json
from typing import Annotated
from uuid import UUID

from fastapi import Header, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..models import AuditEvent, Operation

OperationKey = Annotated[UUID, Header(alias="Idempotency-Key")]


def execute_once(db: Session, actor: UUID, key: UUID, action: str, payload: dict,
                 mutate, *, on_replay=None, on_conflict=None, operation_fields=None) -> dict:
    digest = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    # The same principal and key serialize even before the ledger row exists.
    lock_bytes = sha256(actor.bytes + key.bytes).digest()[:8]
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"),
               {"key": int.from_bytes(lock_bytes, "big", signed=True)})
    previous = db.get(Operation, (actor, key))
    if previous is not None:
        if previous.action != action:
            raise HTTPException(409, "IDEMPOTENCY_CONFLICT")
        if previous.request_digest != digest:
            result = on_conflict(previous) if on_conflict else None
            if result is None:
                raise HTTPException(409, "IDEMPOTENCY_CONFLICT")
        else:
            result = previous.response
            if on_replay:
                updated = on_replay(result)
                if updated is not None:
                    result = updated
    else:
        result = mutate()
        extra = operation_fields(result) if operation_fields else {}
        db.add(Operation(principal_id=actor, operation_id=key, action=action,
                         request_digest=digest, resource_id=UUID(result["id"]), response=result, **extra))
    db.commit()
    return result


def audit(db: Session, actor: UUID, action: str, entity: str, entity_id: UUID,
          reason: str, *, previous: dict | None = None, current: dict | None = None) -> None:
    db.add(AuditEvent(actor_id=actor, action=action, entity_type=entity, entity_id=entity_id,
                      previous_values=previous, new_values=current, reason=reason))
