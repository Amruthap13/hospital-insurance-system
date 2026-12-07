"""Phase 10 security audit: regression tests for the defects and hardening found in the final audit."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import AuditLog, User, UserRole
from tests.test_auth import auth_header, create_user

PATIENT = {"email": "new.patient@example.com", "first_name": "New", "last_name": "Patient", "date_of_birth": "1990-01-01", "medical_record_number": "MRN-SEC-1"}
DOCTOR = {"email": "new.doctor@example.com", "first_name": "New", "last_name": "Doctor", "license_number": "LIC-SEC-1", "specialty": "Medicine"}


def _login(client, email, password="correct-password"):
    return client.post("/api/v1/auth/login", json={"email": email, "password": password})


def test_a_registered_doctor_can_activate_their_account_and_sign_in(client):
    """Defect: doctor registration discarded the activation token, so a new doctor could never set a password."""
    db, admin, generator = create_user(client, "admin@example.com", UserRole.ADMIN)
    created = client.post("/api/v1/admin/doctors", json=DOCTOR, headers=auth_header(client, db, admin))
    assert created.status_code == 201 and len(created.json()["activation_token"]) >= 20
    assert _login(client, DOCTOR["email"], "chosen-password").status_code == 401  # no usable password before activation
    assert client.post("/api/v1/auth/activate", json={"token": created.json()["activation_token"], "password": "chosen-password"}).status_code == 200
    assert _login(client, DOCTOR["email"], "chosen-password").status_code == 200
    assert "activation_token" not in client.get("/api/v1/admin/doctors", headers=auth_header(client, db, admin)).text
    generator.close()


def test_administrators_can_reissue_an_activation_token(client):
    db, admin, generator = create_user(client, "admin@example.com", UserRole.ADMIN)
    headers = auth_header(client, db, admin)
    patient = client.post("/api/v1/patients", json=PATIENT, headers=headers).json()
    first = patient["activation_token"]
    reissued = client.post(f"/api/v1/admin/patients/{patient['id']}/activation-token", headers=headers)
    assert reissued.status_code == 201 and reissued.json()["activation_token"] != first and reissued.json()["expires_at"]
    assert client.post("/api/v1/auth/activate", json={"token": first, "password": "chosen-password"}).status_code == 400  # replaced
    assert client.post("/api/v1/auth/activate", json={"token": reissued.json()["activation_token"], "password": "chosen-password"}).status_code == 200
    # A reissued token for an active account works as a password reset and signs out existing sessions.
    token = _login(client, PATIENT["email"], "chosen-password").json()["access_token"]
    reset = client.post(f"/api/v1/admin/patients/{patient['id']}/activation-token", headers=headers).json()["activation_token"]
    assert client.post("/api/v1/auth/activate", json={"token": reset, "password": "another-password"}).status_code == 200
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    doctor = client.post("/api/v1/admin/doctors", json=DOCTOR, headers=headers).json()
    assert client.post(f"/api/v1/admin/doctors/{doctor['id']}/activation-token", headers=headers).status_code == 201
    assert client.post(f"/api/v1/admin/doctors/{doctor['id']}/activation-token", headers=auth_header(client, db, create_user(client, "p@example.com", UserRole.PATIENT)[1])).status_code == 403
    db.expire_all()
    assert len(db.scalars(select(AuditLog).where(AuditLog.action == "activation_token_issued")).all()) == 3
    generator.close()


def test_deactivation_revokes_sessions_so_reactivation_does_not_revive_old_tokens(client):
    db, admin, generator = create_user(client, "admin@example.com", UserRole.ADMIN)
    headers = auth_header(client, db, admin)
    patient = client.post("/api/v1/patients", json=PATIENT, headers=headers).json()
    client.post("/api/v1/auth/activate", json={"token": patient["activation_token"], "password": "chosen-password"})
    token = {"Authorization": f"Bearer {_login(client, PATIENT['email'], 'chosen-password').json()['access_token']}"}
    assert client.get("/api/v1/auth/me", headers=token).status_code == 200
    for active in (False, True):
        assert client.patch(f"/api/v1/admin/patients/{patient['id']}/account", json={"is_active": active}, headers=headers).status_code == 200
    assert client.get("/api/v1/auth/me", headers=token).status_code == 401
    assert _login(client, PATIENT["email"], "chosen-password").status_code == 200
    generator.close()


def test_repeated_failed_sign_ins_lock_the_account_temporarily(client):
    db, user, generator = create_user(client, "target@example.com", UserRole.PATIENT)
    for _ in range(5):
        assert _login(client, "target@example.com", "wrong-password").status_code == 401
    locked = _login(client, "target@example.com")  # even the right password is refused while locked
    assert locked.status_code == 429 and int(locked.headers["Retry-After"]) > 0
    db.expire_all()
    assert db.scalars(select(AuditLog).where(AuditLog.action == "login_throttled")).first() is not None
    create_user(client, "other@example.com", UserRole.PATIENT)
    assert _login(client, "other@example.com").status_code == 200  # other accounts are unaffected
    generator.close()


def test_failed_sign_ins_from_one_address_are_limited_across_accounts(client, monkeypatch):
    monkeypatch.setattr("app.api.auth.get_settings", lambda: Settings(login_max_failures_per_ip=3, login_max_failures_per_account=100))
    db, user, generator = create_user(client, "real@example.com", UserRole.PATIENT)
    for index in range(3):
        assert _login(client, f"guess{index}@example.com", "wrong-password").status_code == 401
    assert _login(client, "real@example.com").status_code == 429
    generator.close()


def test_responses_carry_security_headers_and_a_request_id(client):
    response = client.post("/api/v1/auth/login", json={"email": "nobody@example.com", "password": "wrong-password"}, headers={"X-Request-ID": "trace-123"})
    assert response.headers["X-Request-ID"] == "trace-123"
    for header, value in {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Cache-Control": "no-store"}.items():
        assert response.headers[header] == value
    assert len(client.get("/api/v1/auth/me").headers["X-Request-ID"]) == 32  # generated when absent
    forged = client.get("/api/v1/auth/me", headers={"X-Request-ID": "x\" injected=1 " + "a" * 80}).headers["X-Request-ID"]
    assert len(forged) == 32 and "injected" not in forged  # unsafe IDs are replaced, not echoed


def test_unhandled_errors_return_a_generic_message(client):
    from app.db.session import get_db
    from app.main import app

    def broken():
        raise RuntimeError("secret connection string postgresql://user:pw@host/db")
        yield  # pragma: no cover

    app.dependency_overrides[get_db] = broken
    response = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer x"})
    assert response.status_code == 500 and "secret" not in response.text and response.json()["request_id"]


@pytest.mark.parametrize(("overrides", "message"), [
    ({"backend_cors_origins": "*"}, "BACKEND_CORS_ORIGINS"),
    ({"backend_cors_origins": ""}, "BACKEND_CORS_ORIGINS"),
    ({"database_url": "postgresql+psycopg://health_app:change-this-local-password@db:5432/x"}, "POSTGRES_PASSWORD"),
    ({"jwt_secret_key": "short"}, "JWT_SECRET_KEY"),
])
def test_production_refuses_unsafe_configuration(overrides, message):
    settings = Settings(**{"app_env": "production", "jwt_secret_key": "x" * 40, "backend_cors_origins": "https://hospital.example",
                           "database_url": "postgresql+psycopg://u:strong@db:5432/x", **overrides})
    with pytest.raises(RuntimeError, match=message):
        settings.validate_for_startup()


def test_production_accepts_safe_configuration():
    Settings(app_env="production", jwt_secret_key="x" * 40, backend_cors_origins="https://hospital.example",
             database_url="postgresql+psycopg://u:strong@db:5432/x").validate_for_startup()


def test_create_admin_command_bootstraps_one_administrator(client, monkeypatch):
    from app import manage
    from app.db.session import get_db

    from sqlalchemy.orm import sessionmaker

    generator = client.app.dependency_overrides[get_db]()
    engine = next(generator).get_bind()
    monkeypatch.setattr(manage, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setenv("ADMIN_PASSWORD", "short")
    with pytest.raises(SystemExit, match="at least 12"):
        manage.main(["create-admin", "--email", "Root@Example.com", "--first-name", "Root", "--last-name", "Admin"])
    monkeypatch.setenv("ADMIN_PASSWORD", "a-long-bootstrap-password")
    manage.main(["create-admin", "--email", "Root@Example.com", "--first-name", "Root", "--last-name", "Admin"])
    assert _login(client, "root@example.com", "a-long-bootstrap-password").json()["user"]["role"] == "ADMIN"
    with pytest.raises(SystemExit, match="already exists"):
        manage.main(["create-admin", "--email", "root@example.com", "--first-name", "Root", "--last-name", "Admin"])
    generator.close()


def test_duplicate_registrations_are_conflicts_not_server_errors(client):
    """Found by the end-to-end run: a duplicate patient email returned 500."""
    db, admin, generator = create_user(client, "admin@example.com", UserRole.ADMIN)
    headers = auth_header(client, db, admin)
    assert client.post("/api/v1/patients", json=PATIENT, headers=headers).status_code == 201
    for duplicate in (PATIENT, {**PATIENT, "email": "other@example.com"}):  # same email; same record number
        response = client.post("/api/v1/patients", json=duplicate, headers=headers)
        assert response.status_code == 409, response.text
    db.expire_all()
    assert len(db.scalars(select(AuditLog).where(AuditLog.action == "patient_account_created")).all()) == 1
    provider = {"name": "Synthetic Insurer", "code": "SYN-1"}
    assert client.post("/api/v1/insurance/providers", json=provider, headers=headers).status_code == 201
    assert client.post("/api/v1/insurance/providers", json=provider, headers=headers).status_code == 409
    generator.close()


PUBLIC_ROUTES = {("POST", "/api/v1/auth/login"), ("POST", "/api/v1/auth/activate"), ("GET", "/api/v1/health"), ("GET", "/api/v1/health/dependencies")}


def _dependency_calls(dependant):
    for item in dependant.dependencies:
        yield item.call
        yield from _dependency_calls(item)


def test_every_endpoint_except_the_public_ones_requires_authentication():
    """RBAC audit: no endpoint can be reached without a valid session, apart from sign-in, activation and health."""
    from fastapi.routing import APIRoute

    from app.auth import get_current_user
    from app.main import app

    unprotected = []
    routes = [route for route in app.routes if isinstance(route, APIRoute)]
    for route in routes:
        for method in route.methods:
            if (method, route.path) in PUBLIC_ROUTES:
                continue
            if get_current_user not in set(_dependency_calls(route.dependant)):
                unprotected.append(f"{method} {route.path}")
    assert len(routes) > 80 and unprotected == []


def test_health_endpoints_expose_no_patient_data(client):
    body = client.get("/api/v1/health/dependencies").json()
    assert set(body) <= {"database", "migration", "ollama", "models", "status"}


def test_a_fresh_token_survives_a_small_clock_step_but_expiry_is_still_enforced(client):
    """Defect: the demo seeder got 401 when the clock stepped back ~3 s between issuing and checking a fresh token."""
    from datetime import datetime, timedelta, timezone

    import jwt
    from sqlalchemy import update

    from app.auth import issue_access_token
    from app.core.config import get_settings
    from app.db.models import AuthSession

    db, admin, generator = create_user(client, "admin@example.com", UserRole.ADMIN)
    token, _ = issue_access_token(db, admin)
    db.commit()
    key = get_settings().jwt_signing_key()
    claims = jwt.decode(token, key, algorithms=["HS256"])
    issued_in_future = jwt.encode({**claims, "iat": datetime.now(timezone.utc) + timedelta(seconds=5)}, key, algorithm="HS256")
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {issued_in_future}"}).status_code == 200
    # The leeway does not extend a session: the server-side expiry is exact.
    db.execute(update(AuthSession).where(AuthSession.token_jti == claims["jti"]).values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
    db.commit()
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    generator.close()
