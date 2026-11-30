# Project Overview

## Objective

Build a secure full-stack hospital and health insurance management system for a single hospital with three role-specific portals:

1. Patient portal
2. Doctor portal
3. Administrator portal

The system includes a patient-facing AI assistance agent and a backend insurance workflow agent. Insurance approval is simulated; clinical decisions and authorization decisions remain under explicit human and backend controls.

## Approved technology stack

### Frontend

- React
- TypeScript
- Vite
- Tailwind CSS

### Backend and persistence

- Python
- FastAPI
- SQLAlchemy
- Alembic
- PostgreSQL
- pgvector for vector search

### AI and document processing

- Ollama with a local Qwen model
- LangGraph
- LangChain
- Local embedding model
- Tesseract OCR initially
- PaddleOCR as an optional alternative

### Infrastructure

- Docker and Docker Compose
- Git and GitHub

## Roles and permissions

### Administrator

Hospital staff can register patients and manage doctors, departments, admissions, insurance schemes, packages, documents, eligibility, simulated approvals, billing, and discharge.

### Doctor

Doctors can view assigned patients, medical records, and documents. They can update diagnosis, treatment information, and clinical treatment status, and can initiate discharge readiness. Doctors cannot verify insurance documents or approve insurance.

### Patient

Patients are created by hospital staff and cannot self-register. Patients can view only their own records, insurance details, documents, application status, treatment status, and notifications. They can upload permitted documents and use the patient-facing AI chatbot.

## AI boundaries

The patient assistance agent will use LangGraph, Ollama, and retrieval-augmented generation to explain authenticated patient application data, missing documents, policy requirements, progress, and possible next steps.

The backend insurance workflow agent will coordinate OCR, document classification, structured extraction, document requirement checks, duplicate detection, deterministic eligibility validation, and human review task creation.

AI must not:

- Mark a document as human-verified.
- Independently approve insurance.
- Make medical diagnoses.
- Update clinical treatment status.
- Independently finalize discharge.
- Bypass authorization or backend permissions.
- Be trusted as the source of authorization decisions.

## Data and security principles

- Use UUID primary keys, foreign keys, and explicit relationships.
- Keep insurance eligibility separate from insurer approval.
- Maintain status history, audit logs, document review history, and policy versioning.
- Use secure password hashing and role-based, resource-level authorization.
- Validate uploads and store files securely.
- Read secrets from environment configuration; never commit credentials.
- Never expose one patient’s data to another patient.
- Use synthetic patient data for development and testing.
- Do not destroy or reset databases without explicit approval.
