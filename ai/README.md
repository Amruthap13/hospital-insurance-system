# AI Boundary

The AI components run inside the backend so they share its authentication, authorization and audit controls:

- `backend/app/services/knowledge.py` — policy knowledge ingestion, pgvector retrieval and grounded answers with citations (Ollama `nomic-embed-text` and `qwen2.5:7b`).
- `backend/app/services/patient_agent.py` — the LangGraph patient assistance agent.
- `backend/app/services/workflow_agent.py` — the LangGraph insurance workflow agent.
- `backend/app/services/agent_tools.py` — ownership-scoped, read-only tools the agents use.
- `backend/app/services/agent_runtime.py` — the write guard, bounded retry and run/action recording.
- `backend/app/services/document_processing.py` — OCR (Tesseract, PyMuPDF), rule-based classification and extraction.
- `backend/app/evaluation/` — the Phase 10 evaluation: synthetic document generator, datasets and the runner `python -m app.evaluation.run_ai_evaluation`.

Agents never make approval, verification, clinical or discharge decisions. Since Phase 9, clinical notes, billing statements, payments, discharge events and discharge records are also outside every agent write allow-list, so no agent can diagnose, change treatment status, mark a patient clinically ready or finalize a discharge. The workflow agent may report whether an application is ready for insurer submission; submission is a staff action, and the decision belongs to the deterministic simulated insurer (`backend/app/services/simulated_insurer.py`). See [the system architecture](../docs/architecture/system-architecture.md) and [the Phase 7 acceptance report](../docs/phase-7-acceptance-report.md).

See [the AI architecture](../docs/ai-architecture.md) and [the AI evaluation](../docs/ai-evaluation.md) for measured accuracy and known weaknesses.
