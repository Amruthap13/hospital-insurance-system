# Non-Functional Requirements

## Phase 1 baseline

- **Security:** Secrets must be provided by environment variables. `.env`, local database data, uploaded documents, and virtual environments must be excluded from Git.
- **Authorization:** No authorization is implemented yet; future endpoints must enforce role and resource-level authorization in backend code.
- **Privacy:** Development and test data must be synthetic. Patient data must never cross resource boundaries.
- **Reliability:** The backend health endpoint must fail when PostgreSQL connectivity fails rather than returning a fake success.
- **Observability:** Backend logs must be emitted as structured JSON with timestamp, level, logger, and message fields.
- **Configuration:** Local origins and database settings must be configurable without source changes.
- **Reproducibility:** Runtime dependencies are version-pinned in the backend requirements and frontend package manifest.
- **Maintainability:** Frontend and backend code are separated into modular source directories with explicit future boundaries.
- **Portability:** Docker Compose provides a repeatable local development environment.

## Future operational requirements

Production hardening will define secret management, TLS, object-storage policy, backups, retention, rate limiting, security testing, migration procedures, audit retention, and model/embedding lifecycle management.
