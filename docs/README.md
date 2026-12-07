# AI-Powered Hospital and Health Insurance Management System

This directory contains the project’s source-of-truth documentation.

## Documentation map

- [Project overview](./PROJECT_OVERVIEW.md) — scope, users, approved technology choices, and product boundaries.
- [Development plan](./DEVELOPMENT_PLAN.md) — small, verifiable implementation phases and completion criteria.
- [System architecture](./architecture/system-architecture.md) and [component diagram](./architecture/component-diagram.md) — runtime components and the agent authority boundary.
- [Database schema](./database-schema.md) — tables, relationships and the migration chain.
- [Authentication API](./authentication-api.md) and [hospital management API](./hospital-management-api.md) — endpoints, including insurance, documents, knowledge and agents.
- [Phase 7 acceptance report](./phase-7-acceptance-report.md) — LangGraph agent verification and test results.
- [Phase 8 implementation report](./phase-8-implementation-report.md) — simulated insurer approval system.
- [Phase 8 acceptance report](./phase-8-acceptance-report.md) — audit findings, requirement matrix and test inventory.
- [Phase 9 implementation report](./phase-9-implementation-report.md) — discharge management.
- [Phase 9 acceptance report](./phase-9-acceptance-report.md) — audit findings, requirement matrix and test inventory.
- [Phase 10 final report](./phase-10-final-report.md) — integration, workflow results, security audit, test counts, AI evaluation, deployment and readiness.
- [Installation guide](./installation-guide.md) and [deployment guide](./deployment-guide.md) — local development and production deployment, backup and restore.
- [Environment configuration](./environment-configuration.md) — every setting.
- [AI architecture](./ai-architecture.md) and [AI evaluation](./ai-evaluation.md) — the document pipeline, RAG and agents, and how well they perform.
- [Security](./security.md) — controls and the Phase 10 audit.
- [Testing](./testing.md) — test layers, which tests are mocked, and how to run each.
- [Known limitations](./known-limitations.md).
- [Capstone demo](./capstone-demo.md) — synthetic demo data, accounts, walkthrough and screenshots.
- [Requirements](./requirements/) — functional and non-functional requirements.

## Documentation rules

- Keep requirements and architecture decisions versioned with the code.
- Record material decisions before implementation begins.
- Update API, data model, security, and operational documentation with the corresponding phase.
- Use synthetic patient information in examples and tests.
- Never place secrets, real patient data, or production credentials in this repository.
