# Phase 8 acceptance audit: simulated insurance approval

This report covers the independent audit of Phase 8 against its acceptance criteria. It complements the [implementation report](phase-8-implementation-report.md). No Phase 9 or discharge work was started.

**Verdict: PHASE 8 COMPLETE – READY FOR PHASE 9.** All mandatory requirements pass after the five fixes below.

## Defects found and fixed

| # | Defect | Fix |
|---|---|---|
| 1 | Administrators were sent insurer notifications but had no way to read them. | `GET /insurer/notifications` (ADMIN, own notifications only), plus an "Insurer notifications" card on the admin applications page. |
| 2 | An insurer request stayed open when the replacement was uploaded before the decision but verified after it, so resubmission could be blocked for good. | Requests are now resolved against the documents in the submission's input snapshot: any newer, verified document of the requested type, other than the flagged or evaluated document, resolves the request. |
| 3 | The patient assistant misrouted insurer-decision questions. "Did the insurer approve my claim?" got a policy answer, and "Why was my claim rejected?" got a document-rejection answer. | A dedicated insurer-decision intent routes these questions to the application status. That answer states that the insurer's rules engine made the decision, not the assistant. |
| 4 | The patient documents page did not show insurer requests and could not replace a document the insurer had flagged. | Added an "Insurer requests" card with "Upload for this request", a "Replace (insurer request)" button on flagged documents, and a controlled document-type field. |
| 5 | Six forms read `event.currentTarget` after an `await`. React clears it by then, so after a successful save the user saw an error, the form did not reset, and lists did not reload. Two forms are on the Phase 8 path (patient replacement upload, simulated-insurer creation); four are older (provider, application, admission and patient creation). | The form element is captured before the `await` in all six handlers. |

Two pre-existing notes, not related to Phase 8:

- The browser logs a `404` for `favicon.ico`.
- The test run prints a `swigvarlink` deprecation warning from PyMuPDF.

## Requirement matrix

| Requirement | Status | Evidence |
|---|---|---|
| Simulated insurer service | Pass | `app/services/simulated_insurer.py`; one `SimulatedInsurer` per provider |
| Configurable rules | Pass | `PATCH /insurer/insurers/{id}`; validated rules (`422` on invalid rules); `rules_version` increments; UI test of configuration |
| Deterministic results | Pass | Pure `decide()`; repeated-input test; rules snapshot stored with each submission |
| Submission | Pass | `POST /insurer/applications/{id}/submissions`; claim reference `{code}-CLM-…` |
| Eligibility prerequisite | Pass | Latest check must be `ELIGIBLE`; re-checked at submission, and a failed re-check is persisted |
| Human-verified documents prerequisite | Pass | Staff-`VERIFIED` copy required for each required document; AI-processed but unverified documents are refused |
| APPROVED outcome | Pass | Unit, PostgreSQL and browser tests |
| REJECTED outcome | Pass | Unit and PostgreSQL tests |
| ADDITIONAL_INFORMATION_REQUIRED outcome | Pass | Unit, PostgreSQL and browser tests |
| MANUAL_REVIEW outcome | Pass | Unit, PostgreSQL and browser tests, including a bounded manual decision |
| Decision reasons | Pass | Reason plus a plain-language explanation for each rule |
| Coverage amount and conditions | Pass | Approved amount net of co-payment; conditions stored and shown |
| Reference numbers | Pass | Unique claim and decision references (database constraints) |
| Append-only history | Pass | ORM listeners and PostgreSQL triggers; live raw-SQL test |
| Additional-information workflow | Pass | Requests, next steps, outstanding-request blocker |
| Document resubmission | Pass | Linked replacement → worker → staff verification → resubmission → APPROVED, all in the browser |
| Admin frontend | Pass | Insurer panel, readiness, history, manual decision, configuration, notifications |
| Patient frontend | Pass | Status, decision, amount, reason, requirements, next steps; eligibility shown separately |
| Notification integration | Pass | Patient for every decision; submitter for information requests and manual reviews; both readable |
| Audit logging | Pass | Submission created and refused, decision, manual decision, configuration and denied access |

## Security

| Check | Status | Evidence |
|---|---|---|
| AI agents cannot approve insurance | Pass | Insurer tables are not in the workflow agent's write allow-list. The agent only prepares a read-only readiness report and waits for a human during manual review. |
| Patients cannot change insurer decisions | Pass | Every write endpoint is ADMIN-only (`403` tests). The status endpoint cannot set APPROVED or REJECTED. The assistant refuses override requests. |
| Unauthorized staff cannot submit or change applications | Pass | DOCTOR and PATIENT get `403`. Refusals and denied access attempts are audited. |
| History cannot be silently overwritten | Pass | ORM listeners and database triggers reject UPDATE, DELETE and TRUNCATE. Resubmissions append new rows. |
| Eligibility is not confused with approval | Pass | Separate fields and labels in the API, the UI and the assistant. A test checks that an eligible application is never shown as approved. |
| Patient isolation | Pass | Another patient gets `403`, and the attempt is audited. Patients do not see internal snapshots or IDs. |

## Tests

### Backend: real, in-process (SQLite, default run)

Result: **154 passed, 12 skipped** (the skipped tests are the live integration tests, which need a database URL).

- `tests/test_simulated_insurer.py` (34): rules validation, determinism, all four outcomes, precedence, submission prerequisites, duplicate submissions, resubmission, manual-decision bounds, authorization, immutability, patient views and agent boundaries.
- `tests/test_insurer_audit_probes.py` (18): regression tests for defects 1–3, inactive insurer, status-endpoint bypass, and eligibility-versus-approval wording.
- Phase 1–7 tests: all still pass.

### Backend: mocked

Result: **4 passed** (`-m mocked`). These are Phase 7 doubles for Ollama and pgvector. No Phase 8 test uses a mock; the decision engine is pure and is tested directly.

### Backend: live integration

Result: **12 passed** (`-m integration`). Runs against a disposable PostgreSQL 16 + pgvector database and live Ollama.

- 2 Ollama RAG tests (Phase 7).
- 1 migration test: fresh upgrade, downgrade, zero drift, and triggers rejecting raw UPDATE, DELETE and TRUNCATE.
- 8 PostgreSQL insurer flow tests: all outcomes, duplicates under row locks, resubmission, manual decision and history.
- 1 raw-SQL append-only trigger test.

### Browser walkthrough (real stack)

Result: **11 of 11 checks passed.**

- Setup: headless Edge against uvicorn, Vite and a disposable PostgreSQL database, using the real document worker.
- Admin flows: approve, manual review, information request, list, notifications and configuration.
- Patient flows: approved decision and information request.
- Full resubmission loop: patient replacement upload → worker → staff verification → resubmission → APPROVED, with history kept.

### Frontend

- `npm test`: 13 passed.
- `tsc -b`: clean.
- `npm run build`: succeeds.

## Data preservation

- Tests and walkthroughs used only disposable databases.
- The application database was backed up before migration `0014`, then upgraded with zero drift.
- No migration was edited after it was applied.
- No volume was removed.
