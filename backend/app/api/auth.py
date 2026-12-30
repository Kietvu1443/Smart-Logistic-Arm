"""Human sessions and administrator-managed principals and machine credentials."""

from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import func, select, update

from ..auth import (
    Admin, Database, Human, check_login_limit, new_token, password_matches,
    passwords, token_hash, unauthorized,
)
from ..models import Credential, Principal
from ..schemas import (
    CredentialIssue, CredentialView, Login, PrincipalCreate, PrincipalView, ReasonInput, TokenView,
)
from ..services.operations import OperationKey, audit, execute_once

router = APIRouter()


def locked_principal(db: Database, identifier: UUID) -> Principal:
    principal = db.scalar(select(Principal).where(Principal.id == identifier).with_for_update())
    if principal is None:
        raise HTTPException(404, "PRINCIPAL_NOT_FOUND")
    return principal


@router.post("/auth/login", response_model=TokenView)
def login(data: Login, request: Request, response: Response, db: Database):
    check_login_limit(request, data.username)
    row = db.execute(select(Principal.id, Principal.password_hash, Principal.role, Principal.enabled)
                     .where(Principal.username == data.username)).one_or_none()
    encoded = row.password_hash if row and row.password_hash else request.app.state.dummy_hash
    verified = password_matches(encoded, data.password.get_secret_value())
    if not (verified and row and row.enabled and row.role in ("ADMIN", "OPERATOR")):
        raise unauthorized()
    principal = locked_principal(db, row.id)
    if not principal.enabled or principal.role != row.role or principal.password_hash != encoded:
        raise unauthorized()

    token = new_token("SESSION")
    credential = Credential(principal_id=principal.id, kind="SESSION", credential_hash=token_hash(token),
                            expires_at=db.scalar(select(func.now())) + timedelta(hours=8))
    db.add(credential)
    db.flush()
    result = TokenView.model_validate({
        **CredentialView.model_validate(credential).model_dump(), "access_token": token,
    })
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/auth/logout", status_code=204)
def logout(identity: Human, db: Database):
    db.execute(update(Credential).where(Credential.id == identity.credential.id,
                                        Credential.revoked_at.is_(None)).values(revoked_at=func.now()))
    db.commit()
    return Response(status_code=204)


@router.post("/admin/principals", response_model=PrincipalView, status_code=201)
def create_principal(data: PrincipalCreate, actor: Admin, key: OperationKey, db: Database):
    secret = data.password.get_secret_value() if data.password else None

    def create():
        principal = Principal(username=data.username, role=data.role,
                              password_hash=passwords.hash(secret) if secret is not None else None)
        db.add(principal)
        db.flush()
        view = PrincipalView.model_validate(principal).model_dump(mode="json")
        audit(db, actor.principal.id, "PRINCIPAL_CREATED", "PRINCIPAL", principal.id,
              "Principal created", current=view)
        return view

    def validate_replay(result):
        if secret is not None:
            principal = db.get(Principal, UUID(result["id"]))
            if not principal or not principal.password_hash or not password_matches(
                principal.password_hash, secret
            ):
                raise HTTPException(409, "IDEMPOTENCY_CONFLICT")

    return execute_once(db, actor.principal.id, key, "create-principal",
                        data.model_dump(mode="json", exclude={"password"}), create,
                        on_replay=validate_replay)


@router.post("/admin/principals/{id}/deactivate", response_model=PrincipalView)
def deactivate_principal(id: UUID, data: ReasonInput, actor: Admin, key: OperationKey, db: Database):
    def deactivate():
        principal = locked_principal(db, id)
        before = {"enabled": principal.enabled}
        principal.enabled = False
        db.execute(update(Credential).where(Credential.principal_id == id,
                                            Credential.revoked_at.is_(None))
                   .values(revoked_at=func.now()))
        audit(db, actor.principal.id, "PRINCIPAL_DEACTIVATED", "PRINCIPAL", id, data.reason,
              previous=before, current={"enabled": False})
        return PrincipalView.model_validate(principal).model_dump(mode="json")

    return execute_once(db, actor.principal.id, key, "deactivate-principal",
                        {"id": str(id), **data.model_dump()}, deactivate)


@router.post("/admin/credentials", response_model=TokenView, status_code=201)
def issue_machine_credential(data: CredentialIssue, actor: Admin, response: Response, db: Database):
    principal = locked_principal(db, data.principal_id)
    if not principal.enabled or principal.role != "BRAIN":
        raise HTTPException(409, "INELIGIBLE_MACHINE_PRINCIPAL")
    token = new_token("MACHINE")
    credential = Credential(principal_id=principal.id, kind="MACHINE", credential_hash=token_hash(token))
    db.add(credential)
    db.flush()
    view = CredentialView.model_validate(credential).model_dump(mode="json")
    audit(db, actor.principal.id, "MACHINE_CREDENTIAL_ISSUED", "CREDENTIAL", credential.id,
          data.reason, current=view)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {**view, "access_token": token}


@router.post("/admin/credentials/{id}/revoke", response_model=CredentialView)
def revoke_credential(id: UUID, data: ReasonInput, actor: Admin, key: OperationKey, db: Database):
    def revoke():
        credential = db.scalar(select(Credential).where(Credential.id == id).with_for_update(
            ).execution_options(populate_existing=True))
        if credential is None:
            raise HTTPException(404, "CREDENTIAL_NOT_FOUND")
        before = CredentialView.model_validate(credential).model_dump(mode="json")
        if credential.revoked_at is None:
            credential.revoked_at = db.scalar(select(func.now()))
        view = CredentialView.model_validate(credential).model_dump(mode="json")
        audit(db, actor.principal.id, "CREDENTIAL_REVOKED", "CREDENTIAL", id, data.reason,
              previous=before, current=view)
        return view

    return execute_once(db, actor.principal.id, key, "revoke-credential",
                        {"id": str(id), **data.model_dump()}, revoke)
