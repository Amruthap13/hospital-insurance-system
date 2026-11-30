# System Architecture

## Foundation scope

Phase 1 provides a thin, runnable vertical slice: a React frontend, a FastAPI backend, and PostgreSQL with pgvector available through Docker Compose. There are no authentication, business, clinical, or insurance workflows yet.

## Runtime flow

1. The browser loads the Vite-served React application.
2. React calls `/api/v1/health` using the same-origin Vite proxy during local development.
3. FastAPI applies an explicit local CORS allow-list and routes the request.
4. SQLAlchemy opens a PostgreSQL connection and executes `SELECT 1`.
5. The API returns service and database health without exposing credentials.

## Boundaries

- `frontend/` owns presentation and browser-to-API communication.
- `backend/` owns HTTP, configuration, logging, and database connectivity.
- `database/` owns database documentation and future migration conventions.
- `ai/` is reserved for local model and agent orchestration.
- `storage/` is a runtime boundary; uploaded and generated files are excluded from Git.
- `deployment/` owns deployment notes and future production manifests.

## Configuration and security

Configuration is loaded from environment variables with `.env` support for local development. `.env` is ignored by Git. CORS is explicit, credentials are disabled for this unauthenticated foundation, and only `GET` plus `Content-Type` are permitted at the middleware layer.

## Mermaid deployment view

```mermaid
flowchart LR
    Browser[Browser] --> Frontend[React + Vite :5173]
    Frontend -->|/api proxy| Backend[FastAPI :8000]
    Backend -->|SQLAlchemy / psycopg| DB[(PostgreSQL + pgvector :5432)]
    Backend -. future .-> AI[Local AI services]
    Backend -. future .-> Storage[Secure file storage]
```
