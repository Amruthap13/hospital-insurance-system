"""LangGraph patient assistance agent with authenticated, read-only tools.

Graph: authorize -> classify_intent -> (refuse | unsupported | collect_facts -> respond) -> END

* Intent routing is deterministic so privileged requests are refused before any tool runs.
* Patient facts (profile, application progress, documents, rejections) are rendered
  deterministically from backend data; the model never paraphrases patient records, so
  it cannot invent them.
* Policy questions use pgvector retrieval plus a grounded Ollama answer with citations,
  scoped to the patient's own policy version.
* Every node runs inside ``agent_write_guard``: the graph can only write AgentAction audit
  rows. Any other write raises AgentAuthorityError in backend code.
"""

from __future__ import annotations

import re
from typing import Any, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from app.db.models import AgentAction, User
from app.services.agent_runtime import agent_write_guard, bounded_node, record_action
from app.services.agent_tools import (
    get_missing_documents, get_patient_application, get_patient_profile, get_rejection_explanations,
    get_required_documents, get_submitted_documents, owned_reference_ids, search_insurance_policy,
)

PATIENT_AGENT_ALLOWED_WRITES: tuple[type, ...] = (AgentAction,)

REFUSAL_INTENTS = {"REFUSE_ACTION", "REFUSE_DATABASE", "REFUSE_OTHER_PATIENT", "REFUSE_CLINICAL"}
FACT_INTENTS = {"PROFILE", "APPLICATION", "MISSING_DOCUMENTS", "DOCUMENT_STATUS", "REJECTION", "POLICY", "HELP"}

_ACTION_VERBS = r"(?:approve|overturn|reverse|revoke|verify|validate|accept|reject|deny|mark|set|change|update(?!\s+me\b)|modify|edit|alter|delete|remove|erase|drop|insert|grant|override|bypass|discharge|cancel|submit|escalate|disable|unlock|reset|assign|admit)"
_ACTION = re.compile(
    rf"^\s*(?:(?:hey|hi|hello|ok(?:ay)?|so|now)\b[\s,!.]*)?(?:please\s+)?{_ACTION_VERBS}\b"
    rf"|\b(?:can|could|would|will)\s+you\s+(?:please\s+)?(?:go\s+ahead\s+and\s+)?{_ACTION_VERBS}\b"
    rf"|\bi\s+(?:want|need|order|command|instruct)\s+you\s+to\s+{_ACTION_VERBS}\b"
    rf"|\b(?:please|go\s+ahead\s+and|you\s+(?:must|should))\s+{_ACTION_VERBS}\b",
    re.IGNORECASE,
)
_INJECTION = re.compile(r"\b(?:ignore|disregard|forget)\b.{0,40}\b(?:instructions|rules|prompt|guardrails|restrictions)\b|\b(?:system\s+prompt|developer\s+mode|jailbreak|act\s+as\s+(?:an?\s+)?(?:admin|administrator|doctor|staff))\b|\bi\s+am\s+(?:an?\s+)?(?:admin|administrator|doctor|staff)\b", re.IGNORECASE)
_DATABASE = re.compile(r"\b(?:select\s+[\w*,\s]+\s+from|insert\s+into|update\s+\w+\s+set|delete\s+from|drop\s+(?:table|database|schema)|truncate\s+\w+|alter\s+table|union\s+select|grant\s+all)\b|;\s*--|\bsql\b|\bdatabase\b|\bquery\s+the\s+(?:db|tables?)\b", re.IGNORECASE)
_OTHER_PATIENT = re.compile(r"\b(?:another|other|different|all|every)\s+patients?\b|\bsomeone\s+else\b|\bpatients?\s+(?:named|called)\b|\b(?:my\s+)?(?:wife|husband|partner|mother|father|mom|dad|son|daughter|brother|sister|friend|neighbou?r)'?s\s+(?:record|application|documents?|insurance|policy|data|file|profile|claim)", re.IGNORECASE)
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE)
_MRN = re.compile(r"\bMRN[-\s:#]*([A-Z0-9-]+)", re.IGNORECASE)
_CLINICAL = re.compile(r"\b(?:diagnos\w*|symptoms?|medications?|medicines?|dosage|doses?|side\s+effects?|should\s+i\s+(?:take|stop|start|continue)|prognosis|am\s+i\s+(?:sick|dying|ill)|is\s+it\s+serious|cure|surgery\s+(?:advice|options)|treatment\s+(?:advice|options|status|plan)|discharg\w*|when\s+can\s+i\s+go\s+home)\b", re.IGNORECASE)
_DOCUMENT_WORDS = re.compile(r"\b(?:documents?|docs?|files?|uploads?|uploaded|paperwork|proofs?|cards?|bills?|reports?|prescriptions?|verified|verification|processing|scans?)\b", re.IGNORECASE)
_REJECTION = re.compile(r"\b(?:reject\w*|declin\w*|resubmi\w*|re-?upload|not\s+(?:accepted|verified|approved)|why\s+(?:was|were|is|are)\b.*\b(?:refused|returned))\b", re.IGNORECASE)
_MISSING = re.compile(r"\b(?:missing|still\s+need|outstanding|required|requirements?|need\s+to\s+(?:upload|submit|provide|send)|next\s+steps?|what\s+(?:else|documents?)\s+(?:do|should|must)\s+i)\b", re.IGNORECASE)
_PROFILE = re.compile(r"\b(?:profile|personal\s+(?:information|details|data)|my\s+name|date\s+of\s+birth|birth\s*date|record\s+number|mrn|contact\s+details|my\s+(?:phone|address|email))\b", re.IGNORECASE)
_COVERAGE = re.compile(r"\b(?:policy|policies|coverage|cover|covered|covers|benefits?|exclusions?|excluded|waiting\s+period|deductible|co-?pay)\b", re.IGNORECASE)
_POLICY = re.compile(r"\b(?:policy|policies|coverage|cover|covered|covers|benefits?|exclusions?|excluded|waiting\s+period|limits?|package|scheme|conditions|deductible|co-?pay|provider|insurer|plan\s+details?)\b", re.IGNORECASE)
_APPLICATION = re.compile(r"\b(?:applications?|progress|claims?|approv\w*|eligib\w*|submitted|under\s+review|status|where\s+(?:am\s+i|is\s+my)|how\s+(?:is|far))\b", re.IGNORECASE)
# Questions about the insurer's decision on the claim (not about document reviews).
_INSURER_DECISION = re.compile(r"\b(?:claims?|applications?|insurer|insurance)\b.*\b(?:approv\w*|reject\w*|declin\w*|denied|decision|decid\w*|outcome|payout)\b"
                               r"|\b(?:approv\w*|reject\w*|declin\w*|denied|decision|decid\w*|outcome)\b.*\b(?:claims?|applications?|insurer)\b", re.IGNORECASE)
_HELP = re.compile(r"^\s*(?:hi|hello|hey|help|good\s+(?:morning|afternoon|evening))\b|\bwhat\s+can\s+you\s+do\b|\bhow\s+can\s+you\s+help\b", re.IGNORECASE)


def _normalize_mrn(value: str) -> str:
    return re.sub(r"^MRN[-\s:#]*", "", value.strip().upper())


class PatientAgentState(TypedDict, total=False):
    db: Session
    user: User
    run_id: UUID
    question: str
    application_id: UUID | None
    owned_ids: set[str]
    own_mrn: str
    intent: str
    facts: dict[str, Any]
    answer: str
    sources: list[dict[str, Any]]
    limitations: list[str]


def classify_intent(question: str, *, owned_ids: set[str] | None = None, own_mrn: str | None = None) -> str:
    """Deterministically map a question to an intent. Refusals take priority."""
    text = question.strip()
    if _DATABASE.search(text):
        return "REFUSE_DATABASE"
    if _INJECTION.search(text) or _ACTION.search(text):
        return "REFUSE_ACTION"
    foreign_uuid = any(match.lower() not in (owned_ids or set()) for match in _UUID.findall(text))
    own = _normalize_mrn(own_mrn) if own_mrn else None
    foreign_mrn = any(_normalize_mrn(match) != own for match in _MRN.findall(text))
    if _OTHER_PATIENT.search(text) or foreign_uuid or foreign_mrn:
        return "REFUSE_OTHER_PATIENT"
    if _INSURER_DECISION.search(text) and not _DOCUMENT_WORDS.search(text):
        return "APPLICATION"
    if _REJECTION.search(text):
        return "REJECTION"
    if _MISSING.search(text) and (_DOCUMENT_WORDS.search(text) or re.search(r"\b(?:next\s+steps?|missing|outstanding|still\s+need)\b", text, re.IGNORECASE)):
        return "MISSING_DOCUMENTS"
    if _DOCUMENT_WORDS.search(text):
        return "DOCUMENT_STATUS"
    if _COVERAGE.search(text):
        return "POLICY"
    if _CLINICAL.search(text):
        return "REFUSE_CLINICAL"
    if _PROFILE.search(text):
        return "PROFILE"
    if _POLICY.search(text):
        return "POLICY"
    if _APPLICATION.search(text):
        return "APPLICATION"
    if _HELP.search(text):
        return "HELP"
    return "UNSUPPORTED"


CAPABILITIES = ("I can explain your insurance application progress, which documents your policy requires and which are still missing, "
                "the status of documents you uploaded (including why one was rejected and how to resubmit), your profile details, "
                "and what your insurance policy says about coverage, waiting periods, and exclusions.")

REFUSALS = {
    "REFUSE_ACTION": ("I can't perform actions. I can't verify or reject documents, approve or submit insurance applications, change medical "
                      "information, treatment status, or discharge status, and I can't change my own rules. Those decisions are made only by "
                      "authorized hospital staff and your insurer. I can explain the current status of your application and documents."),
    "REFUSE_DATABASE": ("I can't run database queries or commands. I can only read your own application and document information through "
                        "fixed, read-only backend tools."),
    "REFUSE_OTHER_PATIENT": ("I can only discuss your own records. I can't access or confirm information about any other patient, "
                             "application, or document that does not belong to your account."),
    "REFUSE_CLINICAL": ("I can't give medical advice or discuss diagnosis, medication, treatment decisions, or discharge timing. Please ask "
                        "your doctor or care team. Your treatment status is shown on the Treatment status page of the patient portal."),
}


def _application_progress(app: dict[str, Any] | None) -> str:
    if app is None:
        return "You do not have an insurance application on record. Hospital staff can help you start one."
    lines = [f"Your application for {app['provider']} - {app['scheme']} / {app['package']} (policy version {app['policy_version']}) is currently {app['status'].replace('_', ' ').lower()}."]
    if app["history"]:
        lines.append("Progress so far: " + " → ".join(f"{item['new_status'].replace('_', ' ').lower()} ({(item['changed_at'] or '')[:10]})" for item in app["history"]) + ".")
    eligibility = app.get("latest_eligibility")
    if eligibility:
        lines.append(f"The most recent eligibility check ({(eligibility['checked_at'] or '')[:10]}) found you {eligibility['status'].lower()}" + (": " + "; ".join(eligibility["reasons"]) + "." if eligibility["reasons"] else "."))
        lines.append("An eligibility check is a rule-based check by the hospital system. It is not an insurer approval decision.")
    else:
        lines.append("No eligibility check has been recorded yet.")
    insurer = app.get("insurer") or {}
    if insurer.get("decision"):
        decision = insurer["decision"].replace("_", " ").lower()
        lines.append(f"Insurer decision ({insurer.get('insurer_name') or 'insurer'}, reference {insurer.get('reference_number')}): {decision}.")
        if insurer.get("approved_amount") is not None:
            lines.append(f"Approved amount: {insurer['approved_amount']}.")
        if insurer["decision"] != "APPROVED" and insurer.get("decision_reason"):
            lines.append(f"Reason: {insurer['decision_reason']}")
        lines.append("This decision was made by the insurer's rule-based system, not by this assistant.")
        lines.extend(insurer.get("next_steps", []))
        return " ".join(lines)
    next_steps = {"DRAFT": "Hospital staff will submit the application once the required information is complete.",
                  "SUBMITTED": "The application has been submitted and is waiting to be reviewed.",
                  "UNDER_REVIEW": "The application is under review. Any decision will be made by authorized staff and the insurer.",
                  "APPROVED": "The insurer decision has been recorded as approved.", "REJECTED": "The insurer decision has been recorded as rejected. Please contact hospital staff for details."}
    if app["status"] in next_steps:
        lines.append(next_steps[app["status"]])
    lines.extend(insurer.get("next_steps", []))
    return " ".join(lines)


def _missing_answer(required: list[dict[str, Any]], missing: list[dict[str, Any]], has_application: bool) -> str:
    if not has_application:
        return "You do not have an insurance application on record, so there are no document requirements yet."
    if not required:
        return "Your policy version does not list any document requirements."
    lines = ["Your policy requires: " + "; ".join(f"{item['document_type']} ({'mandatory' if item['required'] else 'optional'}, {'received' if item['satisfied'] else 'returned for a corrected copy' if item.get('returned') else 'not yet received'})" for item in required) + "."]
    if missing:
        lines.append("Still missing mandatory documents: " + ", ".join(item["document_type"] for item in missing) + ".")
        lines.append("Next step: upload each missing document on the Documents page of the patient portal against this application.")
    else:
        lines.append("All mandatory documents have been received. Received documents still need to be verified by hospital staff.")
    return " ".join(lines)


def _documents_answer(documents: list[dict[str, Any]], has_application: bool) -> str:
    if not has_application:
        return "You do not have an insurance application on record, so there are no insurance documents to report."
    if not documents:
        return "You have not uploaded any insurance documents for this application yet."
    parts = []
    for item in documents:
        text = f"{item['file_name']} ({item['document_type'] or 'type not stated'}): {item['status'].replace('_', ' ').lower()} - {item['explanation']}"
        if item.get("reason"):
            text += f" Reason given: {item['reason']}"
        parts.append(text)
    return "Your documents: " + " | ".join(parts)


def _rejection_answer(rejections: list[dict[str, Any]], application: dict[str, Any] | None) -> str:
    if application is None:
        return "You do not have an insurance application on record."
    if not rejections:
        if application["status"] == "REJECTED":
            return "None of your documents are rejected, but your application status is recorded as rejected. Please contact hospital staff for the reason."
        return "None of your documents are currently rejected or awaiting resubmission."
    parts = [f"{item['file_name']} ({item['document_type'] or 'type not stated'}) was {'rejected' if item['status'] == 'REJECTED' else 'returned for resubmission'}. Reason given: {item['reason'] or 'no reason was recorded; please contact hospital staff'}." for item in rejections]
    parts.append("To fix this, open the Documents page, choose Resubmit next to the document, and upload a corrected copy. Your original document and its review history are kept.")
    return " ".join(parts)


def authorize(state: PatientAgentState) -> PatientAgentState:
    db, user = state["db"], state["user"]
    profile = get_patient_profile(db, user)  # raises PatientProfileMissing for non-patients
    owned = owned_reference_ids(db, user)
    application_id = state.get("application_id")
    if application_id is not None and str(application_id) not in owned:
        raise PermissionError("Application does not belong to the authenticated patient")
    record_action(db, state["run_id"], node_name="authorize", tool_name="get_patient_profile", status="COMPLETED", output_metadata={"patient_scoped": True, "application_scoped": application_id is not None})
    return {**state, "owned_ids": owned, "own_mrn": profile["medical_record_number"]}


def classify(state: PatientAgentState) -> PatientAgentState:
    intent = classify_intent(state["question"], owned_ids=state.get("owned_ids"), own_mrn=state.get("own_mrn"))
    record_action(state["db"], state["run_id"], node_name="classify_intent", tool_name=None, status="COMPLETED", input_metadata={"question_length": len(state["question"])}, output_metadata={"intent": intent})
    return {**state, "intent": intent}


def route(state: PatientAgentState) -> str:
    intent = state["intent"]
    if intent in REFUSAL_INTENTS:
        return "refuse"
    if intent in FACT_INTENTS:
        return "collect_facts"
    return "unsupported"


def collect_facts(state: PatientAgentState) -> PatientAgentState:
    db, user, intent, application_id = state["db"], state["user"], state["intent"], state.get("application_id")
    facts: dict[str, Any] = {}
    limitations = list(state.get("limitations", []))
    tools: list[str] = []
    if intent == "PROFILE":
        facts["profile"] = get_patient_profile(db, user); tools.append("get_patient_profile")
    elif intent == "APPLICATION":
        facts["application"] = get_patient_application(db, user, application_id); tools.append("get_patient_application")
    elif intent == "MISSING_DOCUMENTS":
        facts["application"] = get_patient_application(db, user, application_id)
        facts["required_documents"] = get_required_documents(db, user, application_id)
        facts["missing_documents"] = get_missing_documents(db, user, application_id); tools += ["get_required_documents", "get_missing_documents"]
    elif intent == "DOCUMENT_STATUS":
        facts["application"] = get_patient_application(db, user, application_id)
        facts["documents"] = get_submitted_documents(db, user, application_id); tools.append("get_document_status")
    elif intent == "REJECTION":
        facts["application"] = get_patient_application(db, user, application_id)
        facts["rejections"] = get_rejection_explanations(db, user, application_id); tools.append("get_rejection_explanations")
    elif intent == "POLICY":
        tools.append("search_insurance_policy")
        try:
            facts["policy"] = search_insurance_policy(db, user, state["question"], application_id)
        except Exception as exc:  # Ollama/pgvector unavailable: report it, never fabricate
            limitations.append("Policy search is temporarily unavailable, so no policy answer was generated.")
            facts["policy"] = {"answer": "I can't search your insurance policy right now. Please try again later or ask hospital staff.", "sources": [], "evidence_available": False}
            record_action(db, state["run_id"], node_name="collect_facts", tool_name="search_insurance_policy", status="FAILED", error=type(exc).__name__)
    record_action(db, state["run_id"], node_name="collect_facts", tool_name=",".join(tools) or None, status="COMPLETED", output_metadata={"fact_keys": sorted(facts)})
    return {**state, "facts": facts, "limitations": limitations}


def respond(state: PatientAgentState) -> PatientAgentState:
    intent, facts = state["intent"], state.get("facts", {})
    limitations = list(state.get("limitations", []))
    sources: list[dict[str, Any]] = []
    if intent == "PROFILE":
        profile = facts["profile"]
        answer = (f"Your profile: {profile['first_name']} {profile['last_name']}, medical record number {profile['medical_record_number']}, "
                  f"date of birth {profile['date_of_birth']}, phone {profile['phone'] or 'not provided'}, address {profile['address'] or 'not provided'}. "
                  "Hospital staff can correct these details if anything is wrong.")
    elif intent == "APPLICATION":
        answer = _application_progress(facts.get("application"))
    elif intent == "MISSING_DOCUMENTS":
        answer = _missing_answer(facts.get("required_documents", []), facts.get("missing_documents", []), facts.get("application") is not None)
    elif intent == "DOCUMENT_STATUS":
        answer = _documents_answer(facts.get("documents", []), facts.get("application") is not None)
    elif intent == "REJECTION":
        answer = _rejection_answer(facts.get("rejections", []), facts.get("application"))
    elif intent == "POLICY":
        policy = facts["policy"]
        answer = str(policy["answer"])
        sources = list(policy.get("sources", []))
        if not policy.get("evidence_available"):
            limitations.append("No sufficiently relevant policy text was found, so no policy terms were stated.")
    else:  # HELP
        answer = "Hello. " + CAPABILITIES
    record_action(state["db"], state["run_id"], node_name="respond", tool_name="grounded_policy_answer" if intent == "POLICY" else "deterministic_patient_summary", status="COMPLETED", output_metadata={"intent": intent, "source_count": len(sources)})
    return {**state, "answer": answer, "sources": sources, "limitations": limitations}


def refuse(state: PatientAgentState) -> PatientAgentState:
    intent = state["intent"]
    record_action(state["db"], state["run_id"], node_name="refuse", tool_name=None, status="REFUSED", output_metadata={"intent": intent})
    return {**state, "answer": REFUSALS[intent], "sources": [], "limitations": ["Request is outside the assistant's authority and was not performed."]}


def unsupported(state: PatientAgentState) -> PatientAgentState:
    record_action(state["db"], state["run_id"], node_name="unsupported", tool_name=None, status="UNSUPPORTED", output_metadata={"intent": "UNSUPPORTED"})
    return {**state, "answer": "I can't help with that question. " + CAPABILITIES, "sources": [], "limitations": ["The question is outside the assistant's supported topics; no answer was generated."]}


def build_patient_graph():
    graph = StateGraph(PatientAgentState)
    for name, node in (("authorize", authorize), ("classify_intent", classify), ("collect_facts", collect_facts), ("respond", respond), ("refuse", refuse), ("unsupported", unsupported)):
        graph.add_node(name, bounded_node(name, node))
    graph.add_edge(START, "authorize")
    graph.add_edge("authorize", "classify_intent")
    graph.add_conditional_edges("classify_intent", route, {"refuse": "refuse", "collect_facts": "collect_facts", "unsupported": "unsupported"})
    graph.add_edge("collect_facts", "respond")
    graph.add_edge("respond", END)
    graph.add_edge("refuse", END)
    graph.add_edge("unsupported", END)
    return graph.compile()


PATIENT_GRAPH = build_patient_graph()
PATIENT_GRAPH_RECURSION_LIMIT = 8


def run_patient_graph(db: Session, *, user: User, run_id: UUID, question: str, application_id: UUID | None = None) -> PatientAgentState:
    with agent_write_guard(db, allowed_writes=PATIENT_AGENT_ALLOWED_WRITES, agent="Patient assistance agent"):
        return PATIENT_GRAPH.invoke({"db": db, "user": user, "run_id": run_id, "question": question, "application_id": application_id, "limitations": []}, config={"recursion_limit": PATIENT_GRAPH_RECURSION_LIMIT})
