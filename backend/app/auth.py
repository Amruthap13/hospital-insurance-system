"""Password hashing, signed access tokens, activation, and role dependencies."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import AuthSession, User, UserRole
from app.db.session import get_db

password_hash = PasswordHash.recommended()
bearer_scheme = HTTPBearer(auto_error=False)
JWT_CLOCK_LEEWAY = timedelta(seconds=30)


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    return password_hash.verify(password, hashed_password)


def hash_activation_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_access_token(db: Session, user: User) -> tuple[str, datetime]:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=settings.access_token_expire_minutes)
    jti = uuid.uuid4().hex
    payload = {"sub": str(user.id), "jti": jti, "role": getattr(user.role, "value", str(user.role)), "iat": now, "exp": expires_at}
    token = jwt.encode(payload, settings.jwt_signing_key(), algorithm="HS256")
    db.add(AuthSession(user_id=user.id, token_jti=jti, expires_at=expires_at))
    db.commit()
    return token, expires_at


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    unauthorized = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired authentication token")
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthorized
    try:
        # The leeway tolerates small clock steps between processes or hosts (a fresh token's "iat" briefly in the
        # future was refused, Phase 10). Expiry is still enforced exactly by the server-side session check below.
        payload = jwt.decode(credentials.credentials, get_settings().jwt_signing_key(), algorithms=["HS256"], leeway=JWT_CLOCK_LEEWAY)
        user_id = uuid.UUID(str(payload["sub"]))
        jti = str(payload["jti"])
    except (jwt.PyJWTError, KeyError, ValueError):
        raise unauthorized from None
    session = db.scalar(select(AuthSession).where(AuthSession.token_jti == jti, AuthSession.user_id == user_id))
    user = db.get(User, user_id)
    now = datetime.now(timezone.utc)
    session_expires_at = session.expires_at.replace(tzinfo=timezone.utc) if session and session.expires_at.tzinfo is None else session.expires_at if session else None
    if session is None or session.revoked_at is not None or session_expires_at <= now or user is None or not user.is_active:
        raise unauthorized
    return user


def require_roles(*roles: UserRole):
    def dependency(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions")
        return user

    return dependency


def revoke_token(db: Session, token: str) -> None:
    try:
        payload = jwt.decode(token, get_settings().jwt_signing_key(), algorithms=["HS256"], options={"verify_exp": False})
        session = db.scalar(select(AuthSession).where(AuthSession.token_jti == str(payload["jti"])))
        if session is not None:
            session.revoked_at = datetime.now(timezone.utc)
            db.commit()
    except (jwt.PyJWTError, KeyError):
        return


def create_activation_token(user: User) -> str:
    settings = get_settings()
    token = secrets.token_urlsafe(32)
    user.activation_token_hash = hash_activation_token(token)
    user.activation_expires_at = datetime.now(timezone.utc) + timedelta(hours=settings.activation_token_expire_hours)
    return token


def revoke_user_sessions(db: Session, user_id: uuid.UUID) -> None:
    now = datetime.now(timezone.utc)
    for session in db.scalars(select(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))):
        session.revoked_at = now
