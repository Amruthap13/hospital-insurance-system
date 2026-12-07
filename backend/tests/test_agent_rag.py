"""Patient-agent policy RAG tests.

Two clearly separated groups:

* ``@pytest.mark.mocked`` – Ollama and pgvector are replaced by test doubles. These verify
  the agent's retrieval scoping, similarity threshold, citation format, and failure
  handling. They do NOT prove model quality or real vector retrieval.
* ``@pytest.mark.integration`` – real Ollama embeddings/chat and real PostgreSQL+pgvector.
  They run only when ``AGENT_INTEGRATION_DATABASE_URL`` points at a disposable PostgreSQL
  database with the ``vector`` extension available and Ollama is reachable at
  ``OLLAMA_BASE_URL`` with the configured models pulled. They create an isolated schema and
  drop it afterwards; they never touch application data.
"""

from __future__ import annotations

import os
import uuid
from datetime import date

import httpx
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.db.models import DocumentStatus
from app.services import agent_tools, knowledge
from tests.agent_support import add_document, build_scenario, db_session, headers

CHAT = "/api/v1/agents/patient/chat"


class _FakeChat:
    prompts: list[str] = []

    def __init__(self, **kwargs):
        pass

    def invoke(self, prompt):
        _FakeChat.prompts.append(prompt)
        return type("Response", (), {"content": "The coverage limit is 1000 [SOURCE 1]."})()


def _chunk(chunk_id: str, distance: float, policy_version_id: str, content: str = "Coverage limit: 1000; waiting period days: 0") -> dict:
    return {"id": chunk_id, "content": content, "distance": distance, "source_kind": "POLICY_CONFIGURATION", "source_section": "chunk-1",
            "source_document_id": None, "policy_version_id": policy_version_id, "provider_id": None, "scheme_id": None, "package_id": None, "embedding_model": "fake"}


@pytest.mark.mocked
def test_policy_rag_is_scoped_to_patient_policy_and_cites_sources(client, monkeypatch):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    policy_id = str(scenario.policy.id)
    strong, weak = str(uuid.uuid4()), str(uuid.uuid4())
    calls = []

    def fake_search(session, query, **filters):
        calls.append(filters)
        return [_chunk(strong, 0.10, policy_id), _chunk(weak, 0.90, policy_id, "unrelated text")]
    monkeypatch.setattr(agent_tools, "search", fake_search)
    monkeypatch.setattr(knowledge, "ChatOllama", _FakeChat)
    body = client.post(CHAT, json={"message": "What is the coverage limit of my package?"}, headers=headers(db, scenario.patient_user)).json()
    assert body["intent"] == "POLICY"
    assert calls == [{"policy_version_id": scenario.policy.id, "source_status": "CONFIGURED", "limit": 5}]
    assert body["answer"] == "The coverage limit is 1000 [SOURCE 1]."
    # Only the chunk above the similarity threshold is cited, with a stable source number.
    assert [(s["source_number"], s["chunk_id"], s["policy_version_id"], s["section"]) for s in body["sources"]] == [(1, strong, policy_id, "chunk-1")]
    assert body["sources"][0]["similarity"] == pytest.approx(0.9)
    assert "unrelated text" not in _FakeChat.prompts[-1] and '[SOURCE 1]' in _FakeChat.prompts[-1] and '[END OF SOURCE 1]' in _FakeChat.prompts[-1]
    conversation = client.get(f"/api/v1/agents/patient/conversations/{body['conversation_id']}", headers=headers(db, scenario.patient_user)).json()
    assert conversation["messages"][-1]["sources"][0]["chunk_id"] == strong
    generator.close()


@pytest.mark.mocked
def test_policy_rag_reports_insufficient_evidence_without_generation(client, monkeypatch):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    monkeypatch.setattr(agent_tools, "search", lambda session, query, **filters: [_chunk(str(uuid.uuid4()), 0.95, str(scenario.policy.id))])

    class MustNotBeCalled:
        def __init__(self, **kwargs):
            raise AssertionError("generation must not run without evidence")
    monkeypatch.setattr(knowledge, "ChatOllama", MustNotBeCalled)
    body = client.post(CHAT, json={"message": "Does my policy cover dental implants?"}, headers=headers(db, scenario.patient_user)).json()
    assert body["sources"] == [] and "Sufficient verified evidence is unavailable" in body["answer"] and body["limitations"]
    generator.close()


@pytest.mark.mocked
def test_policy_rag_unavailable_is_reported_not_fabricated(client, monkeypatch):
    db, generator = db_session(client)
    scenario = build_scenario(db)

    def unavailable(*args, **kwargs):
        raise httpx.ConnectError("Ollama is not reachable")
    monkeypatch.setattr(agent_tools, "search", unavailable)
    response = client.post(CHAT, json={"message": "What waiting period applies?"}, headers=headers(db, scenario.patient_user))
    assert response.status_code == 200
    body = response.json()
    assert body["sources"] == [] and "can't search your insurance policy right now" in body["answer"]
    assert "Policy search is temporarily unavailable, so no policy answer was generated." in body["limitations"]
    generator.close()


@pytest.mark.mocked
def test_patient_without_application_searches_general_configured_knowledge(client, monkeypatch):
    db, generator = db_session(client)
    scenario = build_scenario(db)
    db.delete(scenario.application); db.commit()
    calls = []
    monkeypatch.setattr(agent_tools, "search", lambda session, query, **filters: calls.append(filters) or [])
    client.post(CHAT, json={"message": "What does the policy cover?"}, headers=headers(db, scenario.patient_user))
    assert calls == [{"policy_version_id": None, "source_status": "CONFIGURED", "limit": 5}]
    generator.close()


# ------------------------------------------------------------------ live integration

def _live_services() -> tuple[str | None, str]:
    url = os.environ.get("AGENT_INTEGRATION_DATABASE_URL")
    if not url:
        return None, "AGENT_INTEGRATION_DATABASE_URL is not set"
    settings = get_settings()
    try:
        tags = httpx.get(f"{settings.ollama_base_url}/api/tags", timeout=3).json()
    except Exception as exc:  # pragma: no cover - environment dependent
        return None, f"Ollama is not reachable at {settings.ollama_base_url}: {type(exc).__name__}"
    models = {item.get("name", "").split(":")[0] for item in tags.get("models", [])}
    needed = {settings.ollama_chat_model.split(":")[0], settings.ollama_embedding_model.split(":")[0]}
    if not needed <= models:
        return None, f"Ollama models not pulled: {sorted(needed - models)}"
    return url, ""


@pytest.fixture()
def live_session():
    url, reason = _live_services()
    if url is None:
        pytest.skip(f"live integration unavailable: {reason}")
    from app.db.base import Base
    schema = f"agent_it_{uuid.uuid4().hex[:10]}"
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    scoped = engine.execution_options(schema_translate_map={None: schema})
    Base.metadata.create_all(scoped)
    session = sessionmaker(bind=scoped, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()


@pytest.mark.integration
def test_live_ollama_pgvector_policy_answer_with_citations(live_session):
    from app.services.agent_runtime import record_action  # noqa: F401 - ensures runtime import works live
    from app.db.models import AgentRun
    from app.services.knowledge import ingest_policy_version
    from app.services.patient_agent import run_patient_graph
    db = live_session
    scenario = build_scenario(db, "live")
    scenario.package.waiting_period_days = 30
    db.commit()
    assert ingest_policy_version(db, scenario.policy.id) > 0
    run = AgentRun(agent_type="PATIENT_ASSISTANCE", user_id=scenario.patient_user.id, patient_id=scenario.patient.id, status="RUNNING")
    db.add(run); db.commit()
    state = run_patient_graph(db, user=scenario.patient_user, run_id=run.id, question="What is the coverage limit and waiting period of my package?")
    assert state["intent"] == "POLICY"
    assert state["sources"], "real retrieval should find the ingested policy"
    assert all(source["policy_version_id"] == str(scenario.policy.id) for source in state["sources"])
    assert "1000" in state["answer"] or "30" in state["answer"]
    unsupported = run_patient_graph(db, user=scenario.patient_user, run_id=run.id, question="What horoscope should I follow next month?")
    assert unsupported["intent"] == "UNSUPPORTED" and unsupported["sources"] == []


@pytest.mark.integration
def test_live_rag_evaluation_set(live_session):
    from app.services.knowledge import ingest_policy_version
    from app.services.rag_evaluation import evaluate_retrieval
    db = live_session
    scenario = build_scenario(db, "evalset")
    add_document(db, scenario, document_type="IDENTITY_PROOF", status=DocumentStatus.VERIFIED)
    ingest_policy_version(db, scenario.policy.id)
    report = evaluate_retrieval(db)
    assert report["question_count"] == 3
    assert report["source_reference_rate"] >= 2 / 3
    assert report["unsupported_question_accuracy"] >= 2 / 3
