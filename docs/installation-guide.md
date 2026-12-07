# Installation guide (local development)

This guide sets up CareBridge on a workstation for development or a demonstration. To deploy for real users, follow the [deployment guide](./deployment-guide.md).

## 1. Requirements

| Tool | Version | Needed for |
|---|---|---|
| Docker Desktop (or Docker Engine with Compose) | 24+ | The database, API, worker and Ollama |
| Python | 3.12+ | Running the backend or its tests outside Docker |
| Node.js and npm | 20+ and 10+ | Running the frontend or its tests outside Docker |
| Free RAM | about 12 GB | `qwen2.5:7b` alone needs about 8 GB |

Tesseract OCR is installed in the backend image. If you run the backend directly on the host, install Tesseract too, or OCR of scanned images will fail; PDF text extraction works without it.

## 2. Configure

```powershell
Copy-Item .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

In `.env`:

- Put the generated value in `JWT_SECRET_KEY`.
- Change `POSTGRES_PASSWORD` and the password inside `DATABASE_URL` to the same new value.
- If port 5432 is taken on the host, set `POSTGRES_HOST_PORT` (for example `5433`).

Every setting is described in [environment configuration](./environment-configuration.md).

## 3. Start

```powershell
docker compose up --build -d
docker compose exec backend alembic upgrade head
docker compose exec ollama ollama pull nomic-embed-text
docker compose exec ollama ollama pull qwen2.5:7b
```

Check that everything is up:

```powershell
docker compose ps
Invoke-RestMethod http://localhost:8000/api/v1/health/dependencies
```

`status` should be `ok`. It reports `degraded` until both models have been downloaded.

## 4. Create the first administrator

```powershell
docker compose exec backend python -m app.manage create-admin --email admin@hospital.example --first-name Ada --last-name Admin
```

The command prompts for the password without echoing it; in a script, pass it in the `ADMIN_PASSWORD` environment variable instead (`exec -e ADMIN_PASSWORD ...`). It must be at least 12 characters. The command refuses an email that already exists.

## 5. Use the system

Open http://localhost:5173 and sign in as the administrator. From there:

1. **Departments, doctors, patients:** registering a doctor or patient shows a one-time activation link. Open it (in a private window, to keep your administrator session) to set that person's password.
2. **Insurance:** create a provider, scheme, package and policy version with document requirements. Ingest the policy into the knowledge base from the policy page.
3. **Simulated insurer:** configure one for the provider.

To fill a demonstration deployment with a complete synthetic data set instead, see the [capstone demo](./capstone-demo.md).

## 6. Run the services outside Docker (optional)

Backend, from `backend/`:

```powershell
python -m venv .venv; .venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000           # API
python -m app.services.document_worker               # worker, in a second terminal
```

Set `DATABASE_URL` to `localhost` and the published port, and `OLLAMA_BASE_URL=http://localhost:11434`.

Frontend, from `frontend/`:

```powershell
npm install
npm run dev
```

Vite proxies `/api` to `http://localhost:8000`.

## 7. Tests

See [testing](./testing.md). Quick checks:

```powershell
cd backend;  python -m pytest -q
cd frontend; npm test; npx tsc -b; npm run build
```

Never point a test at the application database. Integration tests create and drop their own disposable databases on the server you give them.

## 8. Stop

```powershell
docker compose down
```

This keeps the database and model volumes. `docker compose down -v` deletes them, including every record; use it only when you mean to.
