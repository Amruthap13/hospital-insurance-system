# Database

PostgreSQL with the pgvector extension is provisioned by the root Docker Compose file. The application schema is defined in `backend/app/db/models.py` and created by the initial Alembic migration.

See [the database schema documentation](../docs/database-schema.md) for all tables and relationships. Run migrations from `backend/` with `alembic upgrade head` after PostgreSQL is healthy.

Local database state is stored in the Docker-managed `postgres-data` volume and must not be committed.
