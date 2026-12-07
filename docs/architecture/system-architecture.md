# System Architecture

## Scope

All ten phases are implemented: authentication, hospital management, insurance configuration and applications, secure document processing, policy knowledge retrieval (RAG), two LangGraph agents, a simulated insurer approval system, discharge management, and (Phase 10) integration, security hardening and a production deployment.

## Runtime components

| Component | Responsibility |
| --- | --- |
| React + Vite frontend (`frontend/`) | Role-specific portals for admins, doctors and patients, including the patient assistant chat and the admin workflow-agent panel. |
| FastAPI backend (`backend/app/`) | HTTP API under `/api/v1`, authentication, role checks, auditing, and all business rules. |
| PostgreSQL 16 + pgvector | System of record, durable document-processing queue, and vector index for policy knowledge. |
| Document worker (`app.services.document_worker`) | Claims queued jobs with `SELECT … FOR UPDATE SKIP LOCKED` and runs OCR, classification and extraction. Transient failures are retried up to `DOCUMENT_PROCESSING_MAX_ATTEMPTS` times with backoff; reprocessing replaces earlier results; human review decisions are never overwritten. |
| Simulated insurer (`app.services.simulated_insurer`) | Development stand-in for an insurer. Staff submit applications that pass every precondition. A deterministic, configurable rules engine decides, and its decision is stored with per-rule explanations in append-only tables protected by ORM listeners and PostgreSQL triggers. It is the only authority for the simulated decision. |
| Discharge management (`app.services.discharge`) | Separates authority. Assigned doctors write append-only clinical records and mark their treatments ready. Administrators record versioned bills and payments, resolve administrative requirements, authorize documented exceptions (never clinical ones) and complete the discharge. Completion locks the admission, re-validates configurable, versioned rules and writes one immutable discharge record with snapshots of billing, insurance and validation. Insurer outcomes affect who pays, never clinical readiness. |
| Ollama | Local embeddings (`nomic-embed-text`, 768 dimensions) and chat (`qwen2.5:7b`). No patient data leaves the host. |

## Request flow

1. The browser calls `/api/v1/...` on its own origin: through the Vite proxy in development, or through the nginx frontend container in production (optionally behind Caddy for HTTPS).
2. A middleware assigns a request ID and adds security headers. FastAPI authenticates the bearer token against a server-side session and checks the role.
3. Routers call SQLAlchemy and the services in `app/services/`; security-relevant actions write `audit_logs`.
4. Uploaded documents are stored under `storage/insurance-documents/` by content-addressed key; only metadata is stored in PostgreSQL.

## AI agents and their authority boundary

- **Patient assistance agent** (`patient_agent.py`): a LangGraph graph (authorize → classify intent → refuse / collect facts → respond / unsupported). Facts come from deterministic, ownership-scoped tools (`agent_tools.py`); the model only phrases answers grounded in the patient's own policy version, with numbered source citations. Conversations, runs and per-node actions are persisted.
- **Insurance workflow agent** (`workflow_agent.py`): loads an application, queues processing for unprocessed documents, detects missing information, notifies the patient, and routes to waiting for processing, human review (an interrupt), waiting for the patient, or the deterministic eligibility service. Resuming creates a linked child run that re-reads state from the database.
- **Backend enforcement** (`agent_runtime.py`): every agent run executes inside `agent_write_guard`, which rejects any write to an entity type outside the agent's allow-list, any delete, and any non-SELECT statement. A violation rolls the run back, records it as failed and returns 403. Agents therefore cannot verify documents, submit to or decide for the simulated insurer (its tables are outside every allow-list), approve insurance, or change clinical data, treatment status or discharge (clinical notes, bills, payments, discharge events and records are outside every allow-list), whatever the model outputs. Transient node failures are retried a bounded number of times (`AGENT_MAX_NODE_ATTEMPTS`).

## Configuration and security

Configuration comes from environment variables with `.env` support; `.env` is ignored by Git. `JWT_SECRET_KEY` is mandatory outside `APP_ENV=test`: the API fails at startup if it is missing or shorter than 32 characters. With `APP_ENV=production` the API also refuses a wildcard or empty CORS list and the example database password, and disables the interactive API documentation. CORS uses an explicit allow-list. See [security](../security.md) for the full set of controls. Uploaded files and other runtime storage are ignored by Git.

## Module integration

Modules communicate only through the HTTP API (the frontend) and through service functions in `app/services/` (the backend). The frontend never reaches the database, Ollama or storage directly, and no module writes another module's tables except through that module's service:

| Producer | Consumer | Interface |
|---|---|---|
| Frontend portals | All backend modules | `/api/v1` REST endpoints only |
| Insurance applications | Document processing | `documents` rows and the `document_processing_jobs` queue |
| Document processing | Eligibility, workflow agent, simulated insurer | `document_status`, `document_matches_requirement` |
| Policy configuration | Knowledge (RAG) | `POST /knowledge/ingest` of a policy version |
| Eligibility | Simulated insurer | `eligibility_checks`, re-run at submission |
| Simulated insurer | Discharge | `latest_decision` (who pays: insurer, patient, or an authorized exception) |
| Treatments | Discharge | `sync_discharge_state` when treatment status changes |
| Every module | Patients | `notifications` |

The Phase 10 end-to-end test (`backend/tests/test_e2e_workflow.py`) drives the whole chain over HTTP against the deployed containers.

## Deployment view

Development (`docker-compose.yml`):

```mermaid
flowchart LR
    Browser[Browser] --> Frontend[React + Vite :5173]
    Frontend -->|/api proxy| Backend[FastAPI :8000]
    Backend -->|SQLAlchemy / psycopg| DB[(PostgreSQL + pgvector)]
    Worker[Document worker] -->|job queue| DB
    Backend --> Storage[storage/insurance-documents]
    Worker --> Storage
    Backend -->|embeddings + chat| Ollama[Ollama :11434]
```

Production (`docker-compose.prod.yml`, see the [deployment guide](../deployment-guide.md)):

```mermaid
flowchart LR
    Browser[Browser] -->|HTTPS 443| Caddy[Caddy, optional]
    Caddy --> Nginx[frontend: nginx, static build + /api proxy]
    Browser -.->|or your own TLS proxy| Nginx
    Nginx -->|/api| Backend[backend: uvicorn workers, non-root]
    Migrate[migrate: alembic upgrade head, one-shot] --> DB
    Backend --> DB[(db: PostgreSQL 16 + pgvector)]
    Worker[document-worker] --> DB
    Backend --> Storage[(app-storage volume)]
    Worker --> Storage
    Backend --> Ollama[ollama, optional profile]
```

Only the frontend port (or Caddy's) is published. The database, API, worker and Ollama are reachable only on the internal Compose network.
