# Environment configuration

The backend reads its settings from environment variables, falling back to a `.env` file (`backend/app/core/config.py`). Names are case-insensitive.

There are two templates:

- [.env.example](../.env.example) for local development with `docker-compose.yml`.
- [.env.production.example](../.env.production.example) for `docker-compose.prod.yml`.

Real environment files are excluded from Git. Never commit secrets.

## Required

| Variable | Used by | Notes |
|---|---|---|
| `JWT_SECRET_KEY` | API | HS256 signing secret, at least 32 random characters. Generate it with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Changing it signs everyone out. Only `APP_ENV=test` may leave it empty. |
| `DATABASE_URL` | API, worker, migrations | `postgresql+psycopg://USER:PASSWORD@HOST:5432/DB`. The production Compose file builds it from `POSTGRES_USER`, `POSTGRES_PASSWORD` and `POSTGRES_DB`. |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | `db` container | Required in production; Compose refuses to start without them. |
| `BACKEND_CORS_ORIGINS` | API | Comma-separated browser origins. In production it must list explicit origins; `*` and an empty value are refused at startup. |

## Application

| Variable | Default | Notes |
|---|---|---|
| `APP_ENV` | `development` | `production` enables the startup safety checks and hides the interactive API documentation. `test` allows a generated JWT secret, for automated tests only. |
| `LOG_LEVEL` | `INFO` | Structured JSON logs on stdout. |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `30` | Lifetime of a sign-in session token. Sessions are also stored server-side, so signing out, changing the password or deactivating the account revokes them immediately. |
| `ACTIVATION_TOKEN_EXPIRE_HOURS` | `24` | Lifetime of the one-time activation (or password reset) link. |
| `STORAGE_DIR` | `storage` (`/app/storage` in containers) | Uploaded documents and discharge summaries. In production this is the `app-storage` volume, shared by the API and the worker. |
| `DOCUMENT_MAX_UPLOAD_BYTES` | `10485760` | Patient document upload limit. |
| `DOCUMENT_PROCESSING_POLL_SECONDS` | `2` | Worker poll interval when the queue is empty. |
| `DOCUMENT_PROCESSING_MAX_ATTEMPTS` | `3` | Attempts before a document is marked `PROCESSING_FAILED`. |
| `DOCUMENT_PROCESSING_LEASE_SECONDS` | `600` | A job left in processing longer than this (because its worker stopped) is picked up again. |
| `LOGIN_MAX_FAILURES_PER_ACCOUNT` | `5` | Failed sign-ins on one account within the window before it is temporarily locked (HTTP 429). |
| `LOGIN_MAX_FAILURES_PER_IP` | `30` | Failed sign-ins from one client address within the window. Raise it if many users share one address (NAT). |
| `LOGIN_FAILURE_WINDOW_MINUTES` | `15` | Throttling window, and the lock duration. |

## Local AI

| Variable | Default | Notes |
|---|---|---|
| `OLLAMA_BASE_URL` | `http://ollama:11434` | Ollama server for embeddings and chat. |
| `OLLAMA_CHAT_MODEL` | `qwen2.5:7b` | Used for grounded policy answers. |
| `OLLAMA_EMBEDDING_MODEL` | `nomic-embed-text` | 768-dimension embeddings stored in pgvector. Changing the model requires re-ingesting the knowledge base. |
| `EMBEDDING_DIMENSIONS` | `768` | Must match the embedding model and the `knowledge_chunks` vector column. |
| `KNOWLEDGE_CHUNK_SIZE`, `KNOWLEDGE_CHUNK_OVERLAP` | `900`, `120` | Chunking used at ingestion. |
| `KNOWLEDGE_MIN_SIMILARITY` | `0.35` | Retrieved chunks below this cosine similarity are not used as evidence or cited. |
| `AGENT_MAX_NODE_ATTEMPTS`, `AGENT_RETRY_BACKOFF_SECONDS` | `3`, `0.5` | Bounded retry of agent graph nodes on transient database errors. |

## Production Compose only

| Variable | Default | Notes |
|---|---|---|
| `HTTP_BIND`, `HTTP_PORT` | `127.0.0.1`, `8080` | Where the frontend container (the application entry point) listens. |
| `SITE_ADDRESS` | `localhost` | Public host name for the optional Caddy HTTPS proxy (`--profile https`). |
| `HTTPS_BIND`, `HTTPS_PORT`, `ACME_HTTP_PORT` | `0.0.0.0`, `443`, `80` | Caddy's published ports. |
| `API_WORKERS` | `2` | uvicorn worker processes. |
| `IMAGE_TAG` | `latest` | Tag for the locally built `carebridge-backend` and `carebridge-frontend` images. |

## Frontend build

| Variable | Default | Notes |
|---|---|---|
| `VITE_API_BASE_URL` | empty | Empty means same-origin `/api`, which the nginx container and the Vite dev proxy serve. Set it only when the API is on another origin, and add that origin's frontend to `BACKEND_CORS_ORIGINS`. |
| `VITE_DEV_API_PROXY_TARGET` | `http://localhost:8000` | Development only: where Vite proxies `/api`. |

## Operational commands

These read some of their input from the environment. Secrets are never passed as command-line arguments.

| Command | Variables |
|---|---|
| `python -m app.manage create-admin --email … --first-name … --last-name …` | `ADMIN_PASSWORD` (at least 12 characters; prompted for if unset) |
| `python -m app.demo --base-url … --confirm-synthetic` | `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `DEMO_PASSWORD` |
| `python -m app.evaluation.run_ai_evaluation --sections … --base-url …` | `ADMIN_EMAIL`, `ADMIN_PASSWORD` (`rag` and `agents` sections only) |
| `deployment/scripts/backup.sh`, `restore.sh` | `COMPOSE_PROJECT`, `ENV_FILE`, `COMPOSE_FILE` |
| `pytest -m integration` | `AGENT_INTEGRATION_DATABASE_URL` (a server whose disposable test databases may be created), `OLLAMA_BASE_URL` |
| `pytest -m e2e` | `E2E_BASE_URL`, `E2E_ADMIN_EMAIL`, `E2E_ADMIN_PASSWORD`, optional `E2E_REPORT` |
