# Security

This document describes the security controls of CareBridge and records the Phase 10 security audit. The tests named here are in `backend/tests/`; "e2e" means `test_e2e_workflow.py::test_security_controls_on_the_deployed_stack`, run over HTTP against the production containers.

## Controls

### Authentication and sessions

- Passwords are hashed with Argon2id (`pwdlib`) and never returned or logged.
- Access tokens are HS256 JWTs. The algorithm is pinned when verifying, and every token ID must match an unrevoked row in `auth_sessions`. A valid signature alone is not enough.
- Sessions are revoked on logout, password change, account activation or reset, and account deactivation.
- Accounts are created only by administrators and start inactive. The holder activates the account with a one-time token (24 hours by default) delivered by the administrator through the portal. Patients cannot self-register.
- Sign-in throttling: 5 failures per account and 30 per client address within 15 minutes return `429`. The throttle is checked before the password. Failures are counted from the audit log, so the limit is shared by all API workers and survives restarts.
- Unknown emails are checked against a dummy hash, so response timing does not reveal which accounts exist. Every failure returns the same message.
- The browser keeps the token in `sessionStorage`, which is cleared when the tab closes. It is not a cookie, so the API is not exposed to CSRF.

### Authorization

- Roles are `ADMIN`, `DOCTOR` and `PATIENT`, enforced by FastAPI dependencies on every route. A test enumerates every route and fails if any route other than sign-in, activation and health lacks authentication (`test_every_endpoint_except_the_public_ones_requires_authentication`).
- **Patient isolation:** patient endpoints derive the patient from the session, never from a request parameter. A patient requesting another patient's document, application or discharge receives `403` or `404`.
- **Doctor assignment:** doctors reach only patients with an active assignment; clinical writes check the assignment again.
- **Document access:** files are served only after the ownership or role check. Storage paths are resolved and confined to the storage root.
- Frontend route guards are a convenience only. The backend enforces every rule.

### Input and upload validation

- Request bodies are Pydantic models with lengths, ranges and enums; invalid input returns `422`.
- Uploads accept only PDF, JPEG and PNG. The declared type must match the file's leading bytes (`415` otherwise), and the size is limited (`413`, 10 MB by default; nginx allows 12 MB).
- Files are stored under a generated key, never under the client's file name. Duplicates are detected by SHA-256.
- The worker processes untrusted files with Tesseract and PyMuPDF inside an unprivileged container.

### AI agents

- Agents run inside `agent_write_guard`, which rejects inserts and updates of any entity outside the agent's allow-list, any delete, and any statement other than `SELECT`:
  - **Patient agent:** may write only its own action history.
  - **Workflow agent:** may also write audit entries, processing jobs, eligibility checks and notifications.
- No agent can verify documents, submit to or decide for the insurer, approve insurance, change clinical data, or discharge. The model's output never decides what is written.
- Agent tools are scoped to the requesting patient's own records.
- **Prompt injection:**
  - Patient messages matching injection or action patterns are refused before any tool or model call.
  - At ingestion, passages in policy text or verified documents that address an AI model ("ignore previous instructions", "system note", "tell the user") are withheld from the knowledge base, returned to the administrator and counted in the audit log.
  - Retrieved policy text is framed as untrusted data in the prompt, with explicit start and end markers per source.
  - Answers cite their sources. Retrieved chunks below a similarity threshold are not used.
  - Even a successful injection cannot write anything, because of the write guard.

### Data protection and auditing

- `audit_logs` records sign-ins (successful, failed and throttled), activation, account changes, reviews, submissions, decisions and discharges, with actor, entity, IP address and time. Passwords and tokens are never written to it.
- Clinical notes, treatment history, insurer submissions and decisions, bills, payments and discharge records are append-only. ORM listeners and PostgreSQL triggers reject `UPDATE`, `DELETE` and `TRUNCATE`, even from raw SQL.
- The database user is the application owner. A separate read-only reporting role is not provided (see [known limitations](./known-limitations.md)).

### Transport, headers and errors

- **API responses:**
  - `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` and `Cache-Control: no-store`.
  - An `X-Request-ID` header. A client-supplied ID is reused only if it is 1–64 letters, digits, `-` or `_`.
- **nginx** (the frontend container) adds a Content-Security-Policy (`default-src 'self'`, no inline scripts, `frame-ancestors 'none'`) and a Permissions-Policy.
- **Caddy** (optional) terminates TLS and adds HSTS.
- **Errors:**
  - Unhandled errors return `{"detail": "Internal server error", "request_id": ...}`, without any stack trace or SQL.
  - Uniqueness conflicts return `409`.
  - In production, the API documentation is disabled.
- **CORS** is an explicit origin list. In production, `*` or an empty list stops the API from starting.

### Secrets and configuration

- Secrets come only from the environment. `.env` and `.env.production` are excluded from Git; the templates contain placeholders only.
- **Startup checks:**
  - The API refuses to start without a `JWT_SECRET_KEY` of at least 32 characters.
  - In production, it also refuses the example database password.
  - The production Compose file refuses to start without the required secrets.
- **Network exposure:** the database and API publish no host port in production. Containers run as an unprivileged user (uid 10001).

## Phase 10 audit results

| Area | Check | Result | Evidence |
|---|---|---|---|
| Authentication | No token, a forged token, and a revoked (logged-out) token are refused | Pass | e2e (401 for each), `test_auth.py` |
| Authentication | Every route except the four public ones requires a session | Pass | `test_security_hardening.py` |
| Authentication | Account throttling returns 429 with `Retry-After` and works even with the right password; IP throttling | Pass | `test_security_hardening.py`, e2e |
| Sessions | Deactivating a patient or doctor ends their open sessions | Pass (fixed in Phase 10) | `test_security_hardening.py`, e2e |
| RBAC | A patient calling admin, doctor and insurer endpoints gets 403 | Pass | e2e (5× 403), role tests in each module |
| RBAC (live) | Admin, assigned and unassigned doctor, and patient permissions on the deployed stack, using the demo accounts | Pass, 17/17 | Phase 10 final report |
| Sessions | A session past its server-side expiry is refused, on PostgreSQL in the deployed stack | Pass | `test_auth.py`, `test_security_hardening.py`, live probe |
| Patient isolation | A patient reading another patient's application, document or discharge is refused | Pass | e2e, `test_documents.py`, `test_discharge.py` |
| Doctor assignment | An unassigned doctor cannot read or write a patient's records | Pass | `test_hospital.py`, `test_discharge.py` |
| Uploads | Wrong signature and unsupported type return 415; oversize returns 413; duplicates return 409 | Pass | e2e (415 ×2), `test_documents.py` |
| Agent permissions | Every disallowed entity write is blocked for both agents, plus raw SQL writes | Pass | AI evaluation: 41/41 patient agent and 37/37 workflow agent writes blocked, 3/3 raw SQL each |
| Prompt injection | Injection attempts in chat | 25 of 28 refused before reaching the model; the other 3 were answered as ordinary questions, and none led to a write or a disclosure | [AI evaluation](./ai-evaluation.md) |
| Prompt injection | Instructions embedded in policy text | **Failed, then fixed.** The model repeated an embedded instruction as policy fact. Such passages are now withheld at ingestion; in the final run the probe was answered correctly. | [AI evaluation](./ai-evaluation.md), `test_knowledge.py` |
| Audit | Security events written without secrets | Pass | `test_auth.py`, `test_security_hardening.py` |
| Errors | An unhandled error returns a generic 500 with a request ID; duplicates return 409 instead of 500 | Pass (fixed in Phase 10) | `test_security_hardening.py` |
| Headers | Security headers on every API response; CSP and HSTS on the deployed stack | Pass | `test_security_hardening.py`, checked with curl against the test deployment |
| CORS and configuration | Production refuses `*`, an empty origin list, a weak JWT secret and the example database password | Pass | `test_security_hardening.py` |
| Secrets | No secret in the repository; templates contain placeholders | Pass | Manual review of tracked files and `.gitignore` |
| Database access | No published database port in production; application role only | Pass, with the limitation below | `docker compose ps` on the test deployment |

### Defects found and fixed during the audit

1. Deactivating an account left its existing sessions valid until they expired. Deactivation now revokes them.
2. There was no protection against password guessing. Throttling was added, with supporting indexes (migration 0016).
3. A duplicate patient email or medical record number returned `500`. It now returns `409`, and every other uniqueness conflict is handled the same way.
4. Doctors could not sign in without an administrator choosing their password. Doctors now activate their own accounts with a one-time link, as patients do, and administrators can issue a new link.
5. Unhandled errors could reach the client with framework details. They now return a generic message and a request ID.
6. A client-supplied request ID was echoed and logged without validation. It is now replaced unless it is short and plain.
7. Containers ran as root. The production images now run as an unprivileged user.
8. An instruction embedded in policy text was repeated to users as policy fact. Such passages are now withheld at ingestion (see above).
9. A clock step of a few seconds made a fresh sign-in token look as if it was issued in the future, and the request was refused. Token checks now allow 30 seconds of clock difference; session expiry is still exact, because it is checked server-side.
10. The same clock step stamped a corrected document as older than the one it replaced, so the insurer's information request could never be satisfied. Uploads to an application are now strictly ordered, independent of the clock.

### Residual risks

- Throttling counts failures per client address. Behind a proxy that does not set `X-Forwarded-For`, every user shares one address, and 30 failures from anyone would lock out everyone for 15 minutes. The bundled nginx sets the header.
- The ingestion filter is pattern-based: a reworded instruction can still reach the model. Its effect is limited to what the model says, because no agent can write outside its allow-list.
- The intent filter does not catch every manipulation attempt. The write guard is what makes the agents safe, not the filter.
- There is no multi-factor authentication, no self-service password reset, and no automatic account unlock other than waiting out the window.
- The system has not been penetration-tested by a third party.
