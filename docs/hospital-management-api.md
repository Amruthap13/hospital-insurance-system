# Hospital management API

All routes below are under `/api/v1` and require a valid bearer token unless noted otherwise. Backend role and resource authorization is enforced independently of the frontend.

## Administration

- `GET /admin/dashboard` â€” administrator-only live patient totals, pending insurance/document/discharge queue counts and the five most recently registered patients.
- `GET /admin/audit-logs?limit=&offset=&action=` â€” administrator-only, read-only, paginated audit events; action is an exact optional filter.
- `GET /admin/patients?search=&is_active=` — search/filter patients.
- `PATCH /admin/patients/{patient_id}` — edit patient profile fields.
- `PATCH /admin/patients/{patient_id}/account` — activate/deactivate the patient account. Deactivation revokes every open session of that account immediately (Phase 10).
- `POST /admin/patients/{patient_id}/activation-token`, `POST /admin/doctors/{doctor_id}/activation-token` — issue a fresh one-time activation link (Phase 10). Use it when the first link expired, or as an administrator-initiated password reset: using the link sets a new password and revokes existing sessions. Audited as `activation_token_issued`; the token is returned once and never logged.
- `POST /patients` — register a patient and issue an activation token to an administrator.
- `GET /admin/doctors`, `POST /admin/doctors` — list/register doctors. Since Phase 10, registration returns a one-time `activation_token`, as patient registration does; doctors activate their own account.
- `PATCH /admin/doctors/{doctor_id}` — update doctor profile/department.
- `PATCH /admin/doctors/{doctor_id}/account` — activate/deactivate a doctor account. Deactivation revokes open sessions.
- `GET/POST/PATCH /admin/departments[/{department_id}]` — manage departments.
- `POST /admin/assignments` and `DELETE /admin/assignments/{assignment_id}` — manage active doctor-patient assignments.
- `GET/POST /admin/admissions` — create and review admission history.

## Doctor clinical workflow

- `GET /doctor/patients` — active assignments for the authenticated doctor.
- `GET /doctor/patients/{patient_id}/admissions` — admission history for an assigned patient.
- `POST /doctor/patients/{patient_id}/treatments` — add diagnosis and treatment notes. An optional `admission_id` links the treatment to an active admission; the doctor portal defaults to the patient's active admission. Adding an open treatment to a clinically ready admission withdraws its readiness (`READINESS_REVOKED`, with notifications).
- `GET /clinical/patients/{patient_id}/treatments` — read treatments for an authorized patient.
- `PATCH /doctor/treatments/{treatment_id}` — edit the treating doctor’s notes. Since Phase 9 the replaced values are kept as a `TREATMENT_REVISION` clinical note, and a discharged treatment can no longer be edited (`409`).
- `PATCH /doctor/treatments/{treatment_id}/status` — moves a treatment `ADMITTED → TREATMENT_ONGOING → READY_FOR_DISCHARGE`.
  - A doctor may withdraw readiness: `READY_FOR_DISCHARGE → TREATMENT_ONGOING`.
  - Phase 9 changes:
    - `DISCHARGED` is set only by an administrator's final discharge (`400` here).
    - For a treatment linked to an admission, `READY_FOR_DISCHARGE` requires the clinical records the discharge policy demands (`409` with `blockers`).
    - Status changes on a discharged admission are refused (`409`).
    - Treatments can only be added to an active admission.
- `POST /doctor/patients/{patient_id}/documents` — upload PDF/JPEG/PNG medical records up to 10 MB for an assigned patient.

Every treatment status update appends `previous_status`, `status`, `changed_by_user_id`, timestamp, and notes to `treatment_status_history`. AI code has no route or dependency capable of writing clinical records.

## Patient read-only views

- `GET /patients/me` — personal profile.
- `GET /patient/me/admissions` — own admission details.
- `GET /patient/me/doctor` — active assigned doctors.
- `GET /patient/me/treatments` — own treatment status and history.
- `GET /patient/me/notifications` — own notifications.

Patients cannot address another patient’s resource through these routes. Doctors cannot access patient data without an active assignment.

## Phase 4 insurance management

Insurance configuration and application routes are under `/api/v1/insurance` and are independently authorized by the backend.

- `GET/POST /providers` and `PATCH /providers/{id}` — administrator-only provider CRUD, contact details, duplicate validation, and activation/deactivation.
- `GET/POST /schemes` and `PATCH /schemes/{id}` — provider-owned scheme configuration, eligibility conditions, policy notes, and active state.
- `GET/POST /packages` and `PATCH /packages/{id}` — scheme-owned package configuration, coverage limits, benefits, exclusions, conditions, and active state.
- `GET/POST /policies` — effective-dated immutable policy versions with deterministic rules and required/optional document requirements. New future versions close an open predecessor at the day before their effective date; existing applications retain their original policy-version foreign key.
- `GET /applications` — administrator application list; `POST /applications` — creates an application only for an active admission and valid active provider/scheme/package/policy association.
- `GET /applications/{id}` and `GET /patient/me` — administrator access or patient self-access only; another patient’s application returns `403`.
- `PATCH /applications/{id}/status` — administrator-controlled `DRAFT → SUBMITTED → UNDER_REVIEW` tracking only. Insurer approval is deliberately not simulated.
- `POST /applications/{id}/eligibility` — administrator-only deterministic validation using configured `MIN_AGE`, `MAX_AGE`, `PATIENT_ACTIVE`, `ADMISSION_REQUIRED`, and `ADMISSION_REASON_CONTAINS` rules. It returns structured reasons and stores an eligibility result separately from approval.

Eligibility also evaluates policy validity, configured waiting periods, requested coverage against package limits, required application fields, and mandatory policy documents. Application history is available at `GET /applications/{id}/history`. Run `python -m app.seed_insurance_fixtures` only in development/test environments to create clearly labelled simulated policy data.

OCR, AI extraction, document classification, RAG, chatbot, insurer approval automation, and discharge management are intentionally outside Phase 4.

## Phase 5 insurance documents

- `POST /documents/patient/applications/{application_id}` accepts PDF/JPEG/PNG uploads for the authenticated patient, validates signatures and size, records a SHA-256 hash, and schedules background processing.
- `GET /documents/mine`, `GET /documents/{id}`, and `GET /documents/{id}/download` enforce patient ownership; `GET /documents/queue` and `PATCH /documents/{id}/review` are administrator-only.
- Processing stores OCR, rule-based classification, confidence/review flags, and structured extraction separately from original files. Human verification is independent of automated processing.
- Rejection and resubmission decisions are persisted in document review and status-history records; a corrected upload carries `resubmission_of_id` and preserves the original file/review history. OCR/classification/extraction never approve documents or insurance applications. Processing is queued durably in PostgreSQL and handled by the separate `document-worker` Compose service.

## Phase 5 durable processing and Phase 6 policy knowledge

- New document uploads create durable `document_processing_jobs` rows. The `document-worker` Compose service claims jobs with PostgreSQL row locks, retries failures, and persists terminal status.
- `POST /knowledge/ingest` is administrator-only and accepts exactly one verified document or policy-version identifier. Unverified documents are rejected. It returns `{chunks_created, withheld_passages}`: since Phase 10, sentences that address an AI model ("ignore previous instructions", "tell the user") are withheld from the knowledge base and listed so the administrator can review the source; their count is audited as `knowledge_passages_withheld`.
- `POST /knowledge/search` and `POST /knowledge/query` are restricted to administrators and doctors. Retrieval supports provider, scheme, package, policy-version, and source-status filters; doctors are limited to configured policy knowledge and cannot query patient-linked OCR chunks through this API.
- Knowledge chunks use cleaned text, LangChain semantic chunking, Ollama embeddings, PostgreSQL pgvector cosine search, and preserved source metadata. Grounded responses include source/policy-version citations and report insufficient evidence.
- `GET /knowledge/evaluation` is administrator-only and runs the versioned live retrieval question set against PostgreSQL and Ollama, returning relevance, source-reference, and unsupported-question metrics. It reports service unavailability rather than fabricating evaluation results.
- Knowledge content cannot verify documents, approve applications, modify clinical data, or access unrestricted database operations. Ollama models must be pulled into the configured local Ollama instance before ingestion/query generation is available.

## Phase 7 LangGraph agents

Routes are under `/api/v1/agents`. Authorization is enforced by FastAPI role dependencies and by `agent_write_guard` (backend code), never by the language model.

### Patient assistance agent (`PATIENT` only)

- `POST /patient/chat` — body `{message, conversation_id?, application_id?}`. `application_id` must belong to the caller (`404` otherwise). Returns `{conversation_id, run_id, intent, answer, sources[], limitations[]}`.
- `GET /patient/conversations` and `GET /patient/conversations/{id}` — the caller's own conversations only (`404` for anyone else's).

Graph: `authorize → classify_intent → (refuse | unsupported | collect_facts → respond)`. Intents are deterministic: `PROFILE`, `APPLICATION` (status history and latest deterministic eligibility, explicitly not approval), `MISSING_DOCUMENTS`, `DOCUMENT_STATUS`, `REJECTION` (staff reason plus resubmission path), `POLICY` (pgvector retrieval scoped to the patient's own policy version and a grounded Ollama answer citing `[SOURCE n]`), `HELP`, `UNSUPPORTED`, and the refusals `REFUSE_ACTION`, `REFUSE_DATABASE`, `REFUSE_OTHER_PATIENT`, and `REFUSE_CLINICAL`. Patient facts are rendered from backend data, never paraphrased by the model. Only chunks meeting `KNOWLEDGE_MIN_SIMILARITY` are cited. When Ollama is unavailable, the policy answer states that, with no fabricated text. A document requirement is satisfied by a non-rejected document linked by `document_requirement_id`, or else by a matching `document_type` (case and punctuation insensitive). The deterministic eligibility service uses the same rule.

### Insurance workflow agent (`ADMIN` only)

- `POST /workflow/applications/{application_id}` — runs the workflow (`404` unknown application, `409` if a run is already in progress).
- `POST /workflow/runs/{run_id}/resume` — resumes a `WAITING_*` run as a new run linked by `parent_run_id`. The old run becomes `RESUMED`, and state is re-read from the database. Any other status returns `409`.
- `GET /workflow/applications/{application_id}/runs` and `GET /runs/{run_id}` — execution history with per-node actions.

Graph: `load_application → coordinate_processing → detect_missing_information → notify_patient → route → {await_processing | await_human_review | await_insurer | await_patient | run_eligibility → prepare_insurer_submission | closed} → finish`.

- Uploaded documents without a processing job are queued, and documents whose worker retries are exhausted are routed to human review.
- Patients receive one deduplicated notification listing missing documents.
- `await_human_review` is the human-review interruption (`WAITING_HUMAN`), which continues only after staff record a decision through `PATCH /documents/{id}/review`.
- `await_insurer` (`WAITING_HUMAN`) is used while the simulated insurer's manual review is pending. Unresolved insurer information requests are treated as missing documents (`await_patient`) and returned as `insurer_requests`.
- `prepare_insurer_submission` returns a read-only `insurer_submission` readiness report (`ready`, `blockers`). The agent never submits to the insurer and cannot record a decision.
- `run_eligibility` invokes the same deterministic service as `POST /insurance/applications/{id}/eligibility`, with the trigger recorded in the result details.
- Each node commits atomically. Transient database failures are retried up to `AGENT_MAX_NODE_ATTEMPTS` (each retry is recorded as a `RETRYING` action). Other failures mark the run `FAILED` with a sanitized error and return `503`.

### Authority boundary

During a graph run, the patient agent may write only `agent_actions`. The workflow agent may write only `agent_actions`, `notifications`, `document_processing_jobs`, `eligibility_checks`, and `audit_logs`. Any other insert, update or delete, and any non-`SELECT` statement, raises `AgentAuthorityError`. The work is rolled back and the run is marked `FAILED` with `authority_violation`, and the API returns `403`. Neither agent can verify documents, submit to or decide for the simulated insurer, approve insurance, modify medical or treatment information, change discharge status, read another patient's data, or run arbitrary SQL.

## Phase 8 simulated insurer

All routes are under `/api/v1/insurer`. The simulated insurer is a development simulation. Its decisions come only from a deterministic rules engine (`app/services/simulated_insurer.py`); no LLM or agent takes part.

### Configuration (`ADMIN` only)

- `GET /insurers`, `POST /insurers` `{provider_id, code, name, rules?, is_active?}`, `PATCH /insurers/{id}` `{name?, rules?, is_active?}`.
- One simulated insurer per insurance provider (`409` on a duplicate). Rules are validated (`422` on unknown keys or out-of-range values), and every rules change increments `rules_version`.
- Rule keys:
  - `auto_approve_limit`
  - `co_payment_percent`
  - `excluded_admission_reasons`
  - `apply_package_exclusions`
  - `manual_review_admission_reasons`
  - `required_extracted_fields`
  - `additional_documents[{above_amount, document_type, reason?}]`
  - `bill_amount_check{document_type, field, tolerance_percent}`
  - `max_submissions`
  - `standard_conditions`

### Submission and decisions

- `GET /applications/{application_id}` (`ADMIN`, or the owning `PATIENT`; others get `403`, and the attempt is audited as `insurer_access_denied`) returns `{application_status, summary, submissions[]}`.
  - Administrators also receive `readiness{ready, blockers[]}`, each submission's input snapshot and rules snapshot, and reviewer IDs.
  - Patients receive the summary, decisions, reasons, conditions, requests and next steps only.
- `POST /applications/{application_id}/submissions` (`ADMIN`) validates the following, and returns `409 {message, blockers[]}` naming every failed check:
  - the application exists (`404`);
  - its status is `SUBMITTED` or `UNDER_REVIEW` for a first submission, or `INFORMATION_REQUIRED` for a resubmission;
  - there is no pending manual review and no final decision (duplicate submissions are refused);
  - the admission belongs to the patient and is not cancelled;
  - a requested amount is set;
  - the policy version belongs to the package and was in effect on the admission date;
  - the package, scheme and provider are active, and an active simulated insurer is configured;
  - every required document has a staff-`VERIFIED` copy;
  - the latest eligibility check is `ELIGIBLE`. Eligibility is then re-evaluated at submission; a failed re-check is kept and the submission refused.

  It then snapshots the inputs and rules, and the engine decides immediately. Returns `201` with the full state.
- `POST /submissions/{submission_id}/manual-decision` (`ADMIN`, acting as the simulated insurer's reviewer):
  - Body: `{decision: APPROVED|REJECTED|ADDITIONAL_INFORMATION_REQUIRED, reason, approved_amount?, conditions[], missing_requirements[{document_type, reason?}]}`.
  - Allowed only while the latest decision of the latest submission is `MANUAL_REVIEW`.
  - An approval may not exceed the requested amount after co-payment.

### Decision outcomes

| Decision | When | Application status |
|---|---|---|
| `REJECTED` | Too many submissions, amount above the coverage limit, or the admission reason matches an exclusion | `REJECTED` (final) |
| `ADDITIONAL_INFORMATION_REQUIRED` | A required field is unreadable in a verified document, a required document is missing, or an amount-based extra document is missing | `INFORMATION_REQUIRED` |
| `MANUAL_REVIEW` | Above the automatic approval limit, the admission reason needs review, or the requested amount exceeds the bill beyond tolerance | `UNDER_REVIEW` |
| `APPROVED` | All rules pass; the approved amount is the requested amount minus the co-payment, with conditions | `APPROVED` (final) |

- **Precedence:** REJECTED > ADDITIONAL_INFORMATION_REQUIRED > MANUAL_REVIEW > APPROVED.
- **Explanations:** every decision stores each rule's outcome and plain-language explanation, and gets a unique reference number.
- **Notifications:** the patient is notified of every decision; the submitting administrator is also notified of information requests and manual reviews.
  - Patients read theirs at `GET /patient/me/notifications`.
  - `GET /insurer/notifications` (`ADMIN`) returns the caller's own `INSURER_DECISION` notifications, newest first, at most 50. Other administrators' notifications are not included.

### Additional information and resubmission

- An information request lists `missing_requirements`.
- The patient uploads a new document of the requested type. It may be linked with `resubmission_of_id` to the exact document the insurer flagged (`POST /documents/patient/applications/{id}`), as well as to rejected documents.
- A request is resolved once a document of the requested type meets all three conditions:
  - it is staff-`VERIFIED`;
  - it is not the document the insurer flagged, nor the one it evaluated;
  - it was uploaded after the document the insurer evaluated (from the submission's input snapshot).

  So a document uploaded earlier but verified only after the decision also resolves the request. Until then, a resubmission is refused with `INSURER_REQUEST_OUTSTANDING`.
- The patient documents page lists open insurer requests with an "Upload for this request" action. A flagged document shows "Replace (insurer request)", which uploads the replacement linked to it.
- A resubmission is a new submission (`submission_number + 1`, linked by `previous_submission_id`). Earlier submissions and decisions are kept.

### Immutability and audit

- `insurer_submissions` and `insurer_decisions` are append-only. SQLAlchemy listeners reject ORM updates, deletes and bulk `UPDATE`/`DELETE`, and PostgreSQL triggers reject `UPDATE`, `DELETE` and `TRUNCATE` from any client.
- Audit events:
  - `insurer_submission_created`
  - `insurer_submission_refused`
  - `insurer_decision_recorded`
  - `insurer_manual_decision_recorded`
  - `simulated_insurer_created`
  - `simulated_insurer_updated`
  - `insurer_access_denied`
- `GET /insurance/applications*` and `GET /insurance/patient/me` include an `insurer` summary on each application.

## Phase 9 discharge management

All routes are under `/api/v1/discharge`. Every write is audited, and every clinical, billing and discharge record is append-only. Clinical notes, billing statements, payments, discharge events, discharge records and treatment-status history reject updates and deletes in the ORM and, on PostgreSQL, through triggers.

### Clinical readiness (assigned `DOCTOR` only)

A doctor who is not assigned to the patient gets `403`, and the attempt is audited as `discharge_access_denied`.

- `GET /doctor/patients/{patient_id}/admissions` — returns, for each admission, its treatments with status history, the clinical checks, current clinical notes and their full history, readiness events and the discharge record.
- `POST /doctor/admissions/{admission_id}/notes` — body `{note_type, content}`.
  - `note_type` is one of `FINAL_DIAGNOSIS`, `TREATMENT_SUMMARY`, `DISCHARGE_RECOMMENDATION`, `DISCHARGE_SUMMARY`, `DISCHARGE_INSTRUCTIONS` or `PROGRESS_NOTE`.
  - A new note supersedes the previous note of the same type; it never overwrites it.
- `POST /doctor/admissions/{admission_id}/summary-document` — multipart `file` (PDF, JPEG or PNG, at most 10 MB) plus an optional `summary`. The file content must match its declared type (the same signature check as patient document uploads); otherwise `415` and nothing is stored. It stores the file under `discharge-summaries/` and records a `DISCHARGE_SUMMARY` note that references it.
- `POST /doctor/admissions/{admission_id}/ready` — marks the doctor's ongoing treatments on the admission `READY_FOR_DISCHARGE`.
  - Requires started treatment and the clinical records the policy demands; otherwise `409` with `blockers`.
  - Care handover: a doctor also answers for open treatments whose treating doctor is no longer assigned to the patient. Their status history notes the handover. A doctor who is still assigned keeps sole ownership of their treatments.
  - The admission becomes **clinically ready** once every open treatment, from every treating doctor, is ready. A `CLINICALLY_READY` event is then recorded, and the patient, active administrators and the other treating doctors are notified.
- `POST /doctor/admissions/{admission_id}/revoke-readiness` — body `{reason}`. Returns the doctor's treatments to `TREATMENT_ONGOING`, records `READINESS_REVOKED`, and notifies the patient and staff.

### Administrative discharge (`ADMIN` only)

- `GET /admin/queue` — admitted patients, clinically ready first. Each entry has its state, readiness, outstanding requirements, insurance outcome and balance.
- `GET /admin/admissions/{admission_id}` — the full review: evaluation (every check, billing and insurance), treatments, clinical notes and history, discharge events and the discharge record.
- `POST /admin/admissions/{admission_id}/billing` — body `{line_items: [{description, amount}], notes}`. Records a new bill version; earlier versions are kept.
- `POST /admin/admissions/{admission_id}/payments` — body `{amount, method: CASH|CARD|BANK_TRANSFER|CHEQUE|OTHER, reference, notes}`. Requires a bill. The payment may not exceed the outstanding patient balance.
- `POST /admin/admissions/{admission_id}/requirements/{code}/resolve` — resolves one of the policy's administrative requirements.
- `POST /admin/admissions/{admission_id}/exceptions` — body `{code, reason (at least 10 characters)}`. Waives one failing billing, insurance or administrative requirement, as the policy allows.
  - Clinical requirements can never be waived (`403`).
  - Refusals are audited (`discharge_exception_refused`).
  - An exception records the condition it waives (`details.basis`): the bill version and balance for `BILLING_SETTLED`, the number of bill versions for `BILLING_STATEMENT`, and the insurer outcome for `INSURANCE`. If the condition changes (a corrected bill, a higher balance, a different insurer outcome), the exception no longer applies: the check shows it under `stale_exception`, and a new exception is needed. A lower balance on the same bill keeps the exception.
- All write endpoints lock the admission row, so concurrent bills get distinct versions and concurrent payments cannot exceed the balance; a conflicting write returns `409`.
- `POST /admin/admissions/{admission_id}/complete` — body `{administrative_notes}`.
  - Locks the admission and re-validates every requirement; if any is unmet, it returns `409 {message, blockers}` and audits `discharge_refused`.
  - On success it writes the discharge record, sets the admission and its ready treatments to `DISCHARGED` (with history), records `DISCHARGE_COMPLETED`, and notifies the patient and the treating doctors.
  - A second completion returns `409` (`ALREADY_DISCHARGED`, also enforced by a unique constraint).
- `GET /admin/history` — completed discharge records.
- `GET /policy`, `PUT /policy` — body `{rules}`. Validated rules (`422` on invalid rules), versioned.

### Validation rules

| Check | Category | Waivable |
|---|---|---|
| `ADMISSION_ACTIVE` | Clinical | Never |
| `CLINICALLY_READY` — every open treatment on the admission is `READY_FOR_DISCHARGE` | Clinical | Never |
| `CLINICAL_RECORDS` — `required_clinical_notes` recorded | Clinical | Never |
| `DISCHARGE_DOCUMENTATION` — discharge summary written or uploaded (`require_discharge_summary`) | Clinical | Never |
| `BILLING_STATEMENT` — a bill is recorded (`require_billing_statement`) | Billing | If the policy allows |
| `BILLING_SETTLED` — total − insurer-covered amount − payments ≤ 0 (`require_settled_balance`) | Billing | If the policy allows |
| `INSURANCE` — the insurer outcome is recorded and its configured effect permits discharge | Insurance | If the policy allows |
| one check per `administrative_requirements` entry | Administrative | If the policy allows |

### Insurance outcomes and discharge

The insurer decision affects who pays, never clinical readiness. Doctors can always mark a patient ready. The applicable outcome comes from the admission's insurance application: an approved application takes precedence; otherwise the latest one applies. Eligibility is never treated as approval. The effect of each outcome is configurable in `insurance_outcomes`:

| Outcome | Default effect |
|---|---|
| `APPROVED` | `COVERED`: the approved amount (at most the bill) is deducted from the patient's share. |
| `REJECTED` | `SELF_PAY`: the patient is responsible for the bill. Discharge is not blocked. |
| `NO_APPLICATION` | `SELF_PAY` |
| `MANUAL_REVIEW`, `ADDITIONAL_INFORMATION_REQUIRED`, `NOT_SUBMITTED` | `EXCEPTION_REQUIRED`: a clinically necessary discharge may proceed once an administrator records an exception with a reason. |

Only `APPROVED` may be `COVERED`.

### Patients and notifications

- `GET /patient/me` (`PATIENT`) — the patient's own admissions only. Each includes:
  - treatment status, discharge state and readiness, with patient-friendly outstanding items;
  - final diagnosis, treatment summary, recommendations, discharge summary and instructions;
  - billing, with the final snapshot after discharge;
  - the insurance decision;
  - the discharge record.

  Internal checks, rules, staff notes (including notes on bills and payments) and identifiers are not included.
- `GET /documents/{document_id}/download` — discharge summary files only. Available to the owning patient, an assigned doctor or an administrator; others get `403`, and the attempt is audited.
- `GET /notifications` (`ADMIN`, `DOCTOR`) — the caller's own `DISCHARGE` notifications. Patients read theirs at `GET /patient/me/notifications`.
- Notifications are sent for readiness, readiness withdrawal, bills, payments, exceptions (to other administrators) and final discharge.

### Audit events

`clinical_note_recorded`, `clinical_readiness_marked`, `clinical_readiness_revoked`, `billing_statement_recorded`, `patient_payment_recorded`, `discharge_requirement_resolved`, `discharge_exception_authorized`, `discharge_exception_refused`, `discharge_refused`, `discharge_completed`, `discharge_policy_updated`, `discharge_access_denied`.

### AI agents

No agent may write any discharge record. Clinical notes, billing statements, payments, discharge events, discharge records, treatment status and admission status are all outside every agent write allow-list. So agents cannot diagnose, change treatment status, mark patients clinically ready or finalize a discharge. The patient assistant refuses such requests.

## Phase 10 conventions that apply to every endpoint

- **Conflicts:** a request that would break a uniqueness rule (a duplicate email, medical record number, code or reference) returns `409` with a plain message, never `500`.
- **Errors:** an unexpected server error returns `500 {"detail": "Internal server error", "request_id": "..."}`. The details go only to the server log, under the same request ID.
- **Request IDs:** every response carries `X-Request-ID`. A client may send its own (up to 64 letters, digits, `-` or `_`); otherwise the server generates one.
- **Security headers:** every API response sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` and `Cache-Control: no-store`.
- **Authentication:** every endpoint except `POST /auth/login`, `POST /auth/activate`, `GET /health` and `GET /health/dependencies` requires a valid session. A test enumerates every route to enforce this (`tests/test_security_hardening.py`).
- **Health:** `GET /health` returns `200 {"status":"ok","database":"ok"}`, or `503` when the database is unreachable. `GET /health/dependencies` reports the database, the applied migration revision, Ollama reachability and whether each configured model is installed, with `status` `ok` or `degraded`. Neither returns any patient data.
- **API documentation:** `/docs`, `/redoc` and `/openapi.json` are available in development and disabled when `APP_ENV=production`.
