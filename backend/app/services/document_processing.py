"""Untrusted-document processing. OCR output is data only and never instructions."""

from datetime import datetime, timezone
from pathlib import Path
import re
import uuid

import fitz
from PIL import Image
import pytesseract
from sqlalchemy import delete

from app.db.models import Document, DocumentClassification, DocumentExtraction, DocumentOCR, DocumentStatus, DocumentStatusHistory
from app.db.session import SessionLocal


# Only documents still owned by the automated pipeline may be (re)processed; a human
# review decision (VERIFIED, REJECTED, RESUBMISSION_REQUIRED) is never overwritten.
REPROCESSABLE_STATUSES = frozenset({DocumentStatus.UPLOADED, DocumentStatus.PROCESSING, DocumentStatus.PROCESSING_FAILED})


class PermanentProcessingError(ValueError):
    """A failure that retrying cannot fix (for example an unsafe storage path)."""


def process_document(document_id: uuid.UUID | str, storage_root: str, *, final_attempt: bool = True) -> None:
    """Run OCR, classification and extraction for one document.

    Idempotent: results from an earlier attempt are replaced, never duplicated. On failure
    the exception is re-raised so the caller (the worker) can schedule a bounded retry; the
    document is marked PROCESSING_FAILED only on the final attempt or for a permanent error.
    """
    document_id = uuid.UUID(str(document_id))
    with SessionLocal() as db:
        document = db.get(Document, document_id)
        if document is None or document.status not in REPROCESSABLE_STATUSES:
            return
        _transition(db, document, DocumentStatus.PROCESSING, "Processing started")
        db.commit()
        try:
            path = (Path(storage_root) / document.storage_key).resolve()
            root = Path(storage_root).resolve()
            if path.parent != root / "insurance-documents" or not path.is_file() or path.is_symlink():
                raise PermanentProcessingError("Stored document path is not safe")
            text = _ocr(path, document.mime_type)
            classification, confidence = _classify(text, document.file_name)
            fields, missing, uncertain = _extract(text)
            now = datetime.now(timezone.utc)
            _clear_results(db, document.id)
            db.add(DocumentOCR(document_id=document.id, text=text, processed_at=now))
            db.add(DocumentClassification(document_id=document.id, document_type=classification, confidence=confidence, method="RULE_BASED", needs_review=confidence < 70, classified_at=now))
            db.add(DocumentExtraction(document_id=document.id, fields=fields, missing_fields=missing, uncertain_fields=uncertain, method="RULE_BASED", extracted_at=now))
            _transition(db, document, DocumentStatus.PROCESSED, "OCR and document analysis completed")
            db.commit()
        except Exception as exc:
            db.rollback()
            if final_attempt or isinstance(exc, PermanentProcessingError):
                document = db.get(Document, document_id)
                if document is not None:
                    _clear_results(db, document.id)
                    db.add(DocumentOCR(document_id=document.id, error=str(exc)[:2000]))
                    _transition(db, document, DocumentStatus.PROCESSING_FAILED, "Document processing failed")
                    db.commit()
            raise


def _transition(db, document: Document, status: DocumentStatus, reason: str) -> None:
    if document.status == status:
        return
    db.add(DocumentStatusHistory(document_id=document.id, previous_status=document.status, new_status=status, reason=reason))
    document.status = status


def _clear_results(db, document_id) -> None:
    for model in (DocumentOCR, DocumentClassification, DocumentExtraction):
        db.execute(delete(model).where(model.document_id == document_id))
    db.flush()


def _ocr(path: Path, mime_type: str) -> str:
    if mime_type == "application/pdf":
        pdf = fitz.open(path)
        text = "\n".join(page.get_text() for page in pdf).strip()
        if text:
            return text[:200_000]
        pages = [page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False) for page in pdf]
        return "\n".join(pytesseract.image_to_string(Image.frombytes("RGB", [pix.width, pix.height], pix.samples)) for pix in pages)[:200_000]
    with Image.open(path) as image:
        image.verify()
    with Image.open(path) as image:
        return pytesseract.image_to_string(image)[:200_000]


def _classify(text: str, filename: str) -> tuple[str, int]:
    haystack = f"{filename} {text}".lower()
    options = [("IDENTITY_PROOF", ("passport", "identity", "national id")), ("INSURANCE_CARD", ("insurance card", "member id")), ("INSURANCE_POLICY", ("policy number", "policy validity")), ("PRESCRIPTION", ("prescription", "dosage")), ("DIAGNOSTIC_REPORT", ("diagnostic", "laboratory", "radiology")), ("PREVIOUS_MEDICAL_RECORD", ("medical record", "medical history")), ("ADMISSION_DOCUMENT", ("admission", "inpatient")), ("HOSPITAL_BILL", ("invoice", "bill amount", "hospital bill")), ("DISCHARGE_SUMMARY", ("discharge summary", "discharged"))]
    matches = [(name, sum(word in haystack for word in words)) for name, words in options]
    name, score = max(matches, key=lambda item: item[1])
    return (name, min(100, 50 + score * 20)) if score else ("UNKNOWN", 0)


def _extract(text: str) -> tuple[dict[str, object], list[str], list[str]]:
    patterns: dict[str, str | tuple[str, ...]] = {
        # An explicit "Patient name" label wins. A bare "Name" label is used only when it does not belong to
        # another party: "Hospital Name: ..." used to be extracted as the patient's name (Phase 10 evaluation).
        "patient_name": (r"patient\s+name\s*[:#-]\s*([^\n]{2,})",
                         r"(?<![a-z])(?<!hospital )(?<!provider )(?<!insurer )(?<!doctor )(?<!company )(?<!file )name\s*[:#-]\s*([^\n]{2,})"),
        "policy_number": r"(?:policy|member)\s*(?:number|id)\s*[:#-]?\s*([A-Z0-9-]+)",
        "provider_name": r"(?:provider|insurer)\s*[:#-]?\s*([^\n]{3,})",
        "policy_validity": r"(?:policy\s+)?valid(?:ity|\s+from)\s*[:#-]?\s*([^\n]{3,})",
        "document_date": r"(?:document\s+date|date)\s*[:#-]\s*([0-9]{1,4}[-/]\d{1,2}[-/]\d{1,4})",
        "hospital_name": r"hospital(?:\s+name)?\s*[:#-]\s*([^\n]{3,})",
        "bill_amount": r"(?:total|bill amount)\s*:?\s*\$?\s*([0-9]+(?:\.[0-9]{1,2})?)",
    }
    fields: dict[str, object] = {}
    uncertain: list[str] = []
    for field, pattern in patterns.items():
        candidates = (pattern,) if isinstance(pattern, str) else pattern
        match = next((found for candidate in candidates if (found := re.search(candidate, text, re.IGNORECASE))), None)
        if match: fields[field] = match.group(1).strip()
        else: uncertain.append(field)
    missing = [field for field in ("patient_name", "policy_number", "provider_name", "policy_validity", "document_date", "hospital_name") if field not in fields]
    return fields, missing, uncertain
