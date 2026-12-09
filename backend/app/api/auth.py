from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import (
    bearer_scheme,
    create_activation_token,
    get_current_user,
    hash_activation_token,
    hash_password,
    issue_access_token,
    revoke_token,
    revoke_user_sessions,
    verify_password,
)
from app.core.config import get_settings
from app.db.models import AuditLog, Patient, User, UserRole
from app.db.session import get_db
from app.audit import record_audit
from app.schemas import ActivationRequest, LoginRequest, PasswordChangeRequest, TokenResponse, UserResponse

router = APIRouter(prefix="/auth", tags=["authentication"])

# Verified when the email is unknown, so a failed sign-in takes the same time either way
# and response timing does not reveal which emails have accounts.
_DUMMY_PASSWORD_HASH = hash_password("timing-equalisation-placeholder")


def _recent_failures(db: Session, *, since: datetime, user_id=None, ip_address: str | None = None) -> int:
    query = select(func.count(AuditLog.id)).where(AuditLog.action == "login_failed", AuditLog.created_at >= since)
    query = query.where(AuditLog.entity_id == user_id) if user_id is not None else query.where(AuditLog.ip_address == ip_address)
    return db.scalar(query) or 0


def _throttled(db: Session, user: User | None, ip_address: str | None) -> bool:
    settings = get_settings()
    since = datetime.now(timezone.utc) - timedelta(minutes=settings.login_failure_window_minutes)
    if user is not None and _recent_failures(db, since=since, user_id=user.id) >= settings.login_max_failures_per_account:
        return True
    return ip_address is not None and _recent_failures(db, since=since, ip_address=ip_address) >= settings.login_max_failures_per_ip


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)) -> TokenResponse:
    if payload.patient_id is not None:
        user = db.scalar(select(User).join(Patient).where(Patient.medical_record_number == payload.patient_id.strip()))
    else:
        user = db.scalar(select(User).where(User.email == str(payload.email).lower()))
    ip_address = request.client.host if request.client else None
    if _throttled(db, user, ip_address):
        # Checked before the password, so a locked account cannot be probed. Not counted as a failure.
        record_audit(db, action="login_throttled", entity_type="User", entity_id=user.id if user else None, actor_user_id=user.id if user else None, ip_address=ip_address)
        db.commit()
        minutes = get_settings().login_failure_window_minutes
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=f"Too many failed sign-in attempts. Try again in {minutes} minutes.",
                            headers={"Retry-After": str(minutes * 60)})
    password_ok = verify_password(payload.password, user.password_hash if user else _DUMMY_PASSWORD_HASH)
    role_matches_portal = user is None or payload.portal is None or (
        payload.portal == "PATIENT" and user.role == UserRole.PATIENT
    ) or (payload.portal == "STAFF" and user.role in {UserRole.ADMIN, UserRole.DOCTOR})
    if user is None or not password_ok or not role_matches_portal:
        record_audit(db, action="login_failed", entity_type="User", entity_id=user.id if user else None, actor_user_id=user.id if user else None, details={"reason": "invalid_credentials"}, ip_address=ip_address)
        db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    if not user.is_active:
        record_audit(db, action="login_failed", entity_type="User", entity_id=user.id, actor_user_id=user.id, details={"reason": "inactive_account"}, ip_address=request.client.host if request.client else None)
        db.commit()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is inactive")
    token, expires_at = issue_access_token(db, user)
    record_audit(db, action="login_succeeded", entity_type="User", entity_id=user.id, actor_user_id=user.id, ip_address=request.client.host if request.client else None)
    db.commit()
    return TokenResponse(access_token=token, expires_at=expires_at, user=user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    revoke_token(db, credentials.credentials)
    record_audit(db, action="logout", entity_type="User", entity_id=user.id, actor_user_id=user.id, ip_address=request.client.host if request.client else None)
    db.commit()


@router.get("/me", response_model=UserResponse)
def current_user(user: User = Depends(get_current_user)) -> User:
    return user


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(
    payload: PasswordChangeRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect")
    user.password_hash = hash_password(payload.new_password)
    revoke_user_sessions(db, user.id)
    record_audit(db, action="password_changed", entity_type="User", entity_id=user.id, actor_user_id=user.id)
    db.commit()


@router.post("/activate", response_model=UserResponse)
def activate_account(payload: ActivationRequest, db: Session = Depends(get_db)) -> User:
    token_hash = hash_activation_token(payload.token)
    user = db.scalar(select(User).where(User.activation_token_hash == token_hash))
    activation_expires_at = user.activation_expires_at.replace(tzinfo=timezone.utc) if user and user.activation_expires_at and user.activation_expires_at.tzinfo is None else user.activation_expires_at if user else None
    if user is None or activation_expires_at is None or activation_expires_at <= datetime.now(timezone.utc):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Activation token is invalid or expired")
    user.password_hash = hash_password(payload.password)
    user.is_active = True
    user.activation_token_hash = None
    user.activation_expires_at = None
    revoke_user_sessions(db, user.id)  # a reissued activation link doubles as a password reset
    record_audit(db, action="account_activated", entity_type="User", entity_id=user.id, actor_user_id=user.id)
    db.commit()
    db.refresh(user)
    return user
