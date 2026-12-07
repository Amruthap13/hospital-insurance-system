"""Deterministic, read-only interpretation of an insurance application's document state.

These helpers are shared by the deterministic eligibility service and both LangGraph
agents so that "is this mandatory document satisfied?" has exactly one definition.
They never write to the database.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from app.db.models import Document, DocumentRequirement, DocumentStatus

# Statuses that represent a decision made by an authorized human reviewer.
HUMAN_DECIDED_STATUSES = frozenset({DocumentStatus.VERIFIED, DocumentStatus.REJECTED, DocumentStatus.RESUBMISSION_REQUIRED})
# A document in one of these statuses cannot satisfy a requirement.
NON_SATISFYING_STATUSES = frozenset({DocumentStatus.REJECTED, DocumentStatus.RESUBMISSION_REQUIRED})
# Automated processing finished (or failed) and a human decision is outstanding.
AWAITING_HUMAN_STATUSES = frozenset({DocumentStatus.PROCESSED, DocumentStatus.PROCESSING_FAILED})
# Automated processing has not finished yet.
IN_PROCESSING_STATUSES = frozenset({DocumentStatus.UPLOADED, DocumentStatus.PROCESSING})

STATUS_EXPLANATIONS = {
    DocumentStatus.UPLOADED: "Received and queued for automated reading.",
    DocumentStatus.PROCESSING: "Automated reading is in progress.",
    DocumentStatus.PROCESSED: "Automated reading finished; it is waiting for verification by hospital staff.",
    DocumentStatus.VERIFIED: "Verified by hospital staff.",
    DocumentStatus.REJECTED: "Rejected by hospital staff.",
    DocumentStatus.RESUBMISSION_REQUIRED: "Hospital staff asked for a corrected or clearer copy.",
    DocumentStatus.PROCESSING_FAILED: "Automated reading failed; hospital staff will review it and may ask you to upload it again.",
}


def document_status(document: Document) -> DocumentStatus:
    return DocumentStatus(document.status)


def normalize_document_type(value: str | None) -> str:
    """Compare document types independent of case, spacing, and punctuation."""
    return re.sub(r"[^a-z0-9]+", "_", (value or "").lower()).strip("_")


def document_matches_requirement(document: Document, requirement: DocumentRequirement) -> bool:
    if document.document_requirement_id is not None:
        return document.document_requirement_id == requirement.id
    return bool(document.document_type) and normalize_document_type(document.document_type) == normalize_document_type(requirement.document_type)


def satisfying_documents(requirement: DocumentRequirement, documents: Iterable[Document]) -> list[Document]:
    return [doc for doc in documents if document_matches_requirement(doc, requirement) and document_status(doc) not in NON_SATISFYING_STATUSES]


def requirement_satisfied(requirement: DocumentRequirement, documents: Iterable[Document]) -> bool:
    return bool(satisfying_documents(requirement, documents))


def missing_requirements(requirements: Iterable[DocumentRequirement], documents: Iterable[Document]) -> list[DocumentRequirement]:
    documents = list(documents)
    return [req for req in requirements if req.required and not requirement_satisfied(req, documents)]


def latest_decision_reason(document: Document) -> str | None:
    """Return the most recent human-provided reason for the document's current status."""
    reviews = sorted((review for review in document.reviews if review.notes), key=lambda review: review.reviewed_at)
    if reviews:
        return reviews[-1].notes
    current = document_status(document)
    history = [item for item in document.status_history if item.reason and item.new_status == current and item.changed_by_user_id is not None]
    return sorted(history, key=lambda item: item.changed_at)[-1].reason if history else None
