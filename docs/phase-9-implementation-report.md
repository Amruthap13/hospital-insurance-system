# Phase 9 implementation report: discharge management

## Summary

Phase 9 adds the complete discharge workflow on top of hospital management, insurance, document verification and the Phase 8 simulated insurer.

- **Doctors** record final clinical documentation and mark their patients clinically ready.
- **Administrators** review the ready-for-discharge queue, insurance and billing, record bills and payments, resolve administrative requirements, authorize documented exceptions and complete the final discharge.
- **Patients** see their treatment status, readiness, discharge summary, instructions, final bill and insurance decision.

Every discharge is validated against configurable, versioned business rules. Clinical, billing and discharge records are append-only. No AI agent can take part in any of these decisions.

Phase 1–8 functionality and data are preserved. The only behaviour changes to earlier endpoints are listed under [Changes to existing behaviour](#changes-to-existing-behaviour).

## Authority model

| Actor | May | May not |
|---|---|---|
| Assigned doctor | Write clinical records; upload a discharge summary; mark **their own** treatments ready; withdraw readiness | Touch unassigned patients; change another doctor's treatment; set `DISCHARGED`; record billing; complete a discharge |
| Administrator | Review the queue, clinical status, insurance and billing; record bills and payments; resolve administrative requirements; authorize exceptions; complete the discharge; configure the policy | Write clinical records; mark a patient clinically ready; waive a clinical requirement |
| Patient | Read their own discharge information and summary file | See other patients, internal checks, rules or staff notes; change anything |
| AI agents | Nothing in this workflow | Diagnose, change treatment status, mark readiness, record billing or finalize a discharge (enforced by the agent write guard) |

## Design

### Clinical discharge readiness

- **Clinical notes.** `clinical_notes` holds per-admission records: `FINAL_DIAGNOSIS`, `TREATMENT_SUMMARY`, `DISCHARGE_RECOMMENDATION`, `DISCHARGE_SUMMARY`, `DISCHARGE_INSTRUCTIONS` and `PROGRESS_NOTE`. A new note of the same type supersedes the previous one through `supersedes_id`; nothing is overwritten.
- **Treatment edits.** Editing a treatment (`PATCH /doctor/treatments/{id}`) first stores the replaced diagnosis and plan as a system `TREATMENT_REVISION` note.
- **Discharge summaries** can be written as a note or uploaded as a PDF, JPEG or PNG. Uploads are stored under `discharge-summaries/` and served only through an access-checked endpoint.
- **Marking ready.** `POST /discharge/doctor/admissions/{id}/ready` requires an active assignment, an active admission, started treatment and every clinical record the policy requires. Only the calling doctor's treatments move to `READY_FOR_DISCHARGE`, each with a status-history entry.
- **Clinical readiness.** An admission is clinically ready when every open treatment on it, from every treating doctor, is ready. The transition is recorded as a `CLINICALLY_READY` discharge event, and the patient, active administrators and other treating doctors are notified.
- **Withdrawing readiness.** A doctor can withdraw readiness with a reason. Their treatments return to `TREATMENT_ONGOING`, `READINESS_REVOKED` is recorded and everyone is notified.
- **Legacy status endpoint.** The existing treatment-status endpoint applies the same record check and records the same events, so it cannot bypass readiness validation.

### Administrative discharge

- **Queue.** `GET /discharge/admin/queue` lists admitted patients, clinically ready first, with outstanding requirements, insurance outcome and balance.
- **Review.** The admin review shows:
  - clinical status (read-only);
  - insurance review: outcome, decision and claim references, approved amount, reason and conditions;
  - billing review: versioned statements with line items, payments and the computed balance;
  - every validation check;
  - the discharge history.
- **Bills and payments.** Bills are versioned; a correction is a new version. Payments require a bill and may not exceed the outstanding balance.
- **Administrative requirements** come from the policy. Defaults: pharmacy clearance and belongings returned. Each is resolved once and recorded with the actor.
- **Final discharge.** `POST /discharge/admin/admissions/{id}/complete` locks the admission row (`SELECT … FOR UPDATE`) and re-evaluates every rule. Then it:
  1. writes the discharge record;
  2. sets the admission and its ready treatments to `DISCHARGED` (with history);
  3. records `DISCHARGE_COMPLETED`;
  4. notifies the patient and the treating doctors.

  A unique constraint on `discharges.admission_id` guarantees one discharge per admission, even under concurrent requests.

### Discharge validation (configurable)

The rules are stored in `discharge_policies`, validated by a strict Pydantic model (unknown keys are rejected) and versioned. Until saved, built-in defaults (version 0) apply. Every discharge record keeps the policy version, the full rules and every check result it was validated against.

| Check | Category | Rule key |
|---|---|---|
| Admission exists and is active | Clinical | — |
| Patient is clinically ready | Clinical | — |
| Required clinical records exist | Clinical | `required_clinical_notes` |
| Discharge summary exists | Clinical | `require_discharge_summary` |
| Billing statement recorded | Billing | `require_billing_statement` |
| Patient balance settled | Billing | `require_settled_balance` |
| Insurance information recorded and its effect permits discharge | Insurance | `insurance_outcomes` |
| Each administrative requirement resolved | Administrative | `administrative_requirements` |

### Insurance outcomes and exceptions

Insurance decides who pays, never whether the patient is clinically fit to leave. Doctors can mark patients ready whatever the insurance status. The applicable insurer outcome comes from the admission's applications: an approved application takes precedence; otherwise the latest one applies. Eligibility is never used as approval.

| Outcome | Default effect |
|---|---|
| `APPROVED` | `COVERED`: the approved amount (at most the bill) reduces the patient's share. |
| `REJECTED` | `SELF_PAY`: the patient owes the bill. Discharge is not blocked. |
| `NO_APPLICATION` | `SELF_PAY` |
| `MANUAL_REVIEW`, `ADDITIONAL_INFORMATION_REQUIRED`, `NOT_SUBMITTED` | `EXCEPTION_REQUIRED` |

Exceptions let a clinically necessary discharge proceed while the insurer has not yet decided, the balance is under a payment arrangement, or an administrative step is pending.

- An administrator records an exception against one failing check, with a reason of at least 10 characters. It is stored permanently as an `EXCEPTION_AUTHORIZED` event, audited, notified to other administrators, and copied into the discharge record's validation snapshot.
- Exceptions are allowed only for the categories in `exception_categories`. They are never allowed for clinical checks: only a doctor can make a patient clinically ready.
- Refused exception attempts are audited.

### Discharge record

The existing `discharges` table is extended rather than replaced. It persists:

- patient, admission and doctor (the doctor who completed clinical readiness);
- final diagnosis and treatment summary;
- discharge summary (text and optional document) and recommendations;
- billing details (a snapshot of the statement, payments, insurer-covered amount and balance);
- insurance application, decision and decision reference, plus an insurance snapshot;
- discharge timestamp and discharging administrator;
- discharge instructions and administrative notes;
- a unique reference (`DSC-YYYYMMDD-XXXXXXXX`) and the validation snapshot.

### Status history

- **Treatment status history** (`treatment_status_history`) records every transition, including `READY_FOR_DISCHARGE → TREATMENT_ONGOING` and the administrator's final `DISCHARGED`.
- **Discharge history** (`discharge_events`) records every state change: `IN_TREATMENT → CLINICALLY_READY → DISCHARGED`, plus readiness withdrawal. It also records every billing, payment, resolution and exception entry, each with its actor.

The following are append-only:

- `clinical_notes`
- `billing_statements`
- `patient_payments`
- `discharge_events`
- `discharges`
- `treatment_status_history` (existing table, now protected)

They are protected by SQLAlchemy listeners (`ImmutableRecordError`) and, on PostgreSQL, by triggers that reject `UPDATE`, `DELETE` and `TRUNCATE` from any client.

### Notifications

`DISCHARGE` notifications are sent as follows:

| Event | Recipients |
|---|---|
| Clinical readiness | Patient, active administrators, other treating doctors |
| Readiness withdrawn | Patient, active administrators, other treating doctors |
| Bill recorded | Patient |
| Payment recorded | Patient |
| Exception authorized | Other administrators |
| Final discharge | Patient, treating doctors |

Staff read theirs at `GET /discharge/notifications`. Patients use their existing notifications page.

### Security

- **Doctor assignment:** every clinical endpoint requires an active assignment; denials are audited (`discharge_access_denied`).
- **Admin authorization:** every administrative endpoint and the policy are `ADMIN`-only.
- **Patient isolation:** `GET /discharge/patient/me` returns only the caller's admissions and excludes internal checks, rules, staff notes and identifiers. Summary downloads require ownership, assignment or the admin role.
- **Audit logging:** every write and every refusal is audited (event list in the [API documentation](hospital-management-api.md#phase-9-discharge-management)).
- **AI agents:** the new tables, treatments and admissions are outside every agent write allow-list. A test runs each forbidden write inside the workflow agent's guard: diagnose, change treatment status, mark readiness, record a bill, create a discharge and discharge the admission. The patient assistant refuses discharge and readiness requests.

## Frontend

- **Doctor, "Discharge readiness"** (`/doctor/discharge`; replaces the "Discharge initiation" placeholder):
  - assigned patients, then per admission: clinical checks and treatments with history, add treatment to the admission, start treatment;
  - clinical record form (all note types) and summary upload;
  - current records and their superseded history;
  - mark ready, withdraw readiness with a reason, and the readiness history.

  The treatment page no longer offers advancing a ready treatment to discharged.
- **Admin, "Discharge management"** (`/admin/discharges`; replaces the placeholder):
  - ready-for-discharge queue;
  - review panel: clinical status, insurance review, billing review with bill and payment forms, administrative validation with requirement resolution and an exception form offering only waivable checks, final discharge with notes;
  - the discharge record with requirements as they stood at discharge, and the discharge history;
  - discharge notifications, completed discharges and the policy editor.
- **Patient, "Discharge"** (`/patient/discharge`, new navigation item): treatment status, readiness and outstanding items, clinical summary and instructions, summary download, billing, insurance decision and, after discharge, the final record.
- **Presentation helpers** are in `frontend/src/dischargeFormat.ts` and tested in `frontend/tests/discharge.test.mjs`.

## Database migration

`20261205_0015_phase9_discharge_management.py` is additive. It adds:

- five tables;
- new nullable columns, foreign keys and unique constraints on `discharges`;
- foreign-key indexes;
- the `prevent_append_only_change()` triggers.

The frozen 0001 baseline registers the new tables and columns. Verification:

- On a fresh disposable database: upgrade, downgrade and upgrade round-trip with zero drift and 16 append-only triggers in total.
- The live migration test (upgrade → downgrade to base → upgrade) passes.
- The application database was backed up first, then upgraded 0014 → 0015. It now has zero drift and its 8 append-only row triggers.

## Changes to existing behaviour

- `PATCH /doctor/treatments/{id}/status`:
  - `DISCHARGED` is refused (`400`); final discharge is the administrator's action.
  - `READY_FOR_DISCHARGE → TREATMENT_ONGOING` is now allowed (withdrawing readiness).
  - For admission-linked treatments, `READY_FOR_DISCHARGE` requires the policy's clinical records.
  - Changes on a discharged admission are refused.

  The existing Phase 3 test already expected `DISCHARGED` to be refused from `TREATMENT_ONGOING`.
- `PATCH /doctor/treatments/{id}` keeps the replaced values as a `TREATMENT_REVISION` note and refuses edits to discharged treatments.
- `POST /doctor/patients/{id}/treatments` refuses linking a treatment to an inactive admission.
- `treatment_status_history` is now append-only (no code updated or deleted it).
- `tests/test_migrations.py` truncates `insurer_decisions` with `CASCADE`, because `discharges` now references it. The append-only triggers still refuse it.

## Test results

| Suite | Kind | Result |
|---|---|---|
| Backend default (`pytest`) | Real, in-process SQLite; includes 20 new Phase 9 tests | 174 passed, 14 skipped (live tests) |
| Backend mocked (`-m mocked`) | Phase 7 Ollama/pgvector doubles; no Phase 9 test is mocked | 4 passed |
| Backend live integration (`-m integration`) | Real PostgreSQL 16 + pgvector and Ollama; 2 new discharge tests (full flow with insurer manual review, exception and raw-SQL trigger checks; concurrent final discharge creating exactly one record) and the migration round-trip | 14 passed |
| Frontend (`npm test`) | Unit tests of the presentation helpers; 5 new | 18 passed |
| TypeScript (`tsc -b`), production build | | Clean, built |
| Browser walkthrough | Headless Edge against uvicorn, Vite and a disposable PostgreSQL database | 7 of 7 passed |

The Phase 9 backend tests (`backend/tests/test_discharge.py`) cover:

- **End-to-end:** self-pay discharge, full record, treatment and discharge history, notifications, patient view.
- **Clinical readiness:** assignment, unstarted treatment, missing records through both endpoints, `DISCHARGED` refused.
- **Multiple doctors:** all must be ready; a doctor cannot change another doctor's treatment.
- **Revocation:** readiness withdrawn, history kept, discharge refused until ready again.
- **Records:** notes superseded, treatment revisions kept, system-only note type refused.
- **Summary upload and download isolation:** owner, assigned doctor and admin only.
- **Billing:** versions, payment before bill, overpayment, balance.
- **Insurance outcomes:** approved coverage and reference; rejected self-pay; manual review, information request and not-submitted each requiring an exception while clinical readiness is unaffected.
- **Exceptions:** never clinical; policy-restricted; duplicates and unnecessary exceptions refused.
- **Policy:** validation, versioning and snapshot.
- **Authorization:** the role matrix for every endpoint.
- **Patient isolation and redaction.**
- **Duplicates and post-discharge changes:** second completion and every later write refused.
- **Queue:** order and blockers; staff notifications.
- **Append-only history:** ORM updates, deletes and bulk updates refused.
- **AI boundary:** every forbidden write refused under the agent guard; the assistant refuses.

The browser walkthrough covers:

- **Doctor:** missing records refused in the UI, notes superseded, PDF summary uploaded, readiness marked, no "advance to discharged".
- **Admin, self-pay:** invalid bill line rejected, overpayment rejected, payment, requirements, completion, record, history and notifications.
- **Patient:** final record, instructions, billing, self-pay insurance, summary download, no staff detail.
- **Insurer manual review:** discharge blocked; the exception form offers only the insurance check; exception recorded; completion; the patient sees the pending insurer decision.
- **Policy editor:** invalid rule rejected by the server; version 1 saved.

Two UI issues found in the walkthrough were fixed:

- After discharge, the admin review still showed the live checks, which then read "admission active: outstanding". It now shows the requirements as they stood at discharge.
- The patient page repeated the summary, billing and insurance beside the discharge record.

## Notes and limitations

- Amounts are whole numbers in the system's single currency, consistent with Phase 4–8 coverage amounts.
- If the insurer decides after a discharge completed under an insurance exception, the discharge record keeps its snapshot. Post-discharge billing reconciliation is out of scope.
- Readiness and discharge consider treatments linked to the admission. Older treatments without an admission are unaffected.
- The legacy `DischargeStatus` values `REQUESTED`/`APPROVED` remain in the enum but are unused. Records are created only at completion (`COMPLETED`), with `approved_by_user_id` set to the discharging administrator for consistency.
- Notifications have no read/unread action (unchanged from earlier phases).
- The browser's `favicon.ico` 404 pre-dates Phase 9.
