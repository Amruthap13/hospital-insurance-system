# CareBridge frontend

Phase 3 provides the role-based React/TypeScript/Tailwind frontend portals for the hospital and insurance system.

## Implemented

- Public hospital landing page at `/` with login navigation and generic service, insurance-support, patient-support, and privacy information.
- Role-choice sign-in for Hospital Faculty / Admin (provisioned staff email) and Patient (hospital-issued Patient ID), using backend `POST /api/v1/auth/login`.
- Patient recovery guidance at `/forgot-password`; reset links remain single-use administrator-issued activation links until the hospital configures a verified delivery channel.
- Administrator dashboard with live registered/active patient, pending approval, document review and discharge queue totals from `/api/v1/admin/dashboard`, plus recently registered patients.
- Administrator-only audit log page with action filtering, backed by `/api/v1/admin/audit-logs`.
- Role-based redirects for `PATIENT`, `DOCTOR`, and `ADMIN` users.
- Protected React Router routes with separate navigation shells for each role.
- Patient dashboard, profile, insurance, documents, application tracking, notifications, and care assistant routes.
- Patient overview loads the signed-in patient’s own profile, admissions, assigned doctor, treatment, insurance, documents, discharge progress, and notifications through `/me` or session-scoped APIs.
- Doctor dashboard, assigned patients, patient details, medical records, treatment management, and discharge routes.
- Admin dashboard and management routes for patients, doctors, departments, admissions, insurance, documents, applications, discharges, reports, and users.
- Patient profile loaded from `GET /api/v1/patients/me`.
- Admin patient registration, editing, activation/deactivation, search, doctor registration/account control, department management, doctor assignment, and admission history screens connected to the hospital APIs.
- Doctor assigned-patient, patient-details, admission, treatment-note/status, discharge-readiness, and medical-record upload screens connected to the hospital APIs.
- Patient admission, assigned-doctor, treatment-status/history, and notification screens connected to the hospital APIs.
- Patient insurance view connected to `/api/v1/insurance/patient/me`, showing provider, scheme, package, policy version, application status, deterministic eligibility results, and next steps.
- Admin insurance management connected to provider, scheme, package, policy-version, application, and eligibility APIs with form validation, loading, empty, and error states.
- Insurance package displays include waiting periods and clearly mark simulated development fixtures; patient views keep eligibility separate from application status.
- Patient insurance-document uploads, authenticated downloads, processing status, explicit rejected-document resubmission, and admin verification/rejection queue use the live `/api/v1/documents/*` API. Admins can inspect OCR and extraction results; these remain unverified processing output until an authorized human review decision.
- Admin policy knowledge uses `/api/v1/knowledge/ingest` and `/api/v1/knowledge/search` to index configured policy versions and inspect retrieved source chunks. It does not expose a patient chatbot or approval workflow.
- Patient care assistant (`/patient/chat`) uses `/api/v1/agents/patient/*`. Patients can select one of their applications and reopen saved conversations. Answers show numbered policy citations (`[SOURCE n]`, policy version, section, relevance) and any limitations.
- Admin insurance applications include a workflow agent panel. Admins can start a run, resume a run waiting for human review, processing, or the patient, and see each run's outcome, deterministic eligibility result, and step-by-step execution history (including retries and failures). Formatting helpers live in `src/agentFormat.ts` and are unit-tested in `tests/agents.test.mjs`.
- Responsive desktop/mobile layouts, keyboard-friendly controls, loading states, error states, and explicit unavailable-endpoint states.

## Authentication and authorization

The frontend stores only the returned bearer access token and user summary in `sessionStorage`; it does not use `localStorage`, print credentials, or log tokens. Logout calls `POST /api/v1/auth/logout` before clearing the client session. Any authenticated API request receiving HTTP 401 clears the client session and redirects to `/login`, covering expired and revoked backend sessions.

Frontend route guards improve navigation and user experience but are not the security boundary. The backend independently validates the signed JWT, checks the persisted session/revocation state, checks the active user, and enforces role/resource permissions. In particular, patient self-access is restricted to `/patients/me`, and doctor access to another patient requires an active doctor-patient assignment.

## Current backend integration scope

The hospital-management backend APIs are implemented in [hospital.py](../backend/app/api/hospital.py), Phase 4 insurance APIs in [insurance.py](../backend/app/api/insurance.py), and Phase 5 document APIs in [documents.py](../backend/app/api/documents.py). No fabricated patient, insurance, doctor, admission, treatment, or notification records are displayed.

## Validation

From `frontend/`:

```bash
npm install
npm run build
npm test
```

When running Vite directly on the host, the `/api` proxy defaults to `http://localhost:8000`. Docker Compose sets the proxy target to `http://backend:8000` for the container network. Override `VITE_DEV_API_PROXY_TARGET` when using another backend address.

The backend authorization tests are in `backend/tests/`. Run them from the repository root with the configured Python environment:

```bash
pytest backend/tests
```

For an end-to-end API check, start the backend and database using the repository’s documented development setup, then sign in through the frontend with a real seeded account. Do not use synthetic browser session values as evidence of backend authorization; they only validate client-side route behavior.
