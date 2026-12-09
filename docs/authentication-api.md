# Authentication API

All routes use the `/api/v1` prefix. Access tokens are signed JWT bearer tokens and are also recorded in `auth_sessions`; logout revokes the matching token ID. Passwords use Argon2id through `pwdlib` and are never returned by the API.

## Endpoints

| Method | Endpoint | Authorization | Behavior |
| --- | --- | --- | --- |
| `POST` | `/auth/login` | Public | Accepts staff email/password or patient ID/password, with an optional `portal` discriminator (`STAFF` or `PATIENT`). Returns a bearer token only when credentials and selected portal role match. The patient ID is the hospital-issued `medical_record_number`; it is resolved on the server and never grants access to another patient. Invalid credentials or portal mismatch return a generic `401`; inactive accounts return `403`. After repeated failures it returns `429` with `Retry-After` (see below). |
| `POST` | `/auth/logout` | Bearer token | Revokes the current token. |
| `GET` | `/auth/me` | Bearer token | Returns the authenticated user identity and role. |
| `POST` | `/auth/password` | Bearer token | Changes the current password after verifying the existing password and revokes all existing sessions, including the current one. |
| `POST` | `/auth/activate` | Public, one-time token | Activates a staff-created patient or doctor account and sets its password (at least 8 characters). The token works once and expires after `ACTIVATION_TOKEN_EXPIRE_HOURS`. Existing sessions of the account are revoked, so a reissued link also serves as an administrator-initiated password reset. |
| `POST` | `/admin/patients/{id}/activation-token`, `/admin/doctors/{id}/activation-token` | `ADMIN` | Issues a fresh one-time activation token and invalidates the previous one. |
| `POST` | `/patients` | `ADMIN` | Creates an inactive patient account and profile. If no legacy medical record number is provided, the backend generates a unique Patient ID and returns it with the profile. The one-time activation token is returned once for delivery through an approved staff workflow. Patients cannot self-register. |
| `GET` | `/patients/me` | `PATIENT` | Returns only the authenticated patient’s profile. |
| `GET` | `/patients/{patient_id}` | `ADMIN`, assigned `DOCTOR` | Returns an authorized patient profile. Doctors are limited to active doctor-patient assignments. |

## Role boundaries

- `ADMIN` can create patient accounts and access administrative patient profiles.
- `DOCTOR` can access only actively assigned patients; future clinical write endpoints must apply the same assignment check.
- `PATIENT` can access only `/patients/me` and cannot create accounts or access another patient’s profile.
- Authentication is backend-enforced; frontend route visibility is not an authorization control.
- Successful logins, failed logins, logout, password changes, activation, and staff patient-account creation write non-sensitive events to `audit_logs`; raw passwords and tokens are never recorded.

## Sign-in throttling (Phase 10)

Failed sign-ins are counted from the `login_failed` audit events, so the limit holds across API worker processes and restarts:

- more than `LOGIN_MAX_FAILURES_PER_ACCOUNT` (default 5) failures for one email, or
- more than `LOGIN_MAX_FAILURES_PER_IP` (default 30) failures from one client address,

within `LOGIN_FAILURE_WINDOW_MINUTES` (default 15) returns `429 Too many failed sign-in attempts` with a `Retry-After` header, even when the password is right. Each refusal is audited as `login_throttled`. The throttle is checked before the password, and unknown emails are checked against a dummy hash, so timing does not reveal whether an account exists. Behind the bundled nginx (and any proxy that sets `X-Forwarded-For`), the address is the real client address.

## Session revocation

A session ends when its token expires (`ACCESS_TOKEN_EXPIRE_MINUTES`) and is revoked immediately on logout, password change, account activation or reset, and account deactivation.

## Activation in the portal

The admin portal shows the activation link (`/activate#token=...`) once, with a copy button, after registering a patient or doctor and after **New activation link**. The token is in the URL fragment, which browsers do not send to the server; the activation page removes it from the address bar after use.

Patient recovery is administrator-assisted: an administrator verifies the patient's identity through the hospital's established process, then issues a new one-time activation link. There is no configured email/SMS delivery service, so the public `/forgot-password` page provides support instructions and never returns a token or confirms that an ID exists.
