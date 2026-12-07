# Deployment

| File | Purpose |
|---|---|
| [../docker-compose.yml](../docker-compose.yml) | Local development: hot reload, published database and API ports, development defaults. Not for production. |
| [../docker-compose.prod.yml](../docker-compose.prod.yml) | Production: built images, migrations as a one-shot service, health checks, restart policies, log rotation, persistent volumes, no published database or API port. |
| [../.env.production.example](../.env.production.example) | Production environment template. Copy it to `.env.production` (never committed). |
| [Caddyfile](./Caddyfile) | Optional HTTPS reverse proxy (`--profile https`) with automatic certificates and HSTS. |
| [../frontend/nginx.conf](../frontend/nginx.conf) | The frontend container: serves the build, proxies `/api`, sets the Content-Security-Policy and security headers. |
| [scripts/backup.sh](./scripts/backup.sh), [scripts/restore.sh](./scripts/restore.sh) | Database and document-storage backup with checksums, and restore. |

See the [deployment guide](../docs/deployment-guide.md) and [environment configuration](../docs/environment-configuration.md).
