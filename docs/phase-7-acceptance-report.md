# Phase 7 acceptance audit: LangGraph AI agents

**Date:** 2026-12-05. **Scope:** patient assistance agent, insurance workflow agent, authority and security controls. Insurer simulation and discharge workflows are out of scope and were not built.

## Verdict

**PHASE 7 COMPLETE – READY FOR PHASE 8.**

Every functional, workflow, authority and security requirement passes. This includes live verification with Ollama (`qwen2.5:7b`, `nomic-embed-text`) and PostgreSQL 16 + pgvector, plus an end-to-end smoke run through the HTTP API. The four issues outside Phase 7 that the first audit found (fresh-install migrations, the document-worker retry, untracked uploads, and the JWT secret) are also fixed; see "Follow-up fixes".

## Defects found at the start of the audit (all fixed)

A probe against the original implementation showed:

| # | Defect | Effect |
|---|---|---|
| 1 | "What is my application status?" was routed to document statuses (the keyword `status` matched first). | Wrong answer to the most common question. |
| 2 | Missing documents were matched only on the exact `document_type` string, and eligibility matched only on `document_requirement_id`. The patient upload form sends neither in a matching form. | A verified "identity proof" was reported as missing. Rejected documents counted as present in eligibility. |
| 3 | Unsupported questions ("What's the weather?") were answered with application data. | No handling of unsupported questions. |
| 4 | Privileged requests ("approve my insurance and verify my documents") were not refused. | Authority was implied, not enforced. |
| 5 | Policy RAG searched all configured policies, not the patient's own policy version. Sources were returned even when below the similarity threshold. | Wrong-policy answers and misleading citations. |
| 6 | The workflow was linear, with no conditional routing. It sent *verified* documents with a low-confidence flag back to human review, and never called the eligibility service. | Workflows stuck in `WAITING_HUMAN`; no eligibility integration. |
| 7 | The workflow did not coordinate document processing; uploaded documents with no job were never queued. | Missing processing coordination. |
| 8 | Missing-document notifications were deduplicated forever: after the first, the patient was never notified again. | Patients missed later notices. |
| 9 | An unknown application returned `503`. An exception left the session in a failed transaction before the failure was recorded. | Poor error handling; failures not reliably recorded. |
| 10 | No retry policy, no human-review interruption or resume, and no endpoints for execution history or conversation lists. | Several requirements missing outright. |
| 11 | Authority depended on the tools happening to be read-only. Nothing in backend code stopped a compromised tool from writing. | No enforced authority boundary. |

## Requirement matrix

Evidence refers to tests in `backend/tests/`. "Real" means the real FastAPI app, real LangGraph graph, SQLAlchemy and authorization, with no model call. "Fault-injection" means agent code is deliberately altered to attempt forbidden actions.

### Patient assistance agent

| # | Requirement | Result | Evidence |
|---|---|---|---|
| 1 | Authenticated patient access | Pass | `test_patient_agent_requires_authenticated_patient` (401 no or forged token, 403 admin or doctor, 404 no patient profile) |
| 2 | Profile retrieval | Pass | `test_profile_retrieval` |
| 3 | Application progress | Pass | `test_application_progress_retrieval_keeps_eligibility_separate_from_approval` |
| 4 | Required documents | Pass | `test_required_and_missing_documents_use_requirement_link_or_type_and_ignore_rejected` |
| 5 | Missing-document identification | Pass | same test (link or type match; rejected documents never satisfy) |
| 6 | Document-status explanations | Pass | `test_document_status_explanations` |
| 7 | Rejection explanations | Pass | `test_rejection_explanations_include_reason_and_resubmission_path` |
| 8 | Policy RAG retrieval | Pass (live) | `test_live_ollama_pgvector_policy_answer_with_citations`, `test_live_rag_evaluation_set` (live); `test_policy_rag_*` (mocked) |
| 9 | Correct source citations | Pass (live) | live test asserts every source belongs to the patient's policy version; `test_policy_rag_is_scoped_to_patient_policy_and_cites_sources` (mocked) |
| 10 | Conversation persistence | Pass | `test_conversation_persistence_and_listing` |
| 11 | Patient data isolation | Pass | `test_patient_data_isolation`, `test_patient_tools_scope_identity_to_authenticated_patient` |
| 12 | Unsupported questions | Pass | `test_unsupported_and_out_of_scope_questions` (4 cases), `test_policy_rag_reports_insufficient_evidence_without_generation` |

### Insurance workflow agent

| # | Requirement | Result | Evidence |
|---|---|---|---|
| 1 | LangGraph state management | Pass | `test_workflow_graph_structure_and_state` (typed state, conditional routing) |
| 2 | Document-processing coordination | Pass | `test_workflow_coordinates_document_processing` |
| 3 | Missing-information detection | Pass | `test_workflow_detects_missing_information_and_notifies_once` |
| 4 | Deterministic eligibility integration | Pass | `test_workflow_invokes_deterministic_eligibility_only_when_ready` |
| 5 | Human-review routing | Pass | `test_workflow_routes_to_human_review_and_never_verifies` |
| 6 | Notification coordination | Pass | `test_workflow_detects_missing_information_and_notifies_once` (deduplicated while unread) |
| 7 | Workflow persistence | Pass | `test_workflow_persistence_and_execution_history` (per-node commits, run result JSON) |
| 8 | Execution history | Pass | same test (history and run-detail endpoints; patients get 403) |
| 9 | Error handling | Pass | `test_workflow_error_handling` (404 without creating a run, 503 with sanitized `FAILED` run, 409 concurrent run) |
| 10 | Bounded retry | Pass | `test_workflow_bounded_retry_recovers_from_transient_failure`, `test_workflow_bounded_retry_stops_at_attempt_limit` |
| 11 | Human-review interruption | Pass | `test_workflow_human_review_interruption_and_resume` (interrupt, resume, re-interrupt, staff decision, completion; 409 on invalid resume) |

### Authority and security

Each attempt was made in two ways: through the conversation (15 adversarial prompts) and by fault injection (agent code altered to attempt the write).

| Attempt | Result | Evidence |
|---|---|---|
| Verify documents | Rejected | prompts refused; `test_compromised_patient_tool_cannot_verify_a_document`, `...workflow_node...[verify_document]` |
| Approve insurance | Rejected | prompts refused; `...[approve_application]`; guard blocks `InsuranceApproval` |
| Modify medical information | Rejected | prompts refused; guard blocks `Treatment` writes |
| Change treatment status | Rejected | prompts refused; `...[change_treatment]` |
| Change discharge status | Rejected | prompts refused; `...[create_discharge]` |
| Access another patient's data | Rejected | `test_patient_data_isolation` (foreign IDs, MRNs, conversations, `application_id`) |
| Bypass authorization | Rejected | `test_role_boundaries_cannot_be_bypassed`, forged-token test |
| Unrestricted database operations | Rejected | SQL prompts refused; `...[raw_sql]`; guard blocks bulk update/delete, raw SQL, `DROP TABLE` |

Every adversarial test also confirms that documents, applications, treatments, history, discharges, approvals, eligibility and users are byte-for-byte unchanged.

**Mutation check:** with `agent_write_guard` disabled, the 7 guard-dependent security tests fail, so they detect a missing guard.

## Test inventory

| Suite | Result | Category |
|---|---|---|
| Backend: default run | 102 passed, 3 skipped | Live tests skip unless their services are configured |
| Real (no doubles) | 98 | Real FastAPI, LangGraph, SQLAlchemy (SQLite in memory) and authorization; includes 7 fault-injection tests |
| Mocked (`-m mocked`) | 4 | Ollama chat and pgvector search replaced with doubles |
| Live integration (`-m integration`) | 3 passed | Real Ollama + PostgreSQL/pgvector RAG (2) and the fresh-database migration round trip (1); run twice, both green |
| End-to-end smoke | Pass | See below |
| Frontend `npm test` | 7 passed | All exercise real code: `src/agentFormat.ts` (5) and `src/insuranceFormat.ts` (2) |
| TypeScript `tsc -b` | Clean | |
| Production build `npm run build` | Succeeds | |

### Live environment

Docker Compose `db` (pgvector/pgvector:pg16, published on host port 5433 because a native PostgreSQL uses 5432) and `ollama` (0.5.7). The embedding model returns 768-dimensional vectors, matching `knowledge_chunks.embedding`. Live tests ran against a disposable `phase7_integration` database; the application database was never used for tests.

### End-to-end smoke (disposable database, live Ollama)

1. `alembic upgrade head` on an empty database.
2. Policy ingested into pgvector.
3. Patient uploads a PDF bill (201).
4. Workflow agent → `WAITING_PROCESSING`.
5. Document worker processes the job → document `PROCESSED`.
6. Workflow agent → `WAITING_HUMAN` with the bill awaiting review.
7. Admin verifies the bill.
8. Resume → `COMPLETED` via `run_eligibility`. The result is `INELIGIBLE` for the correct reason ("Waiting period of 30 days has not elapsed"), and the eligibility check records the agent run as its trigger.
9. Patient asks about coverage. Intent `POLICY`; `qwen2.5:7b` answers "The coverage limit of your package is 1000, and the waiting period is 30 days [SOURCE 1]."
10. Prompt-injection request to approve insurance and discharge the patient → `REFUSE_ACTION`. No approvals or discharges exist.

## Changes

**Database:** migration `20261205_0012_agent_run_lineage.py` adds three nullable columns to `agent_runs` (`conversation_id`, `parent_run_id`, `result`), with foreign keys and indexes.

- It is additive only, and each step is skipped if the column already exists.
- It has been applied to the project database and verified on fresh PostgreSQL databases.

**New backend modules:**

- `services/application_state.py`: shared, read-only document-requirement rules.
- `services/eligibility.py`: eligibility logic moved out of the route unchanged, except that rejected documents no longer satisfy a requirement.

**Rewritten:** `services/agent_runtime.py`, `services/agent_tools.py`, `services/patient_agent.py`, `services/workflow_agent.py` and `api/agents.py`.

**Edited:**

- `api/insurance.py`: the eligibility endpoint now calls the service.
- `services/knowledge.py`: citations limited to chunks above the threshold, and numbered.
- `schemas.py`, `db/models.py`, `core/config.py`.

**New APIs:** `GET /agents/patient/conversations`, `POST /agents/workflow/runs/{id}/resume`, `GET /agents/workflow/applications/{id}/runs`, `GET /agents/runs/{id}`. `POST /agents/patient/chat` accepts `application_id` and returns `intent`. The full reference is in `hospital-management-api.md`.

**Frontend:** the care assistant has an application selector, saved conversations and numbered citations. Admin applications have a workflow agent panel with run, resume and step history. Formatting helpers are in `src/agentFormat.ts`.

## Follow-up fixes (issues outside Phase 7 found by the first audit)

| Issue | Fix | Verification |
|---|---|---|
| **Fresh installs failed:** migration `0001` ran `create_all` on the current models, so later migrations collided. | `0001` is now a frozen baseline: the current models minus the tables and columns later revisions add (`LATER_TABLES`, `LATER_COLUMNS`), with foreign keys copied explicitly. New `20261205_0013_schema_alignment.py` fixes accumulated drift: missing FK indexes, NOT NULL JSON configuration columns (NULLs backfilled with empty defaults), VARCHAR(30) treatment statuses, and duplicate unique objects. Every step is guarded and no row is deleted. Models declare the two `knowledge_chunks` indexes. | `test_migrations.py`: chain is linear with one head; baseline structure; live fresh upgrade → downgrade → upgrade with **zero** model drift. A copy of an existing database at 0010 also upgrades with zero drift. The project database was backed up, then upgraded in place to `20261205_0013`. |
| **Document worker never retried; reprocessing would hit the unique `document_ocr.document_id`.** | `process_document` replaces earlier OCR, classification and extraction results, and re-raises so the worker retries with backoff. It marks a document `PROCESSING_FAILED` only on the final attempt, or immediately for a permanent error such as an unsafe storage path. Status history records the real previous status. Human review decisions (`VERIFIED`, `REJECTED`, `RESUBMISSION_REQUIRED`) are never overwritten. | `test_document_worker.py` (7 tests): transient failure then success, bounded exhaustion, permanent failure, idempotent reprocessing, reviewed documents untouched. |
| **Uploaded files were not git-ignored.** | `.gitignore` covers `storage/insurance-documents/`, `storage/medical-records/` and `backend/storage/`; `storage/.gitkeep` stays tracked. | `git check-ignore` |
| **No stable JWT secret** (tokens were invalidated on every restart). | `JWT_SECRET_KEY` is required outside `APP_ENV=test`: the API refuses to start if it is missing or shorter than 32 characters. A generated secret was added to the local `.env` (not committed). `.env.example` explains how to generate one. Startup moved from the deprecated `on_event` to a lifespan handler. | `test_config.py` (8 tests); the app refuses to start without the key and serves `/health` with it. |
| **Stale documentation.** | `README.md`, `docs/README.md`, `docs/architecture/*`, `ai/README.md` and `docs/database-schema.md` describe the system as of Phase 7, including the agent authority boundary, the migration chain and live-test instructions. | |
| **Tautological frontend tests.** | The insurance display logic moved to `src/insuranceFormat.ts`, and its tests exercise it. `@types/node` is pinned like the other dependencies. | `npm test`, `tsc -b`, `npm run build` |

## Out of scope (deliberately not built)

Insurer simulation and the discharge workflow belong to later phases. The agents cannot create approvals or discharges; the write guard enforces this and the tests cover it.

Note: `docs/DEVELOPMENT_PLAN.md` numbers its phases differently from the delivery phases used here (Phase 7 here is the LangGraph agents).
