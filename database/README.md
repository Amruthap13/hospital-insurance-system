# Database

PostgreSQL with the pgvector extension is provisioned by the root Docker Compose file. Application models and Alembic migrations are intentionally deferred to Phase 2.

Local database state is stored in the Docker-managed `postgres-data` volume and must not be committed.
