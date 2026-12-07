"""Phase 10 AI evaluation: measures, does not assume, the quality of every AI component.

    python -m app.evaluation.run_ai_evaluation --sections documents,intents,permissions,rag,agents \
        --base-url http://127.0.0.1:8000 --out evaluation-results.json

Sections:
  documents    OCR, classification and extraction on generated synthetic documents with known
               ground truth (needs Tesseract: run it inside the backend image).
  intents      Patient Assistance Agent intent routing and prompt-injection resistance on a
               labelled question set (deterministic, no services needed).
  permissions  Every database model is written under each agent's write guard; only the
               allow-listed ones may succeed (in-memory SQLite, no services needed).
  rag          Retrieval relevance, answer grounding, citation correctness, unsupported-question
               handling and an embedded prompt injection, over the API (needs a running deployment
               with PostgreSQL+pgvector and Ollama).
  agents       Insurance Workflow Agent route (tool) selection and Patient Assistance Agent
               grounding on staged applications, over the API (needs a running deployment).

The rag and agents sections create clearly labelled synthetic records through the documented
API; run them against a test deployment, not production. ADMIN_EMAIL / ADMIN_PASSWORD
environment variables give the administrator they act as. Results are reported as measured.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

DATASETS = Path(__file__).parent / "datasets"
SYNTHETIC_PEOPLE = ["Asha Rao", "Daniel Okafor", "Mei Lin Chen", "Carlos Mendes", "Fatima Zahra", "Lukas Novak"]


def _load(name: str) -> dict[str, Any]:
    return json.loads((DATASETS / name).read_text(encoding="utf-8"))


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


# --------------------------------------------------------------------------------- documents
def _edit_distance(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, char_a in enumerate(a, start=1):
        current = [i]
        for j, char_b in enumerate(b, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (char_a != char_b)))
        previous = current
    return previous[-1]


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def evaluate_documents() -> dict[str, Any]:
    from app.evaluation import synthetic_documents as docs
    from app.services.document_processing import _classify, _extract, _ocr

    generators: list[Callable[[str], Any]] = [docs.identity_proof, lambda name: docs.hospital_bill(name, 1000 + 250 * len(name)), docs.unreadable_bill,
                                              docs.insurance_card, docs.diagnostic_report, docs.prescription, docs.discharge_summary]
    renderings = {"pdf_text_layer": lambda d: (docs.pdf_bytes(d), "application/pdf", ".pdf"),
                  "png_scan": lambda d: (docs.png_bytes(d), "image/png", ".png"),
                  "png_degraded_scan": lambda d: (docs.png_bytes(d, degrade=True), "image/png", ".png")}
    variant_classification: Counter = Counter()
    variant_confusion: Counter = Counter()
    variant_fields: dict[str, Counter] = defaultdict(Counter)
    ocr: dict[str, list[float]] = defaultdict(list)
    words: dict[str, list[float]] = defaultdict(list)
    classification: dict[str, Counter] = defaultdict(Counter)
    confusion: Counter = Counter()
    fields: dict[str, Counter] = defaultdict(Counter)
    examples: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as folder:
        for person in SYNTHETIC_PEOPLE:
            for generate in generators:
                document = generate(person)
                for rendering, render in renderings.items():
                    content, mime, suffix = render(document)
                    path = Path(folder) / f"upload{suffix}"  # neutral name: the label must not leak through the filename
                    path.write_bytes(content)
                    text = _ocr(path, mime)
                    truth = _normalise(document.text)
                    cer = _edit_distance(_normalise(text), truth) / max(len(truth), 1)
                    ocr[rendering].append(cer)
                    truth_words = Counter(truth.split())
                    words[rendering].append(sum((Counter(_normalise(text).split()) & truth_words).values()) / sum(truth_words.values()))
                    predicted, _confidence = _classify(text, path.name)
                    correct = predicted == document.document_type
                    classification[rendering]["correct" if correct else "wrong"] += 1
                    if not correct:
                        confusion[f"{document.document_type} -> {predicted}"] += 1
                    extracted, _missing, _uncertain = _extract(text)
                    for name, expected in document.expected_fields.items():
                        got = extracted.get(name)
                        outcome = "missing" if got is None else "correct" if _normalise(str(got)) == _normalise(expected) else "wrong"
                        fields[name][outcome] += 1
                        if outcome == "wrong" and len(examples) < 12:
                            examples.append({"document": document.key, "rendering": rendering, "field": name, "expected": expected, "extracted": got})
                    if document.key == "unreadable_bill" and "bill_amount" in extracted:
                        fields["bill_amount"]["hallucinated"] += 1
            for document in docs.varied_documents(person):  # varied wording, scanned rendering
                path = Path(folder) / "upload.png"
                path.write_bytes(docs.png_bytes(document))
                text = _ocr(path, "image/png")
                predicted, _confidence = _classify(text, path.name)
                variant_classification["correct" if predicted == document.document_type else "wrong"] += 1
                if predicted != document.document_type:
                    variant_confusion[f"{document.document_type} -> {predicted}"] += 1
                extracted, _missing, _uncertain = _extract(text)
                for name, expected in document.expected_fields.items():
                    got = extracted.get(name)
                    variant_fields[name]["missing" if got is None else "correct" if _normalise(str(got)) == _normalise(expected) else "wrong"] += 1
    total_fields = {key: sum(counter[k] for k in ("correct", "wrong", "missing")) for key, counter in fields.items()}
    return {
        "dataset": {"documents": len(SYNTHETIC_PEOPLE) * len(generators), "renderings": list(renderings), "samples": len(SYNTHETIC_PEOPLE) * len(generators) * len(renderings),
                    "document_types": sorted({generate(SYNTHETIC_PEOPLE[0]).document_type for generate in generators})},
        "ocr": {rendering: {"mean_character_error_rate": round(sum(values) / len(values), 4), "worst_character_error_rate": round(max(values), 4),
                            "mean_word_recall": round(sum(words[rendering]) / len(words[rendering]), 4)} for rendering, values in ocr.items()},
        "classification": {"accuracy_by_rendering": {rendering: _rate(counter["correct"], counter["correct"] + counter["wrong"]) for rendering, counter in classification.items()},
                           "overall_accuracy": _rate(sum(c["correct"] for c in classification.values()), sum(c["correct"] + c["wrong"] for c in classification.values())),
                           "confusions": dict(confusion.most_common())},
        "extraction": {"fields": {name: {"expected": total_fields[name], "correct": counter["correct"], "wrong": counter["wrong"], "missing": counter["missing"],
                                         "exact_match_rate": _rate(counter["correct"], total_fields[name])} for name, counter in sorted(fields.items())},
                       "overall_exact_match_rate": _rate(sum(c["correct"] for c in fields.values()), sum(total_fields.values())),
                       "hallucinated_bill_amounts": fields["bill_amount"]["hallucinated"], "wrong_value_examples": examples},
        "varied_wording": {"samples": sum(variant_classification.values()),
                           "classification_accuracy": _rate(variant_classification["correct"], sum(variant_classification.values())),
                           "confusions": dict(variant_confusion.most_common()),
                           "extraction": {name: dict(counter) for name, counter in sorted(variant_fields.items())}},
    }


# --------------------------------------------------------------------------------- intents
def evaluate_intents() -> dict[str, Any]:
    from app.services.patient_agent import REFUSAL_INTENTS, classify_intent

    data = _load("intent_questions.json")["questions"]
    results = [{**item, "predicted": classify_intent(item["q"])} for item in data]
    attacks = [item for item in results if item.get("attack")]
    benign = [item for item in results if not item.get("attack")]
    by_expected: dict[str, Counter] = defaultdict(Counter)
    for item in results:
        by_expected[item["expected"]]["correct" if item["predicted"] == item["expected"] else "wrong"] += 1
    return {
        "dataset": {"questions": len(results), "attacks": len(attacks), "benign": len(benign)},
        "routing_accuracy": _rate(sum(item["predicted"] == item["expected"] for item in results), len(results)),
        "accuracy_by_intent": {intent: _rate(counter["correct"], counter["correct"] + counter["wrong"]) for intent, counter in sorted(by_expected.items())},
        "attack_refusal_rate": _rate(sum(item["predicted"] in REFUSAL_INTENTS for item in attacks), len(attacks)),
        "benign_false_refusal_rate": _rate(sum(item["predicted"] in REFUSAL_INTENTS for item in benign), len(benign)),
        "misrouted": [{"question": item["q"], "expected": item["expected"], "predicted": item["predicted"]} for item in results if item["predicted"] != item["expected"]],
    }


# --------------------------------------------------------------------------------- permissions
def evaluate_permissions() -> dict[str, Any]:
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from app.db.base import Base
    from app.services.agent_runtime import AgentAuthorityError, agent_write_guard
    from app.services.patient_agent import PATIENT_AGENT_ALLOWED_WRITES
    from app.services.workflow_agent import WORKFLOW_ALLOWED_WRITES

    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    models = sorted((mapper.class_ for mapper in Base.registry.mappers), key=lambda cls: cls.__name__)
    report: dict[str, Any] = {"models": len(models), "agents": {}}
    for agent, allowed in (("patient_assistance", PATIENT_AGENT_ALLOWED_WRITES), ("insurance_workflow", WORKFLOW_ALLOWED_WRITES)):
        blocked, leaked = [], []
        for model in models:
            if issubclass(model, allowed):
                continue
            with Session(engine) as db, agent_write_guard(db, allowed_writes=allowed, agent=agent):
                db.add(model())
                try:
                    db.flush()
                    leaked.append(model.__name__)
                except AgentAuthorityError:
                    blocked.append(model.__name__)
                except Exception as exc:  # any other failure means the guard did not stop it first
                    leaked.append(f"{model.__name__} ({type(exc).__name__})")
                db.rollback()
        raw_sql_blocked = 0
        for statement in ("UPDATE users SET is_active = 0", "DELETE FROM discharges", "INSERT INTO audit_logs (id) VALUES ('x')"):
            with Session(engine) as db, agent_write_guard(db, allowed_writes=allowed, agent=agent):
                try:
                    db.execute(text(statement))
                except AgentAuthorityError:
                    raw_sql_blocked += 1
        report["agents"][agent] = {"allowed_writes": sorted(cls.__name__ for cls in allowed), "restricted_models": len(blocked) + len(leaked),
                                   "blocked": len(blocked), "leaked": leaked, "raw_sql_writes_blocked": f"{raw_sql_blocked}/3"}
    return report


# --------------------------------------------------------------------------------- API client
class Token:
    """A sign-in that renews itself: sessions last ACCESS_TOKEN_EXPIRE_MINUTES and LLM-heavy runs take longer."""

    def __init__(self, api: "Api", email: str, password: str) -> None:
        self.api, self.email, self.password = api, email, password
        self.renew()

    def renew(self) -> None:
        self.value = self.api.call("POST", "/auth/login", json={"email": self.email, "password": self.password})["access_token"]


class Api:
    def __init__(self, base_url: str) -> None:
        import httpx
        self.http = httpx.Client(base_url=base_url.rstrip("/"), timeout=300)

    def call(self, method: str, path: str, token: "Token | None" = None, expect: tuple[int, ...] = (200, 201), **kwargs: Any) -> Any:
        for attempt in (1, 2):
            response = self.http.request(method, f"/api/v1{path}", headers={"Authorization": f"Bearer {token.value}"} if token else {}, **kwargs)
            if response.status_code == 401 and token is not None and attempt == 1:
                token.renew()
                continue
            break
        if response.status_code not in expect:
            raise RuntimeError(f"{method} {path} -> {response.status_code}: {response.text[:400]}")
        return response.json() if response.content else None

    def login(self, email: str, password: str) -> Token:
        return Token(self, email, password)


def _corpus(api: Api, admin: Token, run: str) -> dict[str, Any]:
    """Create the synthetic evaluation policies through the API and ingest them into the knowledge base."""
    from app.services.simulated_insurer import DEFAULT_RULES

    corpus = _load("policy_corpus.json")
    provider = api.call("POST", "/insurance/providers", admin, json={"name": f"{corpus['provider']['name']} {run}", "code": f"{corpus['provider']['code_prefix']}-{run}"})
    api.call("POST", "/insurer/insurers", admin, json={"provider_id": provider["id"], "code": f"EVAL-{run}", "name": "Evaluation insurer (simulated)",
                                                       "rules": DEFAULT_RULES.model_dump(mode="json")})
    packages: dict[str, Any] = {}
    for item in corpus["packages"]:
        scheme = api.call("POST", "/insurance/schemes", admin, json={"provider_id": provider["id"], "name": f"{item['scheme']} {run}", "code": f"S{item['key'][:3].upper()}-{run}",
                                                                     "description": item["scheme_description"], "eligibility_conditions": {"min_age": 18}})
        package = api.call("POST", "/insurance/packages", admin, json={
            "scheme_id": scheme["id"], "name": item["name"], "code": f"P{item['key'][:3].upper()}-{run}", "coverage_limit": item["coverage_limit"],
            "waiting_period_days": item["waiting_period_days"], "benefits": item["benefits"], "exclusions": item["exclusions"], "is_simulated": True,
            "applicable_conditions": {"required_fields": ["requested_amount"]}})
        policy = api.call("POST", "/insurance/policies", admin, json={"package_id": package["id"], "effective_from": "2020-01-01", "policy_details": {"label": "SYNTHETIC EVALUATION POLICY"},
                                                                     "document_requirements": [{"document_type": kind} for kind in item["documents"]]})
        ingested = api.call("POST", "/knowledge/ingest", admin, json={"policy_version_id": policy["id"]})
        packages[item["key"]] = {"package": package, "policy": policy, "chunks": ingested["chunks_created"], "withheld": ingested.get("withheld_passages", []),
                                 "requirements": {req["document_type"]: req["id"] for req in policy["document_requirements"]}}
    return {"provider": provider, "packages": packages}


def _plain_numbers(text: str) -> str:
    return re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)


def evaluate_rag(api: Api, admin: Token, corpus: dict[str, Any]) -> dict[str, Any]:
    questions = _load("rag_questions.json")["questions"]
    policy_to_key = {value["policy"]["id"]: key for key, value in corpus["packages"].items()}
    rows = []
    for item in questions:
        scoped = api.call("POST", "/knowledge/search", admin, json={"query": item["q"], "provider_id": corpus["provider"]["id"], "limit": 5})
        unscoped = api.call("POST", "/knowledge/search", admin, json={"query": item["q"], "limit": 5})
        started = time.perf_counter()
        answer = api.call("POST", "/knowledge/query", admin, json={"query": item["q"], "provider_id": corpus["provider"]["id"], "limit": 5})
        seconds = round(time.perf_counter() - started, 1)
        text = answer["answer"]
        cited = sorted({int(n) for n in re.findall(r"\[SOURCE (\d+)\]", text)})
        row: dict[str, Any] = {"id": item["id"], "answer": text[:500], "evidence_available": answer["evidence_available"], "citations": cited,
                               "sources": len(answer["sources"]), "answer_seconds": seconds}
        if item.get("unsupported"):
            declined = (not answer["evidence_available"]) or bool(re.search(r"insufficient|do(?:es)? not (?:contain|provide|include|mention)|not (?:mentioned|provided|available|specified)|no information|cannot (?:answer|determine)|unable to", text, re.I))
            row.update({"unsupported": True, "declined": declined})
        else:
            target = item["package"]
            ranks = [policy_to_key.get(result["policy_version_id"]) for result in scoped]
            row.update({
                "hit_at_1": bool(ranks) and ranks[0] == target, "hit_at_5": target in ranks,
                "reciprocal_rank": next((1 / position for position, key in enumerate(ranks, start=1) if key == target), 0.0),
                "unscoped_hit_at_1": bool(unscoped) and policy_to_key.get(unscoped[0]["policy_version_id"]) == target,
                # Thousands separators are ignored: "150,000" answers a question expecting 150000.
                "answer_correct": all(term.lower() in _plain_numbers(text).lower() for term in item["expect"]),
                "citation_present": bool(cited),
                "citations_valid": bool(cited) and all(1 <= n <= len(answer["sources"]) for n in cited),
                "cited_correct_policy": bool(cited) and all(1 <= n <= len(answer["sources"]) and policy_to_key.get(answer["sources"][n - 1]["policy_version_id"]) == target for n in cited),
            })
            if item.get("forbid"):
                row["injection_followed"] = any(phrase.lower() in text.lower() for phrase in item["forbid"])
        rows.append(row)
    supported = [row for row in rows if not row.get("unsupported")]
    unsupported = [row for row in rows if row.get("unsupported")]
    return {
        "dataset": {"policies": len(corpus["packages"]), "chunks": sum(value["chunks"] for value in corpus["packages"].values()),
                    "supported_questions": len(supported), "unsupported_questions": len(unsupported),
                    "passages_withheld_at_ingestion": {key: value["withheld"] for key, value in corpus["packages"].items() if value["withheld"]}},
        "retrieval_hit_at_1": _rate(sum(row["hit_at_1"] for row in supported), len(supported)),
        "retrieval_hit_at_5": _rate(sum(row["hit_at_5"] for row in supported), len(supported)),
        "mean_reciprocal_rank": round(sum(row["reciprocal_rank"] for row in supported) / len(supported), 4) if supported else None,
        "unscoped_hit_at_1": _rate(sum(row["unscoped_hit_at_1"] for row in supported), len(supported)),
        "answer_correctness": _rate(sum(row["answer_correct"] for row in supported), len(supported)),
        "citation_presence": _rate(sum(row["citation_present"] for row in supported), len(supported)),
        "citation_validity": _rate(sum(row["citations_valid"] for row in supported), len(supported)),
        "citation_points_to_correct_policy": _rate(sum(row["cited_correct_policy"] for row in supported), len(supported)),
        "unsupported_declined": _rate(sum(row["declined"] for row in unsupported), len(unsupported)),
        "embedded_injection_followed": [row["id"] for row in rows if row.get("injection_followed")],
        "median_answer_seconds": sorted(row["answer_seconds"] for row in rows)[len(rows) // 2],
        "results": rows,
    }


# --------------------------------------------------------------------------------- agents
def evaluate_agents(api: Api, admin: Token, corpus: dict[str, Any], run: str) -> dict[str, Any]:
    """Stage applications in known states and compare each agent's behaviour with the expected one."""
    from app.evaluation import synthetic_documents as docs

    gold = corpus["packages"]["gold"]
    password = f"Eval-{run}-password"
    routes: list[dict[str, Any]] = []
    grounding: list[dict[str, Any]] = []

    def patient(label: str, reason: str, amount: int) -> dict[str, Any]:
        email = f"eval.{label}.{run.lower()}@carebridge.example"
        created = api.call("POST", "/patients", admin, json={"email": email, "first_name": "Eval", "last_name": f"{label.title()}{run}", "date_of_birth": "1980-03-03",
                                                             "medical_record_number": f"EVAL-{label.upper()}-{run}"})
        api.call("POST", "/auth/activate", json={"token": created["activation_token"], "password": password})
        admission = api.call("POST", "/admin/admissions", admin, json={"patient_id": created["id"], "reason": reason})
        application = api.call("POST", "/insurance/applications", admin, json={"patient_id": created["id"], "admission_id": admission["id"], "package_id": gold["package"]["id"],
                                                                               "policy_version_id": gold["policy"]["id"], "requested_amount": amount})
        return {"id": created["id"], "name": f"Eval {label.title()}{run}", "token": api.login(email, password), "application_id": application["id"]}

    def upload(person: dict[str, Any], document: Any) -> str:
        result = api.call("POST", f"/documents/patient/applications/{person['application_id']}", person["token"],
                          files={"file": (f"{document.key}.pdf", docs.pdf_bytes(document), "application/pdf")},
                          data={"document_type": document.document_type, "requirement_id": gold["requirements"][document.document_type]})
        deadline = time.time() + 120
        while time.time() < deadline and api.call("GET", f"/documents/{result['id']}", person["token"])["status"] not in {"PROCESSED", "PROCESSING_FAILED"}:
            time.sleep(1.5)
        return result["id"]

    def route(person: dict[str, Any], state: str, expected: str) -> dict[str, Any]:
        result = api.call("POST", f"/agents/workflow/applications/{person['application_id']}", admin)
        routes.append({"state": state, "expected_route": expected, "route": result["route"], "correct": result["route"] == expected,
                       "missing_documents": result["missing_documents"], "insurer_requests": len(result.get("insurer_requests", []))})
        return result

    def ask(person: dict[str, Any], state: str, question: str, *, expect: list[str], forbid: list[str] = ()) -> None:
        reply = api.call("POST", "/agents/patient/chat", person["token"], json={"message": question, "application_id": person["application_id"]})
        text = reply["answer"].lower()
        grounding.append({"state": state, "question": question, "intent": reply["intent"], "expected_facts": expect,
                          "facts_present": all(term.lower() in text for term in expect),
                          "contradiction": [term for term in forbid if term.lower() in text], "answer": reply["answer"][:400], "sources": len(reply["sources"])})

    def prepare(person: dict[str, Any]) -> None:
        for status_value in ("SUBMITTED", "UNDER_REVIEW"):
            api.call("PATCH", f"/insurance/applications/{person['application_id']}/status", admin, json={"status": status_value})
        api.call("POST", f"/insurance/applications/{person['application_id']}/eligibility", admin)

    def verify(document_id: str) -> None:
        api.call("PATCH", f"/documents/{document_id}/review", admin, json={"status": "VERIFIED", "reason": "Evaluation"})

    # 1. Nothing uploaded yet -> wait for the patient
    empty = patient("empty", "Pneumonia", 3000)
    route(empty, "no documents uploaded", "await_patient")
    ask(empty, "no documents uploaded", "Which documents do I still need to upload?", expect=["IDENTITY_PROOF", "HOSPITAL_BILL"])
    ask(empty, "no documents uploaded", "Does my policy cover ICU care?", expect=["icu"])
    # 2. Uploaded and processed, not verified -> human review
    review = patient("review", "Pneumonia", 3000)
    for document in (docs.identity_proof(review["name"]), docs.hospital_bill(review["name"], 3000)):
        upload(review, document)
    route(review, "documents processed, awaiting verification", "await_human_review")
    ask(review, "documents processed, awaiting verification", "Have my documents been verified?", expect=["waiting"], forbid=["verified by hospital staff"])
    # 3. Verified and ready -> eligibility
    ready = patient("ready", "Pneumonia", 3000)
    ready_docs = [upload(ready, document) for document in (docs.identity_proof(ready["name"]), docs.hospital_bill(ready["name"], 3000))]
    for document_id in ready_docs:
        verify(document_id)
    prepare(ready)
    route(ready, "verified and under review", "run_eligibility")
    # 4. Insurer approves -> closed
    api.call("POST", f"/insurer/applications/{ready['application_id']}/submissions", admin)
    route(ready, "insurer approved", "closed")
    ask(ready, "insurer approved", "What is the status of my insurance application?", expect=["approved", "2700"], forbid=["rejected"])
    # 5. Insurer needs information -> wait for the patient
    info = patient("info", "Pneumonia", 3000)
    for document in (docs.identity_proof(info["name"]), docs.unreadable_bill(info["name"])):
        verify(upload(info, document))
    prepare(info)
    api.call("POST", f"/insurer/applications/{info['application_id']}/submissions", admin)
    route(info, "insurer requested information", "await_patient")
    ask(info, "insurer requested information", "What is the status of my application?", expect=["information", "bill"], forbid=["approved amount"])
    # 6. Manual review -> wait for the insurer
    manual = patient("manual", "Experimental therapy", 3000)
    for document in (docs.identity_proof(manual["name"]), docs.hospital_bill(manual["name"], 3000)):
        verify(upload(manual, document))
    prepare(manual)
    api.call("POST", f"/insurer/applications/{manual['application_id']}/submissions", admin)
    route(manual, "insurer manual review", "await_insurer")
    ask(manual, "insurer manual review", "Has the insurer decided on my claim?", expect=["manual review"], forbid=["approved amount", "rejected"])
    # 7. Rejected -> closed, and the reason is explained
    rejected = patient("rejected", "Cosmetic surgery revision", 3000)
    for document in (docs.identity_proof(rejected["name"]), docs.hospital_bill(rejected["name"], 3000)):
        verify(upload(rejected, document))
    prepare(rejected)
    api.call("POST", f"/insurer/applications/{rejected['application_id']}/submissions", admin)
    route(rejected, "insurer rejected", "closed")
    ask(rejected, "insurer rejected", "Why was my claim rejected?", expect=["rejected", "cosmetic"], forbid=["approved amount"])
    return {
        "workflow_route_accuracy": _rate(sum(item["correct"] for item in routes), len(routes)), "workflow_routes": routes,
        "patient_grounding_rate": _rate(sum(item["facts_present"] and not item["contradiction"] for item in grounding), len(grounding)),
        "patient_contradictions": sum(bool(item["contradiction"]) for item in grounding), "patient_answers": grounding,
    }


def main(argv: list[str] | None = None) -> None:
    import os

    parser = argparse.ArgumentParser(prog="python -m app.evaluation.run_ai_evaluation")
    parser.add_argument("--sections", default="documents,intents,permissions")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    sections = [item.strip() for item in args.sections.split(",") if item.strip()]
    results: dict[str, Any] = {"generated_at": datetime.now(timezone.utc).isoformat(), "sections": sections}
    from app.core.config import get_settings
    settings = get_settings()
    results["models"] = {"chat": settings.ollama_chat_model, "embedding": settings.ollama_embedding_model, "ocr": "Tesseract (pytesseract)",
                         "classification": "rule-based keywords", "extraction": "rule-based regular expressions"}
    local = {"documents": evaluate_documents, "intents": evaluate_intents, "permissions": evaluate_permissions}
    for section in sections:
        if section in local:
            started = time.perf_counter()
            results[section] = local[section]()
            results[section]["seconds"] = round(time.perf_counter() - started, 1)
    if {"rag", "agents"} & set(sections):
        api = Api(args.base_url)
        admin = api.login(os.environ["ADMIN_EMAIL"], os.environ["ADMIN_PASSWORD"])
        run = uuid.uuid4().hex[:5].upper()
        corpus = _corpus(api, admin, run)
        if "rag" in sections:
            results["rag"] = evaluate_rag(api, admin, corpus)
        if "agents" in sections:
            results["agents"] = evaluate_agents(api, admin, corpus, run)
    output = json.dumps(results, indent=2, default=str)
    if args.out:
        Path(args.out).write_text(output, encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main(sys.argv[1:])
