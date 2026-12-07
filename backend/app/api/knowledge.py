from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.auth import require_roles
from app.db.models import User, UserRole
from app.db.session import get_db
from app.schemas import KnowledgeIngestRequest, KnowledgeQueryResponse, KnowledgeSearchRequest
from app.services.knowledge import grounded_answer, ingest_policy_version, ingest_verified_document, search
from app.services.rag_evaluation import evaluate_retrieval

router = APIRouter(prefix="/knowledge", tags=["verified policy knowledge"])


@router.post("/ingest")
def ingest(payload: KnowledgeIngestRequest, db: Session = Depends(get_db), admin: User = Depends(require_roles(UserRole.ADMIN))) -> dict[str, object]:
    if (payload.document_id is None) == (payload.policy_version_id is None):
        raise HTTPException(422, "Provide exactly one document_id or policy_version_id")
    withheld: list[str] = []
    try:
        if payload.document_id:
            count = ingest_verified_document(db, payload.document_id, report=withheld)
        else:
            count = ingest_policy_version(db, payload.policy_version_id, report=withheld)  # type: ignore[arg-type]
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if withheld:
        # Only the count is audited: the passages may come from a patient's document.
        record_audit(db, action="knowledge_passages_withheld", entity_type="Document" if payload.document_id else "PolicyVersion",
                     entity_id=payload.document_id or payload.policy_version_id, actor_user_id=admin.id, details={"passages": len(withheld)})
        db.commit()
    return {"chunks_created": count, "withheld_passages": withheld}


def _authorized_source_status(user: User, requested: str | None) -> str | None:
    # Patient-linked OCR chunks are not a general-purpose knowledge source for doctors.
    # A patient-specific authorization context is intentionally not exposed by this API.
    if user.role == UserRole.DOCTOR:
        if requested == "VERIFIED":
            raise HTTPException(403, "Doctor retrieval is limited to configured policy knowledge")
        return "CONFIGURED"
    return requested


@router.post("/search")
def semantic_search(payload: KnowledgeSearchRequest, db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.ADMIN, UserRole.DOCTOR))) -> list[dict[str, object]]:
    source_status = _authorized_source_status(user, payload.source_status)
    try:
        return search(db, payload.query, provider_id=payload.provider_id, scheme_id=payload.scheme_id, package_id=payload.package_id, policy_version_id=payload.policy_version_id, source_status=source_status, limit=payload.limit)
    except Exception as exc:
        raise HTTPException(503, "Knowledge retrieval is temporarily unavailable") from exc


@router.post("/query", response_model=KnowledgeQueryResponse)
def query(payload: KnowledgeSearchRequest, db: Session = Depends(get_db), user: User = Depends(require_roles(UserRole.ADMIN, UserRole.DOCTOR))) -> KnowledgeQueryResponse:
    source_status = _authorized_source_status(user, payload.source_status)
    try:
        results = search(db, payload.query, provider_id=payload.provider_id, scheme_id=payload.scheme_id, package_id=payload.package_id, policy_version_id=payload.policy_version_id, source_status=source_status, limit=payload.limit)
        return grounded_answer(payload.query, results)
    except Exception as exc:
        raise HTTPException(503, "Knowledge generation is temporarily unavailable") from exc


@router.get("/evaluation")
def evaluation(db: Session = Depends(get_db), _: User = Depends(require_roles(UserRole.ADMIN))) -> dict[str, object]:
    """Run the real retrieval evaluation set against configured Ollama and PostgreSQL."""
    try:
        return evaluate_retrieval(db)
    except Exception as exc:
        raise HTTPException(503, "Retrieval evaluation is temporarily unavailable") from exc
