# Hospital Portal Implementation Plan

## Phase 1: Existing codebase analysis

### Architecture and technologies

- **Frontend:** React 18, TypeScript, Vite, Tailwind CSS and React Router 7. The application is currently concentrated in `frontend/src/App.tsx` with shared styling in `frontend/src/index.css`.
- **Backend:** Python 3.12, FastAPI, Pydantic 2, SQLAlchemy 2 and Alembic. Routers are under `backend/app/api/`; business logic and AI workflows are under `backend/app/services/`.
- **Persistence:** PostgreSQL with pgvector; UUID primary keys; SQLAlchemy relationships; one linear Alembic migration chain. Local uploaded files are stored in generated-key paths under `storage/`; metadata, status histories and processing jobs are in PostgreSQL.
- **Deployment:** Docker Compose for development and production, nginx for the frontend/API proxy, an optional Caddy HTTPS proxy, and a separate document worker. Ollama serves local chat and embedding models.
- **AI/document dependencies:** Tesseract and PyMuPDF provide OCR, LangGraph/LangChain implement bounded agents, Ollama serves local models, and pgvector stores policy embeddings. Despite the original request describing LLM extraction, current document classification and field extraction use deterministic rules and labelled-field patterns; the LLM is used for policy answers, not document extraction.

### Existing schema and records

The current SQLAlchemy schema already includes user identities and sessions, patients, doctors, departments and assignments, admissions, treatments and append-only treatment history, insurance providers/schemes/packages/policy versions/rules/requirements/applications and histories, document metadata/reviews/status history/OCR/classification/extraction/jobs, eligibility checks, policy knowledge chunks, agent conversations/runs/actions, simulated insurer submissions/decisions, clinical notes, billing, payments, discharge policies/events/records, notifications and audit logs. Relationships, foreign keys, uniqueness constraints, indexes and append-only protections are represented in models and migrations. The migrations preserve data and the documented upgrade command is additive.

No live application database was queried during this repository review. The `.env` and runtime storage are present but excluded from inspection of secret values or patient content. Existing automated tests use synthetic records; the project documentation also describes a synthetic demo seed. Therefore, the current number and contents of deployed patient records are **not verified here**.

### Authentication and authorization

- `users` has `ADMIN`, `DOCTOR` and `PATIENT` roles; `auth_sessions` stores JWT IDs, expiration and revocation state.
- Passwords are hashed with Argon2id (`pwdlib`). Login is throttled using audit records. Tokens are checked against active server-side sessions; logout and account deactivation revoke sessions.
- `backend/app/manage.py create-admin` provisions the first administrator; no public staff registration endpoint exists. Administrators create doctor and patient accounts. A one-time activation link lets the account holder set a password. No password or credential is stored in source.
- The current `/api/v1/auth/login` accepts email and password for all roles. The current login screen is shared across roles and says “Email address.” Patient self-registration is disabled. Patients do have a hospital-issued `medical_record_number`, but it is not currently a login identifier.
- There is no self-service password recovery delivery channel. An administrator can issue a fresh single-use activation link, which also resets the password after the patient receives it out of band. No email/SMS service is configured.
- Backend route dependencies enforce roles and doctor assignment checks. Patient routes resolve the profile from the authenticated user, and agent/document access is ownership-scoped. Frontend route guards only control display and are not relied on for authorization.

### APIs, routes and workflows

All API routers are mounted below `/api/v1`: health, authentication, patients, hospital operations, insurance, documents, knowledge, agents, simulated insurer and discharge. The project’s Phase 10 report states that 97 routes are documented. Existing endpoints cover staff-managed accounts, assignments and admissions, treatment and chronological status updates, doctor clinical notes, patient-owned document uploads/downloads, OCR processing and human review, deterministic eligibility, insurance application history, simulated insurer processing, patient notifications, RAG, assistant/workflow agents and human-controlled discharge.

The frontend already has patient, doctor and administrator workspaces. They include patient profile/admission/treatment/doctor/notifications/insurance/documents/chat/discharge views; doctor assignments, records, treatment and discharge readiness; and administrator patient/doctor/department/assignment/admission/insurance/document/knowledge/application/discharge modules. Before this work, the administrator and doctor dashboard component showed placeholders and no dashboard-summary endpoint existed; individual patient and clinical pages used the existing database-backed APIs. Insurance approval remains a staff/simulated-insurer decision, document verification remains a human review, and discharge requires explicit authorized workflow steps.

**Verified public-navigation gap:** `frontend/src/App.tsx` has no public landing route. Unauthenticated `/` and unknown paths redirect to `/login`. There is no public overview/contact page or role-choice step before the common login form.

### Existing tests and baseline

- Backend suite: 223 collected; first run ended **197 passed, 16 skipped, 11 errors**. The errors were pytest setup failures because its default temporary directory under the user profile is inaccessible in this sandbox (`PermissionError` scanning `%TEMP%`); the final rerun with a repository-local basetemp completed without setup errors (see final verification).
- Frontend unit tests: **18 passed, 0 failed** (`npm.cmd test`).
- Frontend production build: **blocked by sandbox access** when esbuild tried to read above the workspace while loading `vite.config.ts`; TypeScript checking later passed; the production bundle remains blocked by the same sandbox access restriction.
- The final report in `docs/phase-10-final-report.md` records earlier acceptance results (including backend, live integration, end-to-end and browser checks). Those historical results are not a substitute for this checkout’s baseline run.

### Proposed changes, in order

1. **Public entry and login navigation: implemented:** Added a responsive public landing page at `/`, generic hospital/service/contact guidance, and prominent Login navigation. Login now offers separate Faculty/Admin and Patient choices.
2. **Patient login identifier: implemented:** `POST /api/v1/auth/login` accepts staff email/password or the patient's hospital-issued medical record number/password. The optional `portal` value binds the attempt to STAFF or PATIENT on the backend. New patient IDs are generated by the backend when omitted; the admin registration form no longer asks staff to invent one. Existing API clients may still supply a legacy medical record number.
3. **Account recovery: administrator-assisted:** Added a public recovery information route. It instructs patients to contact hospital support; staff can issue the existing one-time activation/reset link after identity checks. It neither discloses whether an ID exists nor returns reset credentials. Self-service link delivery remains unavailable without a verified email/SMS channel.
4. **Reuse and surface existing dashboards: implemented:** Existing clinical, insurance, document, agent, and discharge services remain in place. Added an administrator-only dashboard endpoint and replaced the prior placeholder admin dashboard with database-backed totals and recent registrations. Counts distinguish currently admitted patients, pending insurance applications, documents needing human review, and unique patients whose admissions are clinically ready for discharge.
5. **Verification and documentation: complete within sandbox limits:** Added backend tests for generated IDs, patient ID login, role mismatch, live dashboard data/access, and administrator-only audit review. Updated README and API docs. Existing live PostgreSQL/Ollama/E2E/browser acceptance was not rerun in this environment.

### Authorization matrix (existing backend model)

| Capability | Administrator | Doctor / faculty | Patient |
|---|---|---|---|
| Manage staff accounts, roles and global operations | Yes | No | No |
| Register/manage patient account | Yes | No | No |
| Read assigned patient clinical records | Yes | Assigned patients | Own records only |
| Add/update clinical treatment and notes | Administrative operations are separate from clinical authorship | Assigned patients | No |
| Upload own supporting documents | Staff may upload for a patient | Staff may upload where authorized | Own application only |
| Verify documents / process claims | Authorized reviewer workflows | Not claim approval | No |
| Decide insurance or finalize discharge | Authorized administrative workflow | Clinical readiness only | No |
| Ask AI for policy/patient assistance | Workflow agent for authorized application | No patient-decision authority | Own data and policy only |

The API remains authoritative for each permission; this table summarizes current documented role boundaries and must be checked against endpoints when implementing changes.

## Material limitations found before implementation

- Patient sign-in now uses the hospital record number. The portal receives a backend-generated `HSP-<year>-<random>` ID at registration; the API still accepts a supplied legacy record number for existing integrations.
- No secure self-service reset channel exists without verified email/SMS delivery; admin-assisted one-time reset is implemented.
- Current document extraction is rule-based rather than LLM-based, and document results remain subject to human verification.
- A public hospital name/address/contact directory is not configured in the current environment. New public copy must use explicitly generic or environment-configurable organization details rather than inventing factual contact data.
- Real production data, account counts, current migration revision and current stored document contents were not inspected during this read-only analysis.

## Phase 1 inspection sources

Reviewed the repository file inventory; root and frontend READMEs; dependency manifests; frontend routes and styling; backend API routers, auth implementation, schemas, SQLAlchemy models, configuration, admin bootstrap command and migrations; architecture, schema, API, AI and security documentation; and existing test suites and Phase 10 acceptance report.


## Implementation outcome

### Files changed

- `frontend/src/App.tsx`: public landing page, role-choice sign-in, patient ID login, recovery guidance, live admin dashboard.
- `frontend/src/index.css`: responsive public-site, role-choice, recovery and dashboard styles.
- `backend/app/schemas.py`: backward-compatible login fields and optional legacy registration ID.
- `backend/app/api/auth.py`: patient ID resolution and server-side portal-role matching, retaining session, hash, throttle and audit behavior.
- `backend/app/api/patients.py`: backend-generated patient IDs when no legacy ID is supplied.
- `backend/app/api/hospital.py`: admin-only live dashboard and audit-log endpoints.
- `backend/tests/test_auth.py`: patient ID generation/login, portal role, dashboard and audit-log permission coverage.
- `README.md`, `frontend/README.md`, `docs/authentication-api.md`, `docs/hospital-management-api.md`: setup, workflow and API documentation.
- `PORTAL_IMPLEMENTATION_PLAN.md`: this analysis and implementation record.

### Schema and migration changes

None. The existing `patients.medical_record_number` unique column is reused; no existing database records or uploaded files were changed.

### New/changed routes and components

- New `GET /api/v1/admin/audit-logs` (ADMIN only): paginated recent events with an optional exact action filter. New `GET /api/v1/admin/dashboard` (ADMIN only): total registered patients, currently admitted distinct patients, submitted/under-review insurance applications, documents awaiting human review, unique patients with clinically ready admissions, and up to five recent registrations.
- Updated `POST /api/v1/auth/login`: accepts `{email, password, portal: STAFF}` or `{patient_id, password, portal: PATIENT}`. Legacy email/password clients may omit `portal`.
- Updated `POST /api/v1/patients`: if no legacy medical record number is provided, the server creates an `HSP-<year>-<random>` identifier, protected by the existing unique database constraint.
- New frontend routes `/`, `/forgot-password`, and `/admin/audit`; `/login` now provides account-type selection. Administrators can review and filter audit events in the protected portal. The patient overview now loads the authenticated patient's own profile, admission, assigned doctor, treatment, insurance, documents, notifications, and discharge data. Existing protected patient, doctor, and admin routes remain.

### Final verification

- Backend suite: **213 passed, 16 skipped, 0 errors** (`pytest --basetemp=./.pytest-run-final`). The initial run using pytest default user-profile temp location had 11 sandbox `PermissionError` setup errors; the final run used an in-workspace temp location. The 16 skips require live PostgreSQL/Ollama or a deployed E2E stack, which were unavailable here.
- Frontend unit suite: **18 passed, 0 failed** (`npm.cmd test`).
- TypeScript: **passed** (`npx.cmd tsc -b`).
- Vite production build: **blocked by the sandbox**. esbuild was denied access while resolving the parent directory (`Cannot read directory "../../..": Access is denied`) and loading `frontend/vite.config.ts`. No successful bundle is claimed.
- No live database was queried or modified. PostgreSQL/Ollama integration, deployed-stack E2E, and browser acceptance were not rerun.

### Remaining limitations

- Patient password recovery requires hospital support and an administrator-issued one-time link; no verified outbound delivery channel is configured.
- Public-facing hospital contact details are generic because no verified phone number, address, or support email is configured.
- Patient registration retains an internal email field for account provisioning, but patients do not use it to sign in.
- Existing accepted Phase 10 limitations remain, including a simulated insurer, no MFA, pattern/template-dependent document extraction, and no real-patient/regulatory assessment. See `docs/known-limitations.md` and `docs/phase-10-final-report.md`.
- Create the first administrator through the existing `python -m app.manage create-admin ...` command; it prompts for the password or reads `ADMIN_PASSWORD`. Do not place a password in command arguments.
