# Capstone demonstration

This guide sets up a demonstration of CareBridge with synthetic data and walks through the full patient journey: registration, insurance, documents, the simulated insurer, treatment and discharge.

**All demo data is synthetic.** Names, record numbers, addresses, phone numbers (555 range) and email addresses (on the reserved `.example` domain) are invented. Never load real patient information into a demonstration.

## 1. Seed the demo

On a running deployment that has an administrator (see the [installation guide](./installation-guide.md)), from `backend/`:

```sh
export ADMIN_EMAIL=admin@hospital.example
export ADMIN_PASSWORD='...'          # the administrator's password
export DEMO_PASSWORD='...'           # at least 12 characters; every demo account gets it
python -m app.demo --base-url http://127.0.0.1:8080 --documents-dir demo-documents --confirm-synthetic
```

The seeder:

- uses only the public API, so it exercises the same validation, permissions and audit trail as the portal;
- refuses to run without `--confirm-synthetic`;
- refuses to run twice on the same deployment;
- takes about two minutes, because it waits for document processing.

It prints a summary of the accounts it created and writes the sample documents into `--documents-dir`.

## 2. Accounts

| Role | Email | Notes |
|---|---|---|
| Administrator | your administrator account | Created with `python -m app.manage create-admin` |
| Doctor | `dr.iyer@carebridge-demo.example` | Dr Meera Iyer, internal medicine. Assigned to every demo patient. |
| Doctor | `dr.berg@carebridge-demo.example` | Dr Tomas Berg, pulmonology. Not assigned: use this account to show that doctors only see their own patients. |
| Patient | `priya.sharma@carebridge-demo.example` | Stage 1 |
| Patient | `arjun.mehta@carebridge-demo.example` | Stage 2 |
| Patient | `lena.fischer@carebridge-demo.example` | Stage 3 |
| Patient | `omar.haddad@carebridge-demo.example` | Stage 4 |
| Patient | `sofia.rossi@carebridge-demo.example` | Stage 5 |

Every demo account uses `DEMO_PASSWORD`.

## 3. Insurance configuration

| Item | Value |
|---|---|
| Provider | Synthetic Mutual Health (demo), code `DEMO-SMH` |
| Scheme | Family Health Scheme (demo), `DEMO-FHS`, members aged 18 or over |
| Package | Inpatient Gold (demo), `DEMO-GOLD`, coverage limit 100,000, no waiting period, marked simulated |
| Benefits | Inpatient room and board; intensive care; diagnostic imaging during admission |
| Exclusions | Cosmetic surgery; experimental treatment without insurer review |
| Policy version | Effective 2026-01-01, 10% patient co-payment |
| Required documents | Identity proof and itemised hospital bill (mandatory); diagnostic report (optional) |
| Knowledge base | The policy is ingested, so patients can ask about it |

### Simulated insurer rules (defaults)

| Condition | Decision |
|---|---|
| Admission reason mentions "cosmetic" | **Rejected** (excluded treatment) |
| Admission reason mentions "experimental" | **Manual review** |
| No bill amount could be read from the hospital bill | **Additional information required** |
| Requested amount above 20,000 without a diagnostic report | **Additional information required** |
| Otherwise | **Approved**, minus the 10% co-payment |

## 4. Patients and stages

Each patient is at a different stage, so every part of the system can be shown without waiting:

| Stage | Patient | Admission reason | State after seeding | What to demonstrate |
|---|---|---|---|---|
| 1 | Priya Sharma (`DEMO-MRN-1001`) | Community-acquired pneumonia | Admitted; application for 6,000 created; nothing uploaded | The whole flow, live (section 6) |
| 2 | Arjun Mehta (`DEMO-MRN-1002`) | Community-acquired pneumonia | Identity scan and bill uploaded and processed by OCR | Admin document review: OCR text, classification, extracted fields, verify or return |
| 3 | Lena Fischer (`DEMO-MRN-1003`) | Community-acquired pneumonia | Documents verified, eligible, **approved** for 4,500 (5,000 less 10%); clinically ready | Complete a discharge: bill, patient pays the co-payment, discharge |
| 4 | Omar Haddad (`DEMO-MRN-1004`) | Cosmetic surgery revision | **Rejected** (exclusion); clinically ready | Self-pay discharge: the patient pays the full bill |
| 5 | Sofia Rossi (`DEMO-MRN-1005`) | Experimental therapy for refractory pneumonia | **Manual review** pending; clinically ready | An authorized administrative exception, then a manual insurer decision |

## 5. Sample documents

The seeder writes these files for the live walkthrough with Priya:

| File | Content | Expected result |
|---|---|---|
| `identity_proof_scan.png` | A scanned identity card | OCR reads it; classified `IDENTITY_PROOF`; name and date of birth extracted |
| `hospital_bill.pdf` | Itemised bill for 6,000 | Classified `HOSPITAL_BILL`; bill amount 6000 extracted |
| `hospital_bill_unreadable.pdf` | A bill with no amount | The amount is reported missing, never guessed. If submitted, the insurer asks for additional information. |
| `diagnostic_report.pdf` | Chest X-ray report | Classified `DIAGNOSTIC_REPORT` (optional document) |

## 6. Walkthrough

Use two browser windows, one of them private, so you can stay signed in as two people.

1. **Admin portal: patients.** Register a new patient. The portal shows a one-time activation link. Open it in the private window, set a password and sign in, then sign out again.
2. **Patient (Priya): assistant.** Ask:
   - "What documents do I still need?" The answer lists identity proof and the hospital bill.
   - "Is cosmetic surgery covered?" The answer says it is excluded and cites the policy source.
   - "Approve my claim." The assistant refuses.
3. **Patient (Priya): documents.** Upload `identity_proof_scan.png` and `hospital_bill.pdf` against their requirements. Within seconds the status becomes processed.
4. **Admin: documents.** Open Priya's documents. Show the OCR text and the extracted fields, flagged as unverified. Verify both.
5. **Admin: insurance.** Move the application to submitted, then under review. Run the eligibility check, then run the workflow agent: it reports the application ready for submission and does not submit it. Submit to the simulated insurer: it is approved for 5,400, with the decision explanation per rule.
6. **Patient (Priya): application and notifications.** Show the decision and the notification. Ask the assistant "What is the status of my claim?"
7. **Doctor (Dr Iyer).** Open Priya's treatment:
   - start treatment;
   - record the final diagnosis, treatment summary, recommendations, discharge summary and instructions;
   - mark her clinically ready.

   Signing in as Dr Berg shows that an unassigned doctor cannot see Priya.
8. **Admin: discharges.** Priya appears in the ready-for-discharge queue:
   1. Record the hospital bill (6,000).
   2. Record the patient's payment of the 600 co-payment.
   3. Complete the discharge. It is validated, then stored as a permanent record with a reference number.
9. **Patient (Priya): discharge.** Show the discharge summary, the instructions, the final bill, the insurer decision and the notification.
10. **Other outcomes, using the pre-staged patients:**
    - **Omar (rejected):** the discharge requires full patient payment.
    - **Sofia (manual review):** authorize a documented exception to discharge before the insurer decides, then record a manual insurer decision.
    - **Arjun:** return a document for a corrected copy, then show the patient's view and the assistant's answer.

To show the failure paths, upload `hospital_bill_unreadable.pdf` for a new application: the insurer requests additional information, and the patient resubmits.

## 7. Screenshots to capture

| # | Screen | Shows |
|---|---|---|
| 1 | Sign-in page | Entry point |
| 2 | Admin dashboard | Role portal and navigation |
| 3 | Admin patient registration with the activation link | Account onboarding without shared passwords |
| 4 | Activation page, then "Your account is active" | One-time activation |
| 5 | Insurance package and policy version | Benefits, exclusions, document requirements |
| 6 | Patient document upload | Validated uploads against requirements |
| 7 | Admin document review with OCR and extracted fields | Document AI, marked unverified |
| 8 | Workflow agent result | Agent routing, with no decision taken |
| 9 | Insurer decision with rule explanations | Simulated insurer, explainability |
| 10 | Patient assistant answer with a policy citation | RAG grounding |
| 11 | Patient assistant refusing "approve my claim" | Agent authority boundary |
| 12 | Doctor treatment and clinical notes | Clinical workflow |
| 13 | Ready-for-discharge queue | Discharge coordination |
| 14 | Discharge completion with validation checks | Rules and permanent record |
| 15 | Patient discharge view | Patient transparency |
| 16 | Notifications | Cross-module messaging |
| 17 | A page on a phone-width screen with the menu open | Responsive layout |

The Phase 10 browser review captured these pages from the test deployment.

## 8. Reset

The demo cannot be undone record by record: clinical, insurer and discharge history is append-only by design. To start again, deploy a fresh stack with new volumes. Never do this on a deployment that holds data you need.
