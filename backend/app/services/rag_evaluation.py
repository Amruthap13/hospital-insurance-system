"""Live retrieval evaluation; it never fabricates results when Ollama is unavailable."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.services.knowledge import grounded_answer, search

QUESTION_SET = Path(__file__).parents[1] / "evaluation" / "rag_questions.json"


def evaluate_retrieval(db: Session) -> dict[str, Any]:
    questions = json.loads(QUESTION_SET.read_text(encoding="utf-8"))
    results: list[dict[str, Any]] = []
    for item in questions:
        retrieved = search(db, item["question"], limit=5)
        supported = bool(retrieved)
        relevant = any(all(term.lower() in row["content"].lower() for term in item["expected_terms"]) for row in retrieved) if item["expected_terms"] else True
        grounded = grounded_answer(item["question"], retrieved)
        unsupported_correct = (not grounded["evidence_available"]) if not item["expected_supported"] else grounded["evidence_available"]
        source_references = all(row["source_section"] and (row["policy_version_id"] or row["source_document_id"]) for row in retrieved) if retrieved else False
        results.append({"id": item["id"], "retrieved": len(retrieved), "relevant": relevant, "source_references": source_references, "unsupported_handled": unsupported_correct})
    total = len(results)
    return {
        "question_count": total,
        "retrieval_relevance_rate": sum(row["relevant"] for row in results) / total if total else 0,
        "source_reference_rate": sum(row["source_references"] for row in results) / total if total else 0,
        "unsupported_question_accuracy": sum(row["unsupported_handled"] for row in results) / total if total else 0,
        "results": results,
    }
