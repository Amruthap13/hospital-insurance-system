"""Health endpoints for container health checks and monitoring. They expose no patient data."""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Response, status
from sqlalchemy import text

from app.core.config import get_settings
from app.db.session import check_database_connection, engine

router = APIRouter(prefix="/health", tags=["health"])


@router.get("", summary="Check API and database health")
def health_check(response: Response) -> dict[str, str]:
    """Used by the container health check: 503 when the database is unreachable."""
    try:
        check_database_connection()
    except Exception:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable", "database": "unreachable"}
    return {"status": "ok", "database": "ok"}


@router.get("/dependencies", summary="Report database migration and local AI availability")
def dependencies() -> dict[str, object]:
    """For monitoring. Always 200: the API works without Ollama (AI features report themselves unavailable)."""
    settings = get_settings()
    result: dict[str, object] = {"database": "ok", "migration": None, "ollama": "unreachable", "models": {}}
    try:
        with engine.connect() as connection:
            result["migration"] = connection.scalar(text("SELECT version_num FROM alembic_version"))
    except Exception:
        result["database"] = "unreachable"
    try:
        tags = httpx.get(f"{settings.ollama_base_url.rstrip('/')}/api/tags", timeout=3.0).json()
        available = {item.get("name", "") for item in tags.get("models", [])}
        result["ollama"] = "ok"
        result["models"] = {model: any(name == model or name.startswith(f"{model}:") for name in available)
                            for model in (settings.ollama_chat_model, settings.ollama_embedding_model)}
    except Exception:
        pass
    result["status"] = "ok" if result["database"] == "ok" and result["ollama"] == "ok" and all(result["models"].values()) else "degraded"
    return result
