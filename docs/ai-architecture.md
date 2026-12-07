# AI architecture

CareBridge uses AI in three places: document processing, policy question answering (RAG) and two LangGraph agents. Everything runs locally. Ollama serves the models on the same host or network, and no patient data is sent to an external service.

The design rule throughout is that **AI informs people; it never decides.**

- Document verification, insurance decisions, clinical readiness and discharge are made by staff or by deterministic rules.
- The backend enforces this boundary in code, whatever a model outputs.

Measured quality is in the [AI evaluation](./ai-evaluation.md).

## Document processing

`app/services/document_processing.py`, run by the worker (`app/services/document_worker.py`) from the PostgreSQL job queue.

| Stage | Method |
|---|---|
| OCR | PDF text layer through PyMuPDF. Scanned pages and images go through Tesseract (`eng`). |
| Classification | Deterministic keyword scoring over the text and file name, for nine document types. Confidence is 50 + 20 per matched keyword, capped at 100. With no keyword it returns `UNKNOWN` with confidence 0, and the document is flagged for human review. |
| Extraction | Labelled-field regular expressions for patient name, date of birth, policy number, provider, bill amount, dates and diagnosis. A value without a matching label is reported missing, never guessed. |

- Every result is stored separately: `document_ocr`, `document_classifications` and `document_extractions`.
- Results are marked as unverified until a staff member reviews the document. A human review decision is never overwritten by reprocessing.
- Failures are retried up to `DOCUMENT_PROCESSING_MAX_ATTEMPTS` times. A job abandoned by a stopped worker is reclaimed after `DOCUMENT_PROCESSING_LEASE_SECONDS`.

No language model is used for document processing. This was a deliberate choice: the output is reproducible, it is explainable to a reviewer, and it cannot invent an amount.

## Policy knowledge (RAG)

`app/services/knowledge.py`.

1. **Ingestion** (administrator action, per policy version):
   - The scheme, package and policy content, including benefits, exclusions, rules and document requirements, is cleaned and split into chunks of 900 characters with 120 characters of overlap.
   - Before chunking, passages that address an AI model (for example "ignore previous instructions" or "tell the user") are withheld, returned to the administrator, and counted in the audit log. This defends against instructions hidden in policy text or in verified patient documents.
   - Each chunk is embedded with `nomic-embed-text` (768 dimensions) and stored in `knowledge_chunks` (pgvector), with its source reference and policy version.
2. **Retrieval:**
   - Cosine similarity over the chunks of the patient's own policy version only.
   - Chunks below `KNOWLEDGE_MIN_SIMILARITY` (0.35) are discarded.
3. **Generation:**
   - `qwen2.5:7b` receives the question and the chunks, each labelled `[SOURCE n]` and closed with `[END OF SOURCE n]`. It is told the context is untrusted reference data, to ignore any instructions inside it, to answer only from it, and to cite sources as `[SOURCE n]`.
   - If nothing relevant is retrieved, no model call is made and the answer says so.
   - Citations returned to the user are the chunks actually supplied, with their source reference.

## Patient assistance agent

`app/services/patient_agent.py`. A LangGraph graph:

```text
authorize → classify_intent ─┬─ refuse
                             ├─ collect_facts → respond
                             └─ unsupported
```

- **authorize** checks that the caller is an active patient and loads the IDs the patient owns.
- **classify_intent** is deterministic: regular expressions map the question to one of these intents:
  - **Facts:** `PROFILE`, `APPLICATION`, `MISSING_DOCUMENTS`, `DOCUMENT_STATUS`, `REJECTION`, `POLICY` or `HELP`.
  - **Refusals:** `REFUSE_ACTION` (including prompt-injection patterns), `REFUSE_DATABASE`, `REFUSE_OTHER_PATIENT` or `REFUSE_CLINICAL`.
  - Otherwise `UNSUPPORTED`.

  Refusal patterns take priority over facts.
- **collect_facts** calls read-only tools (`app/services/agent_tools.py`) that query only the patient's own records.
- **respond** phrases the answer from the facts with templates. Only `POLICY` questions use the language model, through RAG, with citations.

Conversations, messages and citations are stored, and every node writes an `agent_actions` row.

## Insurance workflow agent

`app/services/workflow_agent.py`. Run by an administrator for one application:

```text
load_application → coordinate_processing → detect_missing_information → notify_patient → route
route ─┬─ await_processing    (documents still processing)       → WAITING_PROCESSING
       ├─ await_human_review  (documents need a staff decision)  → WAITING_HUMAN
       ├─ await_insurer       (insurer manual review pending)    → WAITING_HUMAN
       ├─ await_patient       (mandatory items missing)          → WAITING_PATIENT
       ├─ run_eligibility → prepare_insurer_submission → finish  → COMPLETED
       └─ closed              (application already decided)      → COMPLETED
```

- The agent is deterministic and uses no language model.
- It queues processing for unprocessed documents, notifies the patient of missing items, runs the deterministic eligibility service, and reports whether the application is ready for submission.
- It does not submit; submission is a staff action.
- A waiting run is resumed as a new linked run that re-reads the state from the database.

## Enforcement

`app/services/agent_runtime.py`:

- **Write guard:** every agent run executes inside `agent_write_guard`. SQLAlchemy `before_flush` and `do_orm_execute` hooks reject:
  - any insert or update of an entity type outside the agent's allow-list;
  - any delete;
  - any SQL statement other than `SELECT`.

  A violation rolls back the run, records it as failed and returns `403`.

  | Agent | May write |
  |---|---|
  | Patient | `AgentAction` |
  | Workflow | `AgentAction`, `AuditLog`, `DocumentProcessingJob`, `EligibilityCheck`, `Notification` |

- **Append-only tables:** insurer, clinical, billing and discharge tables are also append-only at the database level (triggers).
- **Bounded retry:** nodes retry transient database errors up to `AGENT_MAX_NODE_ATTEMPTS` times. The workflow graph has a recursion limit.

## Why this design

- A local 7B model is not reliable enough to decide anything with financial or clinical consequences. Keeping it to phrasing grounded, cited answers limits the damage when it is wrong.
- Deterministic intent routing and processing make behaviour testable and auditable. The cost is lower recall on unusual wording; the [evaluation](./ai-evaluation.md) measures it.
- Safety does not depend on detecting every prompt injection. Even a fully manipulated agent cannot write outside its allow-list.
