# Component Diagram

```mermaid
flowchart TB
    subgraph Client[Frontend]
        Router[React Router]
        Portals[Admin / Doctor / Patient portals]
        Chat[Patient assistant chat]
        WorkflowPanel[Workflow agent panel]
        InsurerPanel[Simulated insurer panel]
        DischargeScreens[Discharge screens - doctor readiness / admin queue and review / patient]
        Proxy[Vite API proxy]
        Router --> Portals
        Portals --> Chat
        Portals --> WorkflowPanel
        Portals --> InsurerPanel
        Portals --> DischargeScreens
        Portals --> Proxy
    end

    subgraph API[Backend - FastAPI]
        Auth[Auth + role checks]
        Routers[health / auth / patients / hospital / insurance / documents / knowledge / agents / insurer / discharge]
        Eligibility[Deterministic eligibility service]
        Knowledge[Knowledge ingestion + retrieval]
        PatientAgent[Patient assistance agent - LangGraph]
        WorkflowAgent[Insurance workflow agent - LangGraph]
        Guard[Agent write guard + bounded retry]
        Insurer[Simulated insurer - deterministic rules engine]
        History[Append-only insurer history - ORM listeners + PostgreSQL triggers]
        Discharge[Discharge management - readiness, billing, validation, final discharge]
        ClinicalHistory[Append-only clinical, billing and discharge history - ORM listeners + PostgreSQL triggers]
        Audit[Audit log]
        Routers --> Auth
        Routers --> Eligibility
        Routers --> Knowledge
        Routers --> PatientAgent
        Routers --> WorkflowAgent
        PatientAgent --> Guard
        WorkflowAgent --> Guard
        WorkflowAgent --> Eligibility
        PatientAgent --> Knowledge
        Routers --> Audit
        Routers --> Insurer
        Insurer --> Eligibility
        Insurer --> History
        WorkflowAgent -. readiness only .-> Insurer
        Routers --> Discharge
        Discharge -. reads decision .-> Insurer
        Discharge --> ClinicalHistory
    end

    Worker[Document worker - OCR, classification, extraction]
    DB[(PostgreSQL + pgvector)]
    Files[(storage/insurance-documents)]
    Ollama[Ollama - nomic-embed-text, qwen2.5:7b]
    Migrations[Alembic migrations]

    Proxy --> Routers
    Guard --> DB
    Routers --> DB
    Routers --> Files
    Worker --> DB
    Worker --> Files
    Knowledge --> Ollama
    PatientAgent --> Ollama
    Migrations --> DB
```
