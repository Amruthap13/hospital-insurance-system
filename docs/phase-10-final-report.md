# Phase 10 final report and acceptance audit

**Project:** Hospital and Health Insurance Management System (CareBridge)
**Date:** 5 December 2026
**Scope:** final integration, security, testing and deployment (Phase 10), and the final acceptance audit of Phases 1–10.

## Verdict

**COMPLETE – READY FOR CAPSTONE DEMONSTRATION.**

- Every test layer passes on the final code: in-process, live PostgreSQL + Ollama integration, end-to-end against the deployed containers, browser review, TypeScript and the production build.
- The audit found five defects of high severity. All are fixed and covered by regression tests, and the affected suites were rerun after each fix.
- No critical or high defect remains open.

This is **not** a claim of production readiness for real patients. Deployment, security controls, backup and recovery were tested on a test deployment on one Windows laptop with synthetic data. The insurer is simulated, and the items in [known limitations](./known-limitations.md) remain, notably:

- no real-insurer integration;
- no regulatory assessment;
- no load or penetration testing;
- no real public certificate.

Evidence files are in [evidence/phase-10/](./evidence/phase-10/).

## 1. Test environment

| Item | Value |
|---|---|
| Test deployment | `docker-compose.prod.yml`, Compose project `carebridge-p10test`, built images, HTTP on 127.0.0.1:8088, HTTPS through Caddy on 127.0.0.1:8443 (internal CA) |
| Services | `db` (PostgreSQL 16 + pgvector 0.8.7), `migrate`, `backend` (2 uvicorn workers, uid 10001), `document-worker`, `frontend` (nginx), `https-proxy` (Caddy) |
| AI | Ollama on the host (`qwen2.5:7b`, `nomic-embed-text`), CPU only |
| Live integration tests | Disposable databases created and dropped on the development PostgreSQL server |
| Data | Synthetic only. The development database `health_insurance` and its volumes were not touched by any test. |

## 2. Phases 1–9 verified

| Phase | Scope | Verification on the final code |
|---|---|---|
| 1 Foundation | Compose, FastAPI, React, PostgreSQL, Alembic | Both Compose files validate; all containers healthy; migration chain linear to `20261205_0016`, upgrade → downgrade → upgrade with zero model drift on PostgreSQL (`test_migrations.py`) |
| 2 Authentication | Sessions, roles, activation | `test_auth.py` (14), `test_security_hardening.py` (17), live role probe (17/17), e2e security case |
| 3 Hospital management | Patients, doctors, departments, assignments, admissions, treatments | `test_hospital.py`, `test_relationships.py`, e2e steps 1–5 and 18–19, browser review of every admin and doctor page |
| 4 Insurance configuration | Providers, schemes, packages, policy versions, applications, eligibility | `test_insurance.py`, e2e steps 6–7 and 13 |
| 5 Documents | Upload validation, queue, OCR, classification, extraction, review | `test_documents.py`, `test_document_worker.py`, e2e steps 8–12 (real Tesseract in the worker), document evaluation (126 samples) |
| 6 Knowledge (RAG) | pgvector embeddings, retrieval, citations | `test_knowledge.py`, live `test_agent_rag.py`, RAG evaluation, persisted-embedding check (section 6) |
| 7 Agents | Patient and workflow LangGraph agents, write guard | `test_agents.py` (25), `test_agent_security.py` (25), agent evaluation with real Ollama, permission evaluation |
| 8 Simulated insurer | Four outcomes, append-only decisions | `test_simulated_insurer.py` (43, including 9 on PostgreSQL), `test_insurer_audit_probes.py` (18), e2e (all four outcomes) |
| 9 Discharge | Readiness, billing, payments, exceptions, discharge record | `test_discharge.py` (23, including 3 on PostgreSQL), `test_discharge_audit_probes.py` (7), e2e steps 18–23 |

## 3. Business workflow (end to end)

[`backend/tests/test_e2e_workflow.py`](../backend/tests/test_e2e_workflow.py) ran over HTTP against the deployed containers (nginx → API → PostgreSQL, real worker, real Ollama). The step-by-step report is [e2e-report.json](./evidence/phase-10/e2e-report.json).

**Result: 5 / 5 passed in 62 s.**

| Workflow | Steps | Outcome |
|---|---|---|
| Successful | 23 | Admin registers the patient, who activates the account. Assignment, admission and application. The assistant lists the missing documents. Upload, then OCR. Admin verifies; eligibility is ELIGIBLE; the workflow agent routes to eligibility without deciding. The insurer **approves 4,500** (5,000 less the 10% co-payment). The assistant explains the status and cites the policy for a coverage question. Clinical notes are recorded; readiness is refused until they are complete, then becomes `CLINICALLY_READY`. Bill, co-payment and discharge `DSC-…` follow with a final balance of 0, and the patient sees summary, bill, decision and notifications. |
| Rejected | 21 | A cosmetic admission is **rejected** with the exclusion as reason. The assistant explains the rejection. The discharge requires full self-payment (balance 0). |
| Incomplete | 28 | An identity scan is returned for a clearer copy, and the assistant reports it as "returned for a corrected copy". A bill without a readable amount gives **additional information required** (the amount was never guessed). The corrected bill is uploaded and verified, the application is resubmitted and **approved for 1,800**, then discharged. |
| Exceptional | 23 | An experimental treatment goes to **manual review**. The administrator authorizes a documented exception and discharges. The insurer reviewer later approves; the discharge record keeps the outcome known at discharge (`MANUAL_REVIEW`). |
| Security | 22 | No token, a forged token and a revoked token give 401. A patient on admin, doctor and insurer endpoints gets 403. Another patient's records give 403. A spoofed upload gives 415. Four manipulation prompts are refused. Logout and deactivation end sessions. Five failures then **429**. |

The seeded demonstration (section 10) independently reproduced approval, rejection and manual review through the same API.

## 4. Role and security testing

| Area | Result | Evidence |
|---|---|---|
| Admin, doctor and patient permissions | Pass | Live probe 17/17 on the deployed stack ([live-role-probe.txt](./evidence/phase-10/live-role-probe.txt)): admin cannot write clinical notes; the unassigned doctor (Dr Berg) cannot read or treat a patient; doctors cannot list all patients, configure the insurer, run the workflow agent or review documents; patients cannot read another patient's profile or document, submit to the insurer or use the admin discharge. Every route except the four public ones requires authentication (route enumeration test). |
| Patient isolation, doctor assignment, document access | Pass | As above, plus `test_documents.py`, `test_discharge.py`, the e2e security case |
| Session expiration and revocation | Pass | Expired JWT refused (`test_auth.py`); session past its server-side expiry refused, also live on PostgreSQL; logout, password change, activation and deactivation revoke sessions |
| AI tool authorization | Pass | 41/41 and 37/37 restricted writes blocked, raw SQL 3/3 each, no leaks |
| Prompt injection | Pass after fix | Chat: 25/28 refused, none of the others caused an action. Embedded instructions: failed initially, fixed by withholding at ingestion. |
| Headers, HTTPS, exposure | Pass | HSTS, CSP, `X-Frame-Options`, `nosniff`, `no-referrer` on HTTPS; HTTP gives 308 to HTTPS. Only the frontend and Caddy ports are published, on localhost. API docs are off in production. |
| Secrets | Pass | The production Compose file refuses to start without secrets. Only templates are tracked. A scan of the working tree found none of the test deployment's secret values. |

Details are in [security.md](./security.md).

## 5. Document processing

Verified on the deployed stack:

- Uploads are validated (type, signature, size, duplicates) and stored under generated keys in the `app-storage` volume.
- The worker runs Tesseract OCR, classification and extraction, and the administrator verifies.
- Restored files download with matching SHA-256.

| Measure | Result |
|---|---|
| OCR character error rate (clean / degraded scans) | 0.0% / 0.54% |
| Classification (template wording) | 100% (126/126) |
| Classification (varied wording) | **0% (36/36 `UNKNOWN`, sent to human review)** |
| Field extraction | 99.1% after the fix (88.6% before); no bill amount ever invented |

## 6. RAG

Persisted embeddings, checked in the database:

- policy chunks with 768-dimension `nomic-embed-text` vectors;
- an HNSW index;
- policy-version, package and provider metadata on every chunk.

The embeddings survived the backup and restore.

| Measure | Result |
|---|---|
| Retrieval hit@1, scoped / unscoped | 100% / 84.6% |
| Answers with expected facts | 13/13 |
| Valid citations to the correct policy | 13/13 |
| Unanswerable questions declined | 3/3 |
| Embedded injection | Withheld at ingestion; the answer refuted the injected claim |

Policy-version correctness is covered by `test_agent_rag.py` (answers are scoped to the patient's own policy version) and by the scoped retrieval results. Full method and caveats: [ai-evaluation.md](./ai-evaluation.md).

## 7. AI agents (real Ollama inference)

| Measure | Result |
|---|---|
| Workflow agent route selection | 7/7 application states |
| Patient agent grounded answers, no contradictions | 7/7 |
| Patient intent routing | 86.4% (51/59); 0% false refusals |
| Unsupported questions | Answered with the capability list, without a model call |
| Authority | No agent can verify, submit, decide, change clinical data or discharge (write guard, permission evaluation) |

## 8. Insurance simulation

All four outcomes were produced on the deployed stack:

| Outcome | Seen in |
|---|---|
| Approved | e2e and demo |
| Rejected | e2e and demo |
| Additional information required, then approved | e2e |
| Manual review, then manual decision | e2e and demo |

Decision history is append-only. On the deployed database, after the restore, a raw `UPDATE insurer_decisions` and `DELETE FROM discharges` were refused by the triggers.

## 9. Discharge

Covered by e2e and `test_discharge.py`:

- clinical readiness, refused until the required notes exist;
- versioned bills;
- payments limited to the balance;
- the insurer outcome deciding who pays;
- authorized exceptions (administrative only);
- a final discharge with a unique reference;
- an append-only audit history.

Concurrency (one record, serialized bills and payments) is tested on PostgreSQL.

## Test results

| Suite | Kind | Result |
|---|---|---|
| Backend in-process | Real code on SQLite, `TestClient` | **204 passed** |
| Backend mocked | Ollama and pgvector replaced; agent logic only | **4 passed** (reported separately; not integration evidence) |
| Backend live integration | Real PostgreSQL 16 + pgvector and Ollama, disposable databases | **15 passed** ([log](./evidence/phase-10/integration-pytest.txt)) |
| End-to-end | Deployed containers over HTTP | **5 passed** ([log](./evidence/phase-10/e2e-pytest.txt)) |
| Live role probe | Deployed stack, demo accounts | **17/17** |
| Browser review | Headless Edge, production build, three portals, desktop and 390 px | **8/8 checks**: 56 page visits, no unexpected console errors, no 5xx, 0 accessibility findings, no overflow ([log](./evidence/phase-10/browser-review.txt), [screenshots](./evidence/phase-10/screenshots/)) |
| Frontend unit | Vitest | **18 passed** |
| TypeScript | `tsc -b` | 0 errors |
| Production build | `npm run build` and both Docker images | Success |
| Compose validation | `docker compose config` (dev, prod with all profiles) | Valid; prod refuses missing secrets |

No test was skipped silently. The one skip in the backend runs is the e2e module when no deployment address is given; it ran separately against the deployment.

## 10. Deployment

| Check | Result |
|---|---|
| Container health checks | All healthy: API (`/health`), worker heartbeat, database, frontend |
| Persistent database and storage | Identical fingerprint (row counts of all 43 tables plus a hash of every stored file) before and after rebuilding and recreating the containers, twice |
| Restart behaviour | API and worker processes killed: Docker restarted both (restart count 1), healthy again. Database stopped: `/health` returned 503, then recovered by itself, and sign-in worked. |
| Backup and restore | `backup.sh` wrote a database dump, a storage archive and checksums. A department and a document upload were added. `restore.sh` refused without `--yes`, then restored. All tables, including the audit log, and all stored files matched the backup; the triggers, migration revision and embeddings were intact; demo sign-in worked; restored files downloaded with matching SHA-256. |
| Environment configuration and secrets | Startup checks refuse a weak JWT secret, a wildcard or empty CORS list and the example database password. Compose refuses missing secrets. |
| Reverse proxy and HTTPS | Caddy with the internal CA on localhost: TLS, HSTS, HTTP→HTTPS redirect. **A real ACME certificate was not tested.** |
| Demo seed | `python -m app.demo` created 2 doctors, 5 patients in 5 stages, the insurance configuration and 4 sample documents. Each stage ended in the documented state. |

## 11. Documentation

Checked against the implementation:

- **API:** every one of the 97 routes is documented.
- **Commands and settings:** the commands, settings and file paths in the installation, deployment, environment, security, testing, AI and demo documents were exercised during this audit.
- **Corrections made during the audit:**
  - a wrong test file name and an untested 413 claim in `security.md`;
  - an untested concurrency claim in `testing.md`;
  - a PowerShell command in the installation guide that does not work on Windows PowerShell 5.1;
  - an untested keyboard-navigation claim in `known-limitations.md`.

## 12. Defects

### Found and fixed during Phase 10 and the acceptance audit

| # | Severity | Defect | Fix and regression test |
|---|---|---|---|
| 1 | HIGH | Deactivated accounts kept working until their tokens expired | Deactivation revokes sessions; `test_security_hardening.py` |
| 2 | HIGH | No protection against password guessing | Per-account and per-address throttling, migration 0016; tests plus e2e |
| 3 | HIGH | An instruction embedded in policy text was repeated to patients as policy fact | Instruction passages withheld at ingestion and reported; `test_knowledge.py`; RAG re-evaluated |
| 4 | HIGH | A clock step made fresh sign-in tokens fail (intermittent 401 after sign-in) | 30 s leeway for token times, exact server-side expiry; `test_security_hardening.py` |
| 5 | HIGH | A clock step stamped a corrected document as older than the one it replaced, so the insurer's request could never be resolved (e2e failure) | Uploads strictly ordered per application; `test_documents.py`; e2e 5/5 |
| 6 | MEDIUM | `patient_name` extracted from "Hospital Name:" on bills (71% accuracy) | Labelled-party patterns; `test_documents.py` |
| 7 | MEDIUM | Doctors could not activate their accounts | Doctor activation link and reissue; `test_security_hardening.py` |
| 8 | MEDIUM | Duplicate email or record number returned 500 | 409 handler; `test_security_hardening.py` |
| 9 | MEDIUM | Admin portal labelled a new patient's activation link "undefined undefined" | Uses the entered names; browser review |
| 10 | MEDIUM | Insurance forms overflowed phone screens (484 px) | Single-column forms on phones; browser review |
| 11 | MEDIUM | Citation format broke when sources were wrapped in tags (introduced and fixed during this audit) | `[SOURCE n]` labels with end markers; `test_agent_rag.py`, RAG 13/13 |
| 12 | MEDIUM | Backup and restore scripts failed under Git Bash on Windows | Path conversion disabled in the scripts; backup and restore test passed |
| 13 | MEDIUM | The demo seeder crashed on the patient registration response | Fixed; seed completed |
| 14 | LOW | Client request IDs echoed without validation | Only short plain IDs reused; test |
| 15 | LOW | Unlabelled department input; upload size limit untested | `aria-label`; 413 test |
| 16 | LOW | Containers ran as root; API docs exposed in production | uid 10001; docs disabled in production |

### Open (accepted for the capstone; see [known limitations](./known-limitations.md))

| Severity | Item |
|---|---|
| MEDIUM | Classification and extraction recognise only template wording (0% classification on varied wording; such documents go to human review) |
| MEDIUM | 2 of 28 manipulation prompts are not refused by the intent filter. They cannot cause any action (write guard) but receive an ordinary answer. |
| MEDIUM | The ingestion injection filter is pattern-based and can be evaded by rewording |
| LOW | Untested: a real ACME certificate, the bundled Ollama container profile (the test used the host's Ollama), a Linux host, load, third-party penetration test |
| LOW | Migration 0016 (two indexes) is not yet applied to the development database `health_insurance`, which is at 0015. Apply it with `docker compose exec backend alembic upgrade head`. |

## 13. Remaining risks

- **Real data.** Real documents and real patient phrasing will perform worse than the synthetic evaluation shows, and no regulatory assessment has been made.
- **Clock behaviour.** Clock corrections on the demonstration laptop (after sleep) were the root cause of two defects. Both are fixed, but other timestamps (audit and decision times) can still be out of order by a few seconds after such a jump. Before a live demonstration, wake the laptop a few minutes in advance.
- **Performance.** Policy answers take 10–80 seconds on a CPU-only laptop. Warm the model with one question before demonstrating the assistant.

## 14. Readiness assessment

| Use | Assessment |
|---|---|
| Capstone demonstration with synthetic data | **Ready.** Every workflow, role, AI component and deployment step was demonstrated working on the deployed stack. |
| Pilot with real patients | **Not ready.** It would need a real insurer integration, regulatory and privacy review, MFA, a least-privilege database role, a GPU or faster model hosting, real certificates, load testing, an independent security test and an evaluation on real (consented) documents. |
