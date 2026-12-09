# AI-Powered Hospital and Health Insurance Management System

A hospital and health-insurance management system with local AI assistance. All ten development phases are implemented. This is an academic capstone project: the insurer is simulated, and all data used in development, tests and the demo is synthetic. See the [Phase 10 final report](docs/phase-10-final-report.md) for test results, the security audit and an honest readiness assessment.

- **Foundation**: React/TypeScript frontend, FastAPI backend, PostgreSQL + pgvector, Alembic migrations, Docker Compose.
- **Authentication**: JWT bearer tokens with server-side sessions, account activation and role-based access (`ADMIN`, `DOCTOR`, `PATIENT`).
- **Public hospital portal**: a responsive, login-free public overview and separate staff and patient sign-in paths. Patients sign in with their hospital-issued medical record number and password; staff use their provisioned email and password.
- **Live hospital overview**: the administrator dashboard reads current patient, insurance, document-review and discharge-queue totals from the database.
- **Audit review**: administrators can search recent audit events in the protected portal.
- **Hospital management**: patients, doctors, departments, assignments, admissions, treatments and treatment status history.
- **Insurance configuration**: providers, schemes, packages, effective-dated policy versions, document requirements, applications with status history, and deterministic eligibility checks.
- **Document processing**: validated uploads, a durable PostgreSQL job queue and worker for OCR, classification and extraction with bounded retry, and human review.
- **Policy knowledge (RAG)**: verified policy content chunked and embedded with Ollama into pgvector, with source citations.
- **LangGraph agents**: a patient assistance agent (read-only answers about the patient's own application, documents and policy) and an insurance workflow agent (processing coordination, missing-information detection, eligibility, human-review interruption). Agents can never verify documents, approve insurance or change clinical or discharge data; the backend enforces this.

- **Simulated insurer (Phase 8)**: staff submit verified, eligible applications to a configurable simulated insurer whose deterministic rules engine decides: approved (with amount and conditions), rejected, additional information required, or manual review. Information requests drive document resubmission and resubmission to the insurer. Submissions and decisions are append-only and cannot be changed, even with raw SQL on PostgreSQL. No AI agent can decide.

- **Discharge management (Phase 9)**: assigned doctors record the final diagnosis, treatment summary, recommendations, discharge summary (written or uploaded) and instructions, then mark patients clinically ready. Administrators review the ready-for-discharge queue, insurance and billing, record bills and patient payments, resolve administrative requirements, authorize documented exceptions (never for clinical requirements) and complete the final discharge, which is validated against configurable, versioned rules. Patients see their treatment status, readiness, discharge summary, instructions, final bill and insurance decision. Clinical, billing and discharge records are append-only. No AI agent can diagnose, change treatment status, mark readiness or discharge.

- **Integration, security and deployment (Phase 10)**: an end-to-end workflow test against the deployed stack, sign-in throttling, session revocation on deactivation, doctor and patient self-activation through one-time links, security headers and request IDs, production configuration checks, a production Docker Compose stack (nginx, optional Caddy HTTPS, health checks, log rotation, non-root containers), tested backup and restore scripts, a measured AI evaluation and a synthetic capstone demo.

See the [Phase 8 acceptance report](docs/phase-8-acceptance-report.md), the [Phase 9 implementation report](docs/phase-9-implementation-report.md) and the [Phase 10 final report](docs/phase-10-final-report.md).

Development fixtures, including a simulated insurer, can be created with `python -m app.seed_insurance_fixtures` (from `backend/`, development or test environments only).

## Repository structure

```text
frontend/       React + TypeScript + Vite + Tailwind + React Router
backend/        FastAPI application, configuration, database connectivity, logging
backend/app/services/  Document processing, knowledge/RAG, eligibility and LangGraph agents
backend/alembic/       Database migrations (single linear chain)
ai/             Notes on the AI boundary (the agents live in backend/app/services/)
database/       Database documentation and migration ownership notes
docs/           Requirements, architecture, API and acceptance documentation
deployment/     Container and deployment notes
storage/        Runtime document storage; uploaded files are ignored by Git
```

## Documentation

| Topic | Document |
|---|---|
| Install and run locally | [docs/installation-guide.md](docs/installation-guide.md) |
| Deploy to production | [docs/deployment-guide.md](docs/deployment-guide.md), [docs/environment-configuration.md](docs/environment-configuration.md) |
| Architecture | [docs/architecture/system-architecture.md](docs/architecture/system-architecture.md), [docs/ai-architecture.md](docs/ai-architecture.md) |
| Data and APIs | [docs/database-schema.md](docs/database-schema.md), [docs/authentication-api.md](docs/authentication-api.md), [docs/hospital-management-api.md](docs/hospital-management-api.md) |
| Security | [docs/security.md](docs/security.md) |
| Testing and AI evaluation | [docs/testing.md](docs/testing.md), [docs/ai-evaluation.md](docs/ai-evaluation.md) |
| Limitations | [docs/known-limitations.md](docs/known-limitations.md) |
| Capstone demo | [docs/capstone-demo.md](docs/capstone-demo.md) |

## Prerequisites

- Docker Desktop with Docker Compose
- Node.js 20+ and npm 10+ for local frontend development
- Python 3.12+ and a virtual environment for local backend development

## Configuration

Copy `.env.example` to `.env`, change the local database password, and set `JWT_SECRET_KEY` to a stable random value of at least 32 characters. The API refuses to start without it (only `APP_ENV=test` may omit it):

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Never commit `.env` or production secrets. If port 5432 is already used by a PostgreSQL installed on the host, set `POSTGRES_HOST_PORT` (for example `5433`) and use that port in host-side connection strings.

For Docker Compose, the default `DATABASE_URL` uses the service name `db`. For a backend running directly on the host, use `localhost` instead of `db`:

```text
DATABASE_URL=postgresql+psycopg://health_app:change-this-local-password@localhost:5432/health_insurance
```

## Start with Docker Compose

```powershell
Copy-Item .env.example .env
docker compose up --build
```

Services:

- Frontend: http://localhost:5173
- Backend: http://localhost:8000
- Backend OpenAPI: http://localhost:8000/docs
- PostgreSQL: localhost:`POSTGRES_HOST_PORT` (default 5432)
- Ollama: http://localhost:11434
- Document worker: background service (`python -m app.services.document_worker`)

Apply migrations and pull the local models once:

```powershell
docker compose exec backend alembic upgrade head
docker compose exec ollama ollama pull nomic-embed-text
docker compose exec ollama ollama pull qwen2.5:7b
```

Create the first administrator (the password is read from `ADMIN_PASSWORD` or prompted for):

```powershell
docker compose exec backend python -m app.manage create-admin --email admin@hospital.example --first-name Ada --last-name Admin
```

Open http://localhost:5173 for the public hospital overview. Use **Login** to choose Hospital Faculty / Admin (provisioned staff email) or Patient (hospital-issued Patient ID). Administrators register patients; the backend generates a unique Patient ID and displays it with the one-time activation link. For patient account recovery, contact hospital support; an administrator can issue a fresh single-use reset link after verifying identity. No email/SMS recovery service is configured.

## Stop services

```powershell
docker compose down
```

The PostgreSQL data volume is retained. To remove the local database volume, use `docker compose down -v` only with explicit approval because it destroys local database state.

## Local development

Backend:

```powershell
python -m venv backend\.venv
backend\.venv\Scripts\Activate.ps1
python -m pip install -r backend\requirements.txt
Copy-Item .env.example .env
uvicorn app.main:app --app-dir backend --reload --host 0.0.0.0 --port 8000
```

Frontend:

```powershell
Set-Location frontend
npm install
npm run dev
```

When the frontend runs outside Docker, Vite proxies `/api` to `http://localhost:8000`.

## Verification commands

```powershell
docker compose ps
Invoke-RestMethod http://localhost:8000/api/v1/health

# Backend tests (from backend/). Live tests are skipped unless the services below are configured.
python -m pytest
python -m pytest -m "not integration and not mocked"   # real in-process tests only

# Live PostgreSQL + Ollama tests: point at a disposable database, never the application database.
$env:AGENT_INTEGRATION_DATABASE_URL = "postgresql+psycopg://USER:PASSWORD@localhost:5433/phase7_integration"
$env:OLLAMA_BASE_URL = "http://localhost:11434"
python -m pytest -m integration -rs

# End-to-end workflow against a running deployment (synthetic data; see docs/testing.md)
$env:E2E_BASE_URL = "http://127.0.0.1:8080"; python -m pytest -m e2e

# Frontend (from frontend/)
npm test
npx tsc -b
npm run build
```

See [docs/architecture/system-architecture.md](docs/architecture/system-architecture.md), [docs/database-schema.md](docs/database-schema.md), [docs/hospital-management-api.md](docs/hospital-management-api.md) and [docs/requirements/functional-requirements.md](docs/requirements/functional-requirements.md).
