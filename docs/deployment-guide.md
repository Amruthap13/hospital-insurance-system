# Deployment guide

This guide deploys CareBridge with Docker Compose on one Linux host, using `docker-compose.prod.yml`. The stack has these parts:

| Service | Image | Role | Published |
|---|---|---|---|
| `db` | `pgvector/pgvector:pg16` | PostgreSQL 16 with pgvector | No |
| `migrate` | `carebridge-backend` | Applies Alembic migrations, then exits. The API and worker start only after it succeeds. | No |
| `backend` | `carebridge-backend` | FastAPI API running uvicorn (2 workers by default) as an unprivileged user | No |
| `document-worker` | `carebridge-backend` | OCR, classification and extraction job worker | No |
| `frontend` | `carebridge-frontend` (nginx) | Serves the React build and proxies `/api` to the backend | `HTTP_BIND:HTTP_PORT` (default `127.0.0.1:8080`) |
| `ollama` (profile `ollama`) | `ollama/ollama` | Local LLM and embedding models | No |
| `ollama-models` (profile `ollama`) | `ollama/ollama` | Downloads the configured models, then exits | No |
| `https-proxy` (profile `https`) | `caddy` | TLS termination with automatic certificates, plus HSTS | 443 and 80 |

The database, API and Ollama are reachable only inside the Compose network. The only entry point is the frontend proxy, or Caddy in front of it.

## 1. Prerequisites

- Docker Engine 24 or later with the Compose plugin.
- About 4 GB of RAM for the application plus about 8 GB for `qwen2.5:7b` in Ollama. A GPU is optional; without one, LLM answers take tens of seconds.
- About 15 GB of disk for the images and models, plus room for the database and uploaded documents.
- For public HTTPS: a DNS name pointing at the host, with ports 80 and 443 reachable (needed for the ACME challenge).

## 2. Configure

```sh
cp .env.production.example .env.production
chmod 600 .env.production
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # JWT_SECRET_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # POSTGRES_PASSWORD
```

Set every value marked `REQUIRED`. The [environment configuration](./environment-configuration.md) reference describes each variable.

Never commit `.env.production`; `.gitignore` excludes it. Compose refuses to start when a required secret is missing. The API also refuses to start in production in any of these cases:

- `JWT_SECRET_KEY` is shorter than 32 characters.
- `BACKEND_CORS_ORIGINS` is empty or `*`.
- The database password is still the example value.

## 3. Build and start

```sh
docker compose -p carebridge --env-file .env.production -f docker-compose.prod.yml --profile ollama --profile https up -d --build
docker compose -p carebridge --env-file .env.production -f docker-compose.prod.yml ps
```

To use an existing Ollama server, leave out `--profile ollama` and set `OLLAMA_BASE_URL`. If you terminate TLS yourself, leave out `--profile https` (see section 6).

The first start downloads the models; this takes a while. Check progress with `docker compose ... logs -f ollama-models`.

## 4. Create the first administrator

The command reads the password from `ADMIN_PASSWORD`, or prompts for it. It is never passed as an argument.

```sh
docker compose -p carebridge --env-file .env.production -f docker-compose.prod.yml exec backend \
  python -m app.manage create-admin --email admin@hospital.example --first-name Ada --last-name Admin
```

All other accounts are created in the admin portal:

1. When an administrator registers a patient or doctor, the portal shows a **one-time activation link**.
2. The administrator gives the link to the person through a secure channel. The system sends no email.
3. The person opens the link and chooses a password.

**New activation link** issues a fresh link when one has expired; the same link also works as an administrator-initiated password reset.

## 5. Verify

```sh
curl -fsS http://127.0.0.1:8080/api/v1/health                 # {"status":"ok","database":"ok"}
curl -fsS http://127.0.0.1:8080/api/v1/health/dependencies    # migration revision, Ollama and model availability
```

`/health/dependencies` reports `"status": "degraded"` while Ollama or a model is missing. The API keeps working without them: AI features report that they are unavailable instead of answering. In production the interactive API documentation (`/docs`, `/openapi.json`) is disabled.

## 6. HTTPS and reverse proxy

**Bundled Caddy** (`--profile https`): set `SITE_ADDRESS` to the public host name. Caddy obtains and renews a Let's Encrypt certificate, redirects HTTP to HTTPS, adds HSTS and proxies to the frontend container. See [deployment/Caddyfile](../deployment/Caddyfile).

**Your own proxy** (nginx, a load balancer, a cloud ingress): keep `HTTP_BIND=127.0.0.1` and proxy HTTPS traffic to `http://127.0.0.1:8080`. Your proxy must:

- Terminate TLS 1.2 or later and redirect HTTP to HTTPS.
- Set `X-Forwarded-For` and `X-Forwarded-Proto`. The frontend container passes them on, so audit logs and sign-in throttling see the real client address. Do not expose the backend container directly: it trusts forwarded headers because only the proxy can reach it.
- Allow request bodies of at least 12 MB (document uploads are limited to 10 MB).
- Allow responses to take up to 180 seconds for `/api/` (local LLM answers).
- Add `Strict-Transport-Security`. The frontend container already sets the Content-Security-Policy, `X-Frame-Options`, `X-Content-Type-Options` and `Referrer-Policy`.

Set `BACKEND_CORS_ORIGINS` to the exact HTTPS origin users open, for example `https://carebridge.hospital.example`.

## 7. Backup and restore

Backups contain patient data. Encrypt them, restrict access, and keep copies off the host.

```sh
# Database (pg_dump custom format) + uploaded documents + SHA-256 checksums, while the stack runs
deployment/scripts/backup.sh /secure/backups

# Restore a backup. This replaces the current database and storage. Check the checksums first.
deployment/scripts/restore.sh /secure/backups 20261205T101500Z --yes
```

On Windows, run the scripts from Git Bash and give `ENV_FILE` as a Windows path (for example `C:/carebridge/.env.production`).

Both scripts read `COMPOSE_PROJECT` (default `carebridge`), `ENV_FILE` (default `.env.production`) and `COMPOSE_FILE` (default `docker-compose.prod.yml`). The restore script:

1. stops the API and worker;
2. restores the database with `pg_restore --clean --if-exists`;
3. replaces the document storage;
4. starts the API and worker again.

Schedule backups with cron or a systemd timer, for example nightly, and rehearse a restore regularly. The [Phase 10 final report](./phase-10-final-report.md) records the backup and restore test performed on the test deployment: a backup, a change to the database and the storage, a restore, and a check that every table, every stored file, the append-only triggers and the embeddings matched the backup.

The Ollama model volume is not backed up, because it can be downloaded again. The PostgreSQL volume (`<project>_postgres-data`) and the document volume (`<project>_app-storage`) are the data that matters. Never run `docker compose down -v` on a deployment whose data you need: it deletes the volumes.

## 8. Upgrades

```sh
deployment/scripts/backup.sh /secure/backups                       # always back up first
git pull
docker compose -p carebridge --env-file .env.production -f docker-compose.prod.yml up -d --build
```

The `migrate` service applies new migrations before the new API starts. Migrations in this project are additive and do not rewrite existing data. To roll back, redeploy the previous version and restore the backup taken before the upgrade.

## 9. Logging and monitoring

Each container logs to stdout, and Docker rotates the logs (`json-file`, 10 MB × 5 files per container).

- **Backend and worker:** write one JSON object per line. API requests produce an access line with `request_id`, method, path, status and `duration_ms`.
- **Request IDs:** each request's ID is returned in the `X-Request-ID` response header. When users report an error, ask for this ID: unhandled errors are logged with it, and the client receives only `{"detail": "Internal server error", "request_id": ...}`.
- **Health checks:** the API, worker, database and Ollama have container health checks, and Docker restarts failed services (`restart: unless-stopped`).
- **Worker:** the worker writes a heartbeat file on every poll. If the worker is stopped mid-job, the job is picked up again after `DOCUMENT_PROCESSING_LEASE_SECONDS`.

Suggested alerts:

- `/api/v1/health` not returning 200.
- `/api/v1/health/dependencies` reporting `degraded`.
- A container not healthy for more than 5 minutes.
- Repeated `unhandled_error` or `integrity_conflict` log lines.
- A rise in `login_throttled` audit events.
- Disk space on the Docker volume host.

Ship the JSON logs to your log platform, for example with Docker's `fluentd`, `gelf` or `awslogs` logging drivers in place of `json-file`.

## 10. Operational security checklist

- [ ] `.env.production` is mode 600, not committed, and backed up separately from data backups.
- [ ] TLS is terminated with a valid certificate; HTTP redirects to HTTPS; HSTS is enabled.
- [ ] Only the proxy port is reachable from outside (check with `docker compose ps` and a port scan).
- [ ] The first administrator's password is stored in a password manager. Further administrators are named individuals, not shared accounts.
- [ ] Nightly backups run, are encrypted, are copied off the host, and a restore has been rehearsed.
- [ ] Host OS and Docker updates are applied. Images are rebuilt regularly to pick up base-image security fixes.
- [ ] The simulated insurer is labelled as simulated. Do not connect it to real claims.
