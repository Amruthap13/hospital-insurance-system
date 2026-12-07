# Testing

CareBridge is tested in layers. Each layer states what it replaces with test doubles, if anything, so a passing test is not mistaken for evidence it cannot give.

## Test layers

| Layer | Where | Runs against | Test doubles | Count |
|---|---|---|---|---|
| Backend: in-process | `backend/tests/`, default selection | FastAPI `TestClient` and real SQLAlchemy models on in-memory SQLite | None for business logic. Some tests inject faults (an OCR crash, a failing agent node, a malicious tool result) to prove error handling and the agent write guard. | 204 |
| Backend: mocked | `@pytest.mark.mocked` in `test_agent_rag.py` | As above | Ollama chat and pgvector search are replaced. These verify agent logic (scoping, citations, refusal when evidence is missing), **not model quality**. | 4 |
| Backend: live integration | `@pytest.mark.integration` | Real PostgreSQL 16 + pgvector in disposable databases, and real Ollama | None | 15 |
| End-to-end | `@pytest.mark.e2e`, `test_e2e_workflow.py` | The deployed production containers over HTTP (nginx → API → PostgreSQL, worker, Ollama) | None | 5 |
| AI evaluation | `python -m app.evaluation.run_ai_evaluation` | The deployed stack and real models | None | See [AI evaluation](./ai-evaluation.md) |
| Frontend: unit | `frontend/src/**/*.test.tsx` (Vitest, Testing Library) | jsdom | The API client is stubbed | 18 |
| Frontend: browser review | Playwright script [`docs/evidence/phase-10/ui_p10.py`](./evidence/phase-10/ui_p10.py) (run manually; needs Playwright and Edge) | Headless Edge against the production build on the test deployment | None | See the [Phase 10 final report](./phase-10-final-report.md) |
| Static checks | `npx tsc -b`, `npm run build` | TypeScript and the production bundle | — | — |

SQLite does not enforce the PostgreSQL triggers, `SELECT … FOR UPDATE SKIP LOCKED`, pgvector or partial unique indexes. The live integration tests cover those on PostgreSQL:

- the append-only triggers rejecting raw SQL;
- migrations upgrading, downgrading and upgrading again with no drift from the models;
- row locking under concurrent discharges, bills and payments;
- the simulated insurer's flows end to end at the service level;
- vector retrieval and grounded answers with the real models.

`SKIP LOCKED` queue claiming itself is exercised by the deployed worker in the e2e run, not by a dedicated concurrency test.

## Running the tests

Backend, from `backend/`:

```sh
python -m pytest                                   # in-process + mocked (live tests skip themselves)
python -m pytest -m "not integration and not mocked and not e2e"   # real in-process tests only
python -m pytest -m mocked                          # the mocked tests only
```

Live integration needs a PostgreSQL server with pgvector on which the tests may create and drop their own disposable databases, and an Ollama server with both models:

```sh
export AGENT_INTEGRATION_DATABASE_URL=postgresql+psycopg://USER:PASSWORD@localhost:5433/phase7_integration
export OLLAMA_BASE_URL=http://localhost:11434
python -m pytest -m integration -rs
```

Never point these variables at the application database.

End-to-end, against a running deployment with an administrator:

```sh
export E2E_BASE_URL=http://127.0.0.1:8080 E2E_ADMIN_EMAIL=admin@hospital.example E2E_ADMIN_PASSWORD='...'
export E2E_REPORT=e2e_report.json      # optional step-by-step report
python -m pytest -m e2e -v
```

The e2e tests create synthetic records with unique names and leave them in place, because the clinical, insurer and discharge history is append-only. Run them only against a test or demonstration deployment.

Frontend, from `frontend/`:

```sh
npm test
npx tsc -b
npm run build
```

## End-to-end scenarios

`test_e2e_workflow.py` drives the whole business workflow through the public API, as the portals do:

1. **Approved:**
   - admin registers the patient;
   - the patient activates the account;
   - assignment and admission;
   - application;
   - the patient asks the assistant what is missing and uploads documents;
   - the worker runs OCR;
   - admin verifies the documents and runs eligibility and the workflow agent;
   - submission to the simulated insurer: approved;
   - the doctor treats the patient, writes the clinical notes and marks the patient ready;
   - admin bills, records the co-payment and completes the discharge;
   - the patient sees the summary, bill, decision and notifications.
2. **Rejected:** a cosmetic admission is rejected by the insurer, and the discharge requires full self-payment.
3. **Incomplete:**
   - a document is returned for a corrected copy, and the assistant reports it as returned;
   - the insurer asks for additional information because the bill has no readable amount;
   - the patient resubmits, the application is resubmitted, and it is approved.
4. **Exceptional:**
   - an experimental treatment goes to manual review;
   - the administrator authorizes a documented discharge exception;
   - a later manual insurer decision does not alter the permanent discharge record.
5. **Security:**
   - requests without a token, with a forged token and with a revoked token;
   - a patient calling admin, doctor and insurer endpoints;
   - another patient's records;
   - a spoofed upload;
   - four refusal prompts to the assistant;
   - logout and deactivation revoking sessions;
   - account throttling.

## Results

The latest results are in the [Phase 10 final report](./phase-10-final-report.md#test-results).
