# Development Plan

Implementation will proceed in small, independently verifiable phases. A later phase must not be started automatically when an earlier phase is reported complete.

## Phase 0 — Documentation and project foundation

Current phase. Establish project documentation, development conventions, environment expectations, and acceptance criteria. No application features are implemented in this phase.

## Phase 1 — Repository and development environment

Set up the frontend and backend project foundations, pinned dependencies, environment templates, Docker Compose development services, logging conventions, and baseline checks. Do not add business workflows yet.

## Phase 2 — Database foundation

Define the initial SQLAlchemy models and Alembic migration structure for users, roles, departments, and audit infrastructure. Add database connectivity checks and migration tests using synthetic data.

## Phase 3 — Authentication and authorization

Implement secure login, password hashing, role-based access control, resource-level authorization, session/token handling, and authorization-focused tests.

## Phase 4 — Core hospital administration

Add staff-managed patient registration, doctor and department management, admissions, and the related status history and audit records.

## Phase 5 — Insurance domain

Add policy versioning, schemes, packages, applications, document requirements, eligibility, simulated approval workflows, human review tasks, and billing relationships. Keep eligibility and approval as separate concepts.

## Phase 6 — Secure document processing

Add validated uploads, secure file metadata and storage, document review history, Tesseract OCR integration, structured extraction boundaries, duplicate detection, and workflow error handling.

## Phase 7 — Doctor portal

Add assigned-patient views, medical records, clinical updates, treatment status, and discharge-readiness initiation with strict role and resource authorization.

## Phase 8 — Patient portal

Add patient-only views for records, insurance, documents, application status, treatment status, and notifications, plus permitted document uploads.

## Phase 9 — Patient assistance agent

Add the authenticated LangGraph patient assistance agent with Ollama, local embeddings, RAG, application-context retrieval, missing-document explanations, policy explanations, progress summaries, and next-step suggestions. Add tests proving that authorization remains in backend code.

## Phase 10 — Verification and operations

Add end-to-end tests, security checks, observability, backup and recovery documentation, deployment configuration, and operational runbooks.

## Phase completion criteria

Every implementation phase must document:

1. Features implemented.
2. Files created and modified.
3. Database changes.
4. APIs created.
5. Tests executed.
6. Test results and failures.
7. Manual verification instructions.
8. Known issues.
9. Git commit recommendation.

Before implementation begins for any phase, document the proposed approach, files expected to change, database impact, and security implications. Run relevant tests before reporting the phase complete.
