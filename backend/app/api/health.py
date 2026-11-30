from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db.session import check_database_connection, get_db

router = APIRouter(prefix="/health", tags=["health"])


@router.get("", summary="Check API and database health")
def health_check(db: Session = Depends(get_db)) -> dict[str, str]:
    del db
    check_database_connection()
    return {"status": "ok", "database": "ok"}
