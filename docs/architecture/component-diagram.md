# Component Diagram

```mermaid
flowchart TB
    subgraph Client[Frontend]
        Router[React Router]
        UI[React UI]
        Proxy[Vite API proxy]
        Router --> UI
        UI --> Proxy
    end

    subgraph API[Backend]
        Main[FastAPI application]
        Health[Health router]
        Config[Settings / environment]
        Logs[JSON structured logging]
        Session[SQLAlchemy session]
        Main --> Health
        Main --> Config
        Main --> Logs
        Health --> Session
    end

    DB[(PostgreSQL + pgvector)]
    Proxy --> Main
    Session --> DB

    subgraph Reserved[Reserved future boundaries]
        Agents[LangGraph agents]
        Migrations[Alembic migrations]
        Files[Secure document storage]
    end

    Main -. future .-> Agents
    Session -. future .-> Migrations
    Main -. future .-> Files
```
