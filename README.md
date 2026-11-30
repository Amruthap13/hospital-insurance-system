# AI-Powered Hospital and Health Insurance Management System

Phase 1 establishes the project foundation only. It does not implement authentication, patient registration, insurance workflows, medical records, or other business features.

## Repository structure

```text
frontend/       React + TypeScript + Vite + Tailwind + React Router
backend/        FastAPI application, configuration, database connectivity, logging
ai/             Reserved for local AI agents and retrieval components
database/       Database documentation and migration ownership notes
docs/           Requirements and architecture documentation
deployment/     Container and deployment notes
storage/        Runtime storage boundary; uploaded/generated files are ignored
```

## Prerequisites

- Docker Desktop with Docker Compose
- Node.js 20+ and npm 10+ for local frontend development
- Python 3.12+ and a virtual environment for local backend development

## Configuration

Copy `.env.example` to `.env` and change the local database password if desired. Never commit `.env` or production secrets.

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
- PostgreSQL: localhost:5432

Open the frontend and select **Check backend health**. The request is sent through the Vite proxy to `/api/v1/health` and verifies the backend plus its PostgreSQL connection.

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
Set-Location frontend
npm run build
```

See [docs/architecture/system-architecture.md](docs/architecture/system-architecture.md) and [docs/requirements/functional-requirements.md](docs/requirements/functional-requirements.md) for the foundation decisions and requirements baseline.
