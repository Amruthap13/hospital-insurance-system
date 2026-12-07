# Phase 9 acceptance report: discharge management

Date: 2026-12-05. This report covers an independent audit of the Phase 9 implementation described in the [Phase 9 implementation report](./phase-9-implementation-report.md). Phase 10 has not been started.

## Result

All 17 mandatory requirements and the AI-agent restriction pass. The audit found six defects; all are fixed and each has a regression test. No database migration was needed for the fixes. Existing data and migrations are unchanged: the application database is still at `20261205_0015`.

## Defects found and fixed

Each defect has a regression test in `backend/tests/test_discharge_audit_probes.py`. Every probe failed before its fix and passes after it.

| # | Defect | Effect | Fix |
|---|---|---|---|
| 1 | The discharge summary upload checked only the declared content type, not the file content. | A file of any kind could be stored as a "PDF" discharge summary. | The upload now uses the same signature check as patient documents (`SIGNATURES` in `app/api/documents.py`). A mismatch returns `415` and nothing is stored. |
| 2 | An exception waived a requirement code permanently. | A waiver for a balance of 50 also waived a later balance of 5000 after a bill correction. Likewise, a waiver for an unsubmitted claim also covered a later manual-review decision. | Each exception records its `basis`, the condition it waived. It applies only while that condition still holds. For a balance, the exception also holds if the balance on the same bill has dropped. Otherwise the check reports a `stale_exception` and a new exception is needed. The new exception references the one it replaces. |
| 3 | Adding a treatment to a clinically ready admission did not update the discharge state. | The live evaluation said "not ready", but the discharge history, queue state and patient notification still said "ready". | `add_treatment` now calls `sync_discharge_state`. This records `READINESS_REVOKED` and notifies the patient and staff. |
| 4 | The patient view included staff notes on bills and payments, both live and in the discharge record's billing snapshot. | Internal administrative remarks were shown to patients. | The patient view and the non-internal discharge record remove `notes` from statements and payments. Staff views are unchanged. |
| 5 | Only the treating doctor could mark a treatment ready. Clinical requirements cannot be waived. | If the treating doctor was unassigned, the patient could never be discharged. | Care handover: an assigned doctor also answers for open treatments whose treating doctor is no longer assigned. The status history records "care handover from Dr. X". A doctor who is still assigned keeps sole ownership of their treatments. |
| 6 | Bill and payment writes did not lock the admission. The doctor treatment page could not link a treatment to an admission. | Concurrent payments could together exceed the balance. Treatments added in the portal never counted toward discharge readiness. | Every discharge write locks the admission row (`SELECT … FOR UPDATE`), and a unique-constraint conflict returns `409`. The doctor treatment form has an admission selector, which defaults to the active admission. |

## Requirement matrix

Key to the evidence columns:

- **S**: SQLite API tests (`tests/test_discharge.py`, `tests/test_discharge_audit_probes.py`).
- **PG**: live PostgreSQL integration tests.
- **UI**: browser walkthrough.

| # | Requirement | Result | Evidence |
|---|---|---|---|
| 1 | Doctor clinical readiness workflow | Pass | S: `test_clinical_readiness_requires_assignment_started_treatment_and_records`, `test_every_treating_doctor_must_mark_their_own_treatment_ready`, `test_readiness_can_be_withdrawn_and_history_is_kept`, handover probe. UI: doctor steps. |
| 2 | Assigned-doctor authorization | Pass | S: `test_role_authorization_matrix`. Unassigned doctors get `403`, audited as `discharge_access_denied`. The handover probe also covers ownership. |
| 3 | Treatment history preservation | Pass | S: `test_clinical_records_are_superseded_never_overwritten`, `test_clinical_billing_and_discharge_history_is_append_only`. Treatment edits are recorded as `TREATMENT_REVISION`. PG: trigger test. |
| 4 | Discharge summary creation | Pass | S: written and uploaded summaries, upload signature probe. UI: upload and download. |
| 5 | Required clinical documentation | Pass | `CLINICAL_RECORDS` and `DISCHARGE_DOCUMENTATION` checks are never waivable. UI: readiness is refused while records are missing. |
| 6 | Administrative discharge queue | Pass | S: `test_queue_orders_ready_patients_first_and_lists_blockers`; the queue state updates after a new treatment (probe). |
| 7 | Billing validation | Pass | S: `test_billing_statements_are_versioned_and_payments_validated`. PG: concurrent bills and payments. UI: invalid line items and overpayment are refused. |
| 8 | Insurance decision integration | Pass | S: approved, rejected and pending outcomes (manual review, additional information required, not submitted). The decision reference is stored on the discharge record. |
| 9 | Exception handling | Pass | S: `test_exceptions_never_waive_clinical_requirements_and_follow_policy`, stale-exception probes. UI: only waivable checks are offered. |
| 10 | Final discharge authorization | Pass | S: completion is admin-only and fully re-validated. PG: concurrent completion produces one record. |
| 11 | Discharge record persistence | Pass | S: `test_full_self_pay_discharge_persists_complete_record_and_history`. PG: the record cannot be changed (trigger). |
| 12 | Discharge status history | Pass | S: event-state probe (`IN_TREATMENT → CLINICALLY_READY → DISCHARGED`). Events are append-only. |
| 13 | Patient discharge information | Pass | S: `test_patients_only_see_their_own_discharge_information`, notes-redaction probe. UI: the patient pages. |
| 14 | Admin discharge interface | Pass | UI: queue, review, bill, payment, requirements, exception, completion, history and policy editor. |
| 15 | Notifications | Pass | S: readiness, withdrawal, bill, payment, exception and discharge notifications. UI: staff notification card. |
| 16 | Audit logging | Pass | S: every write and every refusal is audited (see the API doc's audit event list). |
| 17 | Patient data isolation | Pass | S: other patients get `403` on records and summary downloads. Patients see no staff notes, rules or internal identifiers. |
| — | AI agents cannot alter clinical or discharge status | Pass | S: `test_agents_cannot_diagnose_change_treatment_mark_ready_or_discharge`. Clinical notes, treatments, statuses, bills, payments, events and discharges are outside every agent write allow-list. The patient assistant refuses such requests. |

### Scenarios requested by the audit

All of the following are covered by the tests named above:

- not ready and ready patients
- missing clinical documents
- outstanding billing
- each insurance outcome (approved, rejected, additional information required, manual review)
- authorized exceptions, including stale ones
- unauthorized doctor and admin actions
- duplicate discharge attempts (sequential and concurrent)
- preservation of historical records (ORM guards and PostgreSQL triggers)

## Test inventory

| Suite | Command | Result |
|---|---|---|
| Backend default (SQLite, real code, nothing mocked) | `python -m pytest -q` | 181 passed, 15 skipped. The skipped tests are live tests that are excluded without the integration environment. |
| Backend mocked (LLM stubs) | `python -m pytest -q -m mocked` | 4 passed |
| Backend live integration (PostgreSQL 16 + pgvector, Ollama, disposable databases) | `python -m pytest -q -m integration` | 15 passed, including 3 Phase 9 PostgreSQL tests: triggers, concurrent completion, and concurrent bills and payments |
| Frontend unit | `npm test` | 18 passed |
| TypeScript | `npx tsc -b` | No errors |
| Production build | `npm run build` | Built |
| Browser walkthrough (headless Edge, real API on a disposable database) | — | 7/7 passed: doctor, admin and patient flows for self-pay and insurer manual review, and policy validation |

Phase 9 test count: 20 SQLite tests in `test_discharge.py` (with parametrized cases), 7 audit probes, 3 PostgreSQL integration tests and 5 frontend helper tests.

The integration tests use only freshly created `discharge_it_*` databases, which are dropped afterwards. The application database `health_insurance` was not used for testing.

## Notes

- The browser console shows only expected `404`, `409` and `422` responses from deliberately refused actions. The `404` for the favicon predates Phase 9.
- Exceptions recorded before this fix have no `basis`, so they are treated as stale and must be re-authorized. Exceptions on completed discharges are unaffected, because the record keeps its validation snapshot.
