# Phase 8 implementation report: simulated insurance approval system

**Date:** 2026-12-05. **Scope:** a configurable simulated insurer, staff submission, a deterministic decision engine, append-only decision history, the additional-information workflow, admin and patient frontends, AI integration limits, security and tests.

**Not in scope:** the discharge workflow was not built. Existing functionality and data are preserved: all Phase 1–7 tests still pass, and the project database was backed up and upgraded in place with zero schema drift.

## Summary

| Requirement | Status | Where |
|---|---|---|
| 1. Simulated insurer service | Done | `backend/app/services/simulated_insurer.py`, table `simulated_insurers` |
| 2. Application submission with validation | Done | `POST /api/v1/insurer/applications/{id}/submissions`, `submission_blockers()` |
| 3. Deterministic decision engine | Done | `decide()`, a pure function of the submission's stored inputs and rules |
| 4. Approval records and append-only history | Done | tables `insurer_submissions` and `insurer_decisions`; ORM listeners and PostgreSQL triggers |
| 5. Additional-information workflow | Done | insurer requests, linked document resubmission, gated resubmission to the insurer |
| 6. Admin frontend | Done | "Insurer" panel on applications; "Simulated insurers" configuration card |
| 7. Patient frontend | Done | insurer status, decision, amount, reason, requests and next steps on the insurance page |
| 8. AI integration | Done | workflow agent reports readiness only; agents cannot write insurer records |
| 9. Security | Done | RBAC, ownership checks, audit events, immutable history |
| 10. Testing | Done | 34 SQLite tests, 9 live PostgreSQL tests, 5 frontend tests; full suites green |

## Design

### Simulated insurer and configuration

- Each insurance provider can have one `SimulatedInsurer`, holding validated JSON rules (`InsurerRules`; unknown keys and out-of-range values are rejected) and a `rules_version`.
- Administrators manage insurers through `/insurer/insurers`. Every rules change increments the version.
- Each submission stores a copy of the rules it was decided with, so later changes never alter past decisions.
- `python -m app.seed_insurance_fixtures` creates a clearly labelled development insurer with `DEFAULT_RULES`. It runs only in development or test environments.

Configurable rules (all synthetic):

| Rule | Effect |
|---|---|
| `max_submissions` | Rejects a submission beyond the limit |
| Coverage limit (package) | Rejects amounts above the package's `coverage_limit` |
| `excluded_admission_reasons` (+ package `exclusions` when `apply_package_exclusions`) | Rejects matching admission reasons |
| `required_extracted_fields` | Requests information when a field cannot be read in the verified document |
| `additional_documents` | Requests an extra document for claims above an amount |
| `manual_review_admission_reasons` | Sends matching admissions to manual review |
| `auto_approve_limit` | Sends larger claims to manual review |
| `bill_amount_check` | Sends to manual review when the requested amount exceeds the extracted bill amount beyond a tolerance; requests information when the bill amount cannot be read |
| `co_payment_percent`, `standard_conditions` | Set the approved amount (requested amount minus co-payment) and the conditions attached to approvals |

### Deterministic decision engine

`decide(inputs, rules)` is a pure function:

- It evaluates the rules in a fixed order, recording `{rule, outcome, explanation}` for each one, including rules that pass.
- Precedence: `REJECTED` > `ADDITIONAL_INFORMATION_REQUIRED` > `MANUAL_REVIEW` > `APPROVED`.
- The same inputs always produce the same decision. A test replays a stored submission's inputs and rules and gets the stored decision back.
- No LLM, embedding or agent is involved.

`MANUAL_REVIEW` is the insurer's own human step. An administrator acting as the simulated insurer's reviewer records the outcome through a separate, audited endpoint. That decision:

- must be approve, reject or request information;
- needs a reason;
- cannot approve more than the requested amount after co-payment;
- is recorded with the source `MANUAL_REVIEWER` and the reviewer's identity.

### Submission validation

Submission is refused with `409 {message, blockers[]}`, listing every failed check, unless all of these hold:

- **Application state:**
  - the application exists;
  - its status is `SUBMITTED` or `UNDER_REVIEW` for a first submission, or `INFORMATION_REQUIRED` for a resubmission;
  - no manual review is pending and no final decision exists (this rules out duplicate submissions).
- **Patient and admission:**
  - the admission belongs to the application's patient and is not cancelled;
  - a positive requested amount is set.
- **Policy and insurer:**
  - the policy version belongs to the package and was in effect on the admission date;
  - the package, scheme and provider are active;
  - an active simulated insurer is configured for the provider.
- **Documents and eligibility:**
  - every required document has a copy verified by hospital staff (`DOCUMENT_MISSING` or `DOCUMENT_NOT_VERIFIED` otherwise);
  - the latest eligibility check is `ELIGIBLE`. Eligibility is then re-evaluated at submission time; if the result is no longer eligible, the failed check is kept for audit and the submission is refused.
- **Resubmission only:** every insurer request has been resolved by a newer document that staff have verified.

The application row is locked (`SELECT … FOR UPDATE`) during submission. A unique constraint on `(application_id, submission_number)` also rejects any concurrent duplicate.

### Records and history

**Each submission stores:**

- application, insurer and submission number;
- link to the previous submission;
- claim reference;
- submitter and submission time;
- policy version;
- the eligibility check made at submission;
- requested amount;
- snapshots of the inputs and rules.

**Each decision stores:**

- decision, reason, approved amount and conditions;
- requested information;
- per-rule explanations;
- a unique reference number;
- source (engine or manual reviewer), engine version and response time.

**Application status:** each decision moves the application to the matching status: `APPROVED`, `REJECTED`, `INFORMATION_REQUIRED` (new) or `UNDER_REVIEW`. The change is recorded in the existing application history, and each decision notifies the patient. Information requests and manual reviews also notify the submitting administrator.

**Immutability is enforced at two levels:**

1. SQLAlchemy `before_flush` and `do_orm_execute` listeners reject every ORM update, delete and bulk statement on the two tables, for all sessions.
2. Migration 0014 installs PostgreSQL triggers rejecting `UPDATE`, `DELETE` and `TRUNCATE`, so raw SQL fails too.

The existing `insurance_approvals` placeholder table is left unused and documented as such.

### Additional-information workflow

1. The engine, or a manual reviewer, returns `ADDITIONAL_INFORMATION_REQUIRED` with structured `missing_requirements`. Examples: an unreadable bill amount, which names the flagged document; a missing diagnostic report for claims above a configured amount.
2. The patient and the administrator are notified. The patient page and assistant show the outstanding requests and next steps.
3. The patient uploads a new document. The upload endpoint now also accepts `resubmission_of_id` pointing at the exact document the insurer flagged, in addition to rejected documents. Other verified documents still cannot be linked.
4. Staff verify the new document. A request is resolved only by a newer, staff-verified document of the requested type. Until then, resubmission is refused with `INSURER_REQUEST_OUTSTANDING`.
5. Staff resubmit. This creates submission *n + 1*, linked to the previous one; all earlier submissions and decisions remain.

### AI integration

The insurance workflow agent gained two graph steps:

- `await_insurer` waits (`WAITING_HUMAN`) while the insurer's manual review is pending.
- `prepare_insurer_submission` runs after eligibility and reports `{ready, blockers}` using the same read-only check as the endpoint.

The agent also treats unresolved insurer requests as missing documents, so it notifies the patient and routes to `await_patient`.

The agent cannot submit or decide. The insurer tables are not in its write allow-list, so `agent_write_guard` rejects any attempt (tested by fault injection).

The patient assistant reports the insurer decision, amount, reason and next steps from backend data. It states that the decision was made by the insurer's rule-based system. Requests to overturn, reverse, revoke or approve are refused; `overturn`, `reverse` and `revoke` were added to the action-verb list.

### Security

| Control | Implementation |
|---|---|
| RBAC | Configuration, submission and manual decisions require `ADMIN`; patients and doctors get `403`; unauthenticated requests get `401`. |
| Ownership | Patients can read the insurer state of their own applications only. Other attempts return `403` and are audited (`insurer_access_denied`). |
| Data minimisation | Patient views omit input and rules snapshots, readiness, submitter and reviewer IDs, and engine internals. |
| Audit | `insurer_submission_created`, `insurer_submission_refused`, `insurer_decision_recorded`, `insurer_manual_decision_recorded`, `simulated_insurer_created/updated`, plus the eligibility re-check record. |
| Immutable history | ORM listeners and PostgreSQL triggers. |
| No AI authority | Write guard allow-lists exclude all insurer tables. |

## Frontend

- **Admin, Applications:** each application row shows the insurer state and decision. An "Insurer" panel shows:
  - readiness, with each blocker;
  - a Submit / Resubmit button;
  - the summary and claim reference;
  - insurer requests and whether each is resolved;
  - the manual-review form, only when a review is pending;
  - the full decision history: every submission and decision, with source, reference, amount, conditions and per-rule outcomes.
- **Admin, Insurance management:** a "Simulated insurers" card lists insurers and their rules version, lets admins edit rules as JSON (validated by the server, saved as a new version), and add an insurer.
- **Patient, Insurance information:** submission status, insurer decision and reference, approved amount, rejection reason, conditions, outstanding requests and next steps.
- **Errors:** API errors now render readable text for submission blocker lists and validation errors (previously `[object Object]`).
- **Code:** display logic lives in `src/insurerFormat.ts` and is unit-tested.

## Database migration

`20261205_0014_phase8_simulated_insurer.py` is additive: three tables, their foreign-key indexes, and the triggers. The new tables are registered in the frozen baseline (`0001`'s `LATER_TABLES`).

| Check | Result |
|---|---|
| Fresh PostgreSQL: upgrade → downgrade → upgrade | Zero drift from the models |
| Triggers tested | Yes |
| Project database | Backed up first, then upgraded from `20261205_0013` to `20261205_0014`; zero drift; all four triggers present |

## Test results

| Suite | Result |
|---|---|
| Backend default run | **136 passed**, 12 skipped (live tests need configured services) |
| Phase 8 SQLite (`tests/test_simulated_insurer.py`) | 34 passed |
| Live integration (`-m integration`; PostgreSQL 16 + pgvector, Ollama) | **12 passed** |
| Frontend `npm test` | **12 passed** (5 new insurer tests) |
| TypeScript `tsc -b` | Clean |
| Production build | Succeeds |

The 12 live integration tests are:

- 2 Ollama RAG tests;
- the migration round trip with the trigger check;
- 8 insurer flows on an Alembic-migrated PostgreSQL database;
- 1 raw-SQL trigger test on real decisions.

The 34 Phase 8 SQLite tests cover:

- **Decision outcomes:** each one through the engine (9 parametrized cases) and through the API (approved, rejected, manual review resolved, additional information then resubmission); precedence; determinism; replay of stored decisions.
- **Eligibility restrictions:** not checked; stale ELIGIBLE then failed re-check, which is kept for audit.
- **Document requirements:** missing; present but not staff-verified.
- **Other preconditions:** draft status, policy not in effect, admission mismatch, no insurer configured, unknown application.
- **Duplicate submissions:** a pending manual review, a final decision, and the database unique constraint.
- **Resubmission:** linking only flagged documents; refused until a verified replacement exists; history preserved across submissions.
- **Unauthorized decisions:** patient and doctor submit, decide and configure attempts (`403`); unauthenticated requests (`401`); manual decisions out of order, out of bounds or of the wrong type.
- **History:** ORM update, delete and bulk-update rejection; rules versioning that leaves past snapshots unchanged.
- **Patient isolation:** cross-patient access (`403`, audited); the patient view hides internal fields; `/insurance/patient/me` is scoped.
- **AI boundary:**
  - the workflow agent reports readiness but creates no submission or decision;
  - it waits during manual review and relays insurer requests;
  - 3 compromised-node attempts (create decision, create submission, set APPROVED) are rejected with `403` and rolled back;
  - the patient assistant explains the decision and refuses to overturn it.

All tests use real code paths. None of them mock the insurer, the database or the API.

## Notes and limitations

- **Roles:** the system has no separate insurance-coordinator role, so `ADMIN` performs coordinator duties and acts as the simulated insurer's manual reviewer. A dedicated role would be a small RBAC change if needed later.
- **Simulation only:** decisions come from synthetic rules. They are clearly labelled as simulated and are not a real insurer integration.
- **Synchronous processing:** the engine decides as soon as an application is submitted. "Processing status" is therefore the insurer state: not submitted, in manual review, information requested, or completed.
- **Visual check:** the UI was verified by type checks, the build and unit tests of its display logic, not by an interactive browser session.
