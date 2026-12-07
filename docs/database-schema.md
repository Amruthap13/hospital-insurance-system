# Database schema

The backend uses PostgreSQL, SQLAlchemy 2.x, and Alembic. All entity identifiers are UUIDs. Timestamps are timezone-aware UTC values, and uploaded files are represented by secure storage keys rather than file contents in PostgreSQL.

## Tables

| Table | Purpose and key relationships |
| --- | --- |
| `users` | Login identity, role (`ADMIN`, `DOCTOR`, `PATIENT`), active state, and one-time activation fields. One user may have one patient or doctor profile. |
| `auth_sessions` | Stores JWT IDs, expiry, and revocation timestamps so logout invalidates a bearer token server-side. |
| `patients` | Patient profile linked one-to-one to `users`; owns clinical, insurance, document, and notification records. |
| `doctors` | Doctor profile linked one-to-one to `users`, optionally belonging to a department. |
| `departments` | Hospital departments with a one-to-many doctor relationship. |
| `doctor_patient_assignments` | Active and historical doctor-to-patient assignments, including the staff user who assigned them. |
| `admissions` | Patient admissions and optional admitting doctor, with admission status and timestamps. |
| `treatments` | Doctor-managed patient treatment records, optionally linked to an admission. Treatment status is `ADMITTED`, `TREATMENT_ONGOING`, `READY_FOR_DISCHARGE`, or `DISCHARGED`. |
| `treatment_status_history` | Append-only treatment status changes with previous status, new status, reason/notes, timestamp, and the user who made each change. Since Phase 9, ORM listeners and PostgreSQL triggers reject any update or delete. |
| `insurance_providers` | Insurance companies, unique provider codes, contact details, and active state. |
| `insurance_schemes` | Active/inactive schemes owned by providers, including eligibility conditions and applicable policy notes. |
| `insurance_packages` | Active/inactive packages within schemes, including coverage limits, waiting periods, benefits, exclusions, applicable conditions, and an explicit simulated-development marker. |
| `policy_versions` | Immutable, effective-dated versions of packages with policy details, deterministic rules, and document requirements. |
| `policy_rules` | Structured eligibility or policy rules for a policy version. |
| `document_requirements` | Required document types for a policy version. |
| `insurance_applications` | Patient applications tied to an admitted patient, exact admission, package, policy version, and requested coverage amount. The policy-version foreign key preserves historical applicability. |
| `insurance_application_history` | Append-only application status history with previous/new status, actor, notes, and timestamp. |
| `documents` | Patient/application document metadata, hashes, status, and storage keys. File bytes remain outside the database; corrected submissions reference the prior document through `resubmission_of_id`. |
| `document_reviews` | Review history and reviewer decisions for documents. |
| `document_status_history` | Append-only upload, processing, failure, rejection, resubmission, and verification transitions. |
| `document_ocr` | OCR output or processing error, separate from the original file. |
| `document_classifications` | Classification, confidence, method, and human-review flag. |
| `document_extractions` | Unverified structured fields, missing fields, uncertainty, method, and timestamp. |
| `document_processing_jobs` | Durable PostgreSQL queue state, retry count, availability, and processing errors for document OCR/classification/extraction. |
| `knowledge_chunks` | Cleaned verified policy/document chunks, pgvector embeddings, model/dimension metadata, source references, policy-version metadata, and source status. |
| `eligibility_checks` | Eligibility results kept separate from approval decisions. |
| `insurance_approvals` | Reserved, unused placeholder from the initial schema. Insurer decisions are stored in `insurer_decisions`. |
| `discharges` | Phase 9, append-only: the final discharge record, one per admission (`uq_discharge_admission`). It holds the patient, admission, doctor (`initiated_by_doctor_id`), the discharging administrator (`discharged_by_user_id`), the unique `reference_number`, the final diagnosis, treatment summary, recommendations, discharge summary text and optional document, discharge instructions, insurance application, decision and decision reference, snapshots of billing, insurance and the validation (policy version, rules and every check, including authorized exceptions), administrative notes, and the discharge timestamp. |
| `notifications` | User notifications, optionally associated with a patient. |
| `audit_logs` | Actor, action, entity, structured details, IP address, and timestamp for security/audit trails. Security and administrative routes write non-sensitive events here. |
| `agent_conversations` | Patient-assistant conversations owned by one user (`agent_type = PATIENT_ASSISTANCE`). |
| `agent_conversation_messages` | Ordered user/assistant messages with the policy citations returned for each answer. |
| `agent_runs` | One row per agent execution: agent type, actor, patient/application/conversation scope, status (`RUNNING`, `COMPLETED`, `FAILED`, `WAITING_HUMAN`, `WAITING_PROCESSING`, `WAITING_PATIENT`, `RESUMED`), sanitized error, JSON result, and `parent_run_id` linking a resumed workflow run to the run it continues. |
| `simulated_insurers` | Phase 8: one configurable simulated insurer per insurance provider, holding validated deterministic decision rules (JSON) and a `rules_version` incremented on every change. |
| `insurer_submissions` | Phase 8, append-only: each submission of an application to the simulated insurer, with submission number (unique per application), link to the previous submission, claim reference, submitter, policy version, the eligibility check performed at submission, and snapshots of the decision inputs and rules. |
| `insurer_decisions` | Phase 8, append-only: insurer decisions (`APPROVED`, `REJECTED`, `ADDITIONAL_INFORMATION_REQUIRED`, `MANUAL_REVIEW`) with reason, approved amount, conditions, requested information, per-rule explanations, unique reference number, source (`DECISION_ENGINE` or `MANUAL_REVIEWER`), engine version and response time. |
| `clinical_notes` | Phase 9, append-only: clinical records written by assigned doctors per admission (`FINAL_DIAGNOSIS`, `TREATMENT_SUMMARY`, `DISCHARGE_RECOMMENDATION`, `DISCHARGE_SUMMARY`, `DISCHARGE_INSTRUCTIONS`, `PROGRESS_NOTE`). A new note of a type links to the one it supersedes (`supersedes_id`) and never overwrites it. A discharge summary may reference an uploaded document. `TREATMENT_REVISION` notes are written by the system and keep the values a treatment edit replaced. |
| `discharge_policies` | Phase 9: the configurable discharge rules (JSON, validated) and a `rules_version` incremented on every change. Until saved, built-in defaults (version 0) apply. |
| `billing_statements` | Phase 9, append-only: hospital bills per admission, with a version number (unique per admission), line items, total, notes and recorder. A correction is a new version. |
| `patient_payments` | Phase 9, append-only: patient payments per admission, with amount, method, reference, notes and recorder. |
| `discharge_events` | Phase 9, append-only discharge history per admission: `CLINICALLY_READY`, `READINESS_REVOKED`, `BILLING_RECORDED`, `PAYMENT_RECORDED`, `REQUIREMENT_RESOLVED`, `EXCEPTION_AUTHORIZED` and `DISCHARGE_COMPLETED`, each with the previous and new discharge state (`IN_TREATMENT`, `CLINICALLY_READY`, `DISCHARGED`), code, notes, details and actor. |
| `agent_actions` | Append-only per-node execution history: node, tool, status (including `RETRYING`, `REFUSED`, `FAILED`), non-sensitive input/output metadata, and error. |

The Phase 5 resubmission link is added by `20261204_0008_document_resubmission_link.py`; previous migrations are preserved. Phase 6 adds `knowledge_chunks` (`20261204_0010_knowledge_chunks.py`). Phase 7 adds the agent tables (`20261205_0011_agent_execution.py`) and, additively, `agent_runs.conversation_id`, `agent_runs.parent_run_id`, and `agent_runs.result` (`20261205_0012_agent_run_lineage.py`, guarded so it never fails on columns that already exist).

Foreign-key columns used for relationships and filtering are indexed, and active doctor-patient assignments use a partial unique index so historical inactive assignments can coexist with one active assignment.

The schema is created by [20261203_0001_initial_schema.py](../backend/alembic/versions/20261203_0001_initial_schema.py), hardened by [20261203_0002_security_indexes.py](../backend/alembic/versions/20261203_0002_security_indexes.py), extended for treatment history by [20261204_0004_treatment_status_history.py](../backend/alembic/versions/20261204_0004_treatment_status_history.py), extended for Phase 4 by [20261204_0005_phase4_insurance_configuration.py](../backend/alembic/versions/20261204_0005_phase4_insurance_configuration.py) and [20261204_0006_insurance_eligibility_history.py](../backend/alembic/versions/20261204_0006_insurance_eligibility_history.py), and extended for Phase 5 by [20261204_0007_phase5_document_processing.py](../backend/alembic/versions/20261204_0007_phase5_document_processing.py). Phase 7 adds [20261205_0011_agent_execution.py](../backend/alembic/versions/20261205_0011_agent_execution.py) and [20261205_0012_agent_run_lineage.py](../backend/alembic/versions/20261205_0012_agent_run_lineage.py), and [20261205_0013_schema_alignment.py](../backend/alembic/versions/20261205_0013_schema_alignment.py) aligns older databases exactly with the models (missing foreign-key indexes, NOT NULL JSON configuration columns after backfilling empty defaults, VARCHAR(30) treatment statuses, and removal of duplicate unique indexes/constraints). Every step in 0013 is guarded, and no row is deleted. Migrations do not touch existing application data unless explicitly run against that database.

Phase 8 adds [20261205_0014_phase8_simulated_insurer.py](../backend/alembic/versions/20261205_0014_phase8_simulated_insurer.py): the three insurer tables, their foreign-key indexes, and PostgreSQL triggers (`prevent_insurer_history_change()`) that reject `UPDATE`, `DELETE` and `TRUNCATE` on `insurer_submissions` and `insurer_decisions`. It is additive. Application status gains the value `INFORMATION_REQUIRED`, which fits the existing `VARCHAR(20)` column.

Phase 9 adds [20261205_0015_phase9_discharge_management.py](../backend/alembic/versions/20261205_0015_phase9_discharge_management.py):

- the tables `clinical_notes`, `discharge_policies`, `billing_statements`, `patient_payments` and `discharge_events`;
- new nullable columns, foreign keys and the unique constraints `uq_discharge_admission` and `discharges_reference_number_key` on the existing `discharges` table;
- foreign-key indexes;
- PostgreSQL triggers (`prevent_append_only_change()`) that reject `UPDATE`, `DELETE` and `TRUNCATE` on the five append-only tables listed above, on `discharges` and on the existing `treatment_status_history`.

It is additive. Downgrading drops the new tables and columns (and their data) and removes the triggers from the existing tables. Because `discharges` references `insurer_decisions`, truncating `insurer_decisions` now needs `CASCADE`, which the append-only triggers still refuse.

Phase 10 adds [20261205_0016_phase10_login_throttling_indexes.py](../backend/alembic/versions/20261205_0016_phase10_login_throttling_indexes.py): two indexes on `audit_logs`, `(action, entity_id, created_at)` and `(action, ip_address, created_at)`, used by sign-in throttling. It only creates indexes (`IF NOT EXISTS`) and changes no data.

### Migration chain integrity

The chain is linear with one head. Revision 0001 is a frozen baseline: it builds the schema as it was at that revision (current models minus the tables and columns listed in its `LATER_TABLES` and `LATER_COLUMNS`), so `alembic upgrade head` works on an empty database and every later revision applies exactly once. When a future migration adds a table or column, register it there. `backend/tests/test_migrations.py` checks the chain structure on every run and, when `AGENT_INTEGRATION_DATABASE_URL` is set, runs upgrade → downgrade → upgrade on a disposable PostgreSQL database and asserts zero drift from the models.

On a host that already runs its own PostgreSQL on port 5432, set `POSTGRES_HOST_PORT` (for example `5433`) so the Docker database is published on a free port.
