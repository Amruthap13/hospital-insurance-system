# Functional Requirements

## Phase 1 foundation

| ID | Requirement | Status |
| --- | --- | --- |
| FR-001 | The repository shall contain separate frontend, backend, AI, database, documentation, deployment, and storage boundaries. | Implemented |
| FR-002 | The frontend shall start as a React TypeScript Vite application with Tailwind CSS and React Router. | Implemented |
| FR-003 | The backend shall start as a FastAPI application with Pydantic settings and SQLAlchemy database connectivity. | Implemented |
| FR-004 | The system shall expose `GET /api/v1/health`. | Implemented |
| FR-005 | The health endpoint shall verify PostgreSQL connectivity before reporting database health. | Implemented |
| FR-006 | The frontend shall provide a manual action that calls the backend health endpoint. | Implemented |
| FR-007 | PostgreSQL with pgvector shall be available through Docker Compose. | Implemented |
| FR-008 | Authentication, authorization, patient data, insurance workflows, and clinical workflows shall not be implemented in Phase 1. | Implemented by scope |

## Future functional requirements

Future phases will add the three portals, staff-managed patient registration, insurance eligibility and approval separation, document workflows, clinical updates, notifications, and the two constrained AI agents described in [PROJECT_OVERVIEW.md](../PROJECT_OVERVIEW.md).
