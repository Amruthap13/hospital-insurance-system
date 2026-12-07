"""Shared persistence, authority and retry controls for bounded, auditable LangGraph executions.

Authority is enforced here, in backend code, not by prompts:

* ``agent_write_guard`` installs session-level listeners for the duration of a graph
  execution. Any INSERT/UPDATE/DELETE of an entity type the agent is not allowed to write,
  and any non-SELECT statement executed through the session, raises
  ``AgentAuthorityError`` before it reaches the database.
* ``bounded_node`` commits each node atomically and retries only transient database
  failures, with a hard attempt limit that is recorded in ``agent_actions``.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import event
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import ORMExecuteState, Session
from sqlalchemy.sql import Select

from app.core.config import get_settings
from app.db.models import AgentAction, AgentRun


class AgentAuthorityError(PermissionError):
    """Raised when agent code attempts an operation outside its granted authority."""


class AgentRetryExhausted(RuntimeError):
    def __init__(self, node_name: str, attempts: int) -> None:
        super().__init__(f"Node {node_name} failed after {attempts} attempts")
        self.node_name = node_name
        self.attempts = attempts


TRANSIENT_ERRORS: tuple[type[BaseException], ...] = (OperationalError, TimeoutError, ConnectionError)


def safe_error(exc: BaseException) -> str:
    """Describe an error without persisting SQL text, parameters, or patient data."""
    if isinstance(exc, DBAPIError):
        return f"{type(exc).__name__}: database operation failed"
    return f"{type(exc).__name__}: {str(exc)[:300]}"


def record_action(db: Session, run_id: UUID, *, node_name: str, tool_name: str | None, status: str, input_metadata: dict[str, Any] | None = None, output_metadata: dict[str, Any] | None = None, error: str | None = None) -> None:
    db.add(AgentAction(run_id=run_id, node_name=node_name, tool_name=tool_name, status=status, input_metadata=input_metadata or {}, output_metadata=output_metadata or {}, error=error))
    db.flush()


def finish_run(db: Session, run: AgentRun, *, status: str, output_summary: str | None = None, error: str | None = None, result: dict[str, Any] | None = None) -> None:
    run.status = status
    run.output_summary = output_summary
    run.error = error
    if result is not None:
        run.result = result
    run.completed_at = datetime.now(timezone.utc)
    db.commit()


def fail_run(db: Session, run: AgentRun, exc: BaseException, *, status: str = "FAILED") -> None:
    """Roll back partial work, then durably record the failure on the run."""
    db.rollback()
    message = "authority_violation: " + str(exc)[:300] if isinstance(exc, AgentAuthorityError) else safe_error(exc)
    record_action(db, run.id, node_name="runtime", tool_name=None, status=status, error=message)
    finish_run(db, run, status=status, error=message)


@contextmanager
def agent_write_guard(db: Session, *, allowed_writes: tuple[type, ...], agent: str) -> Iterator[None]:
    """Reject every write the agent has not been explicitly granted."""

    def before_flush(session: Session, _context: Any, _instances: Any) -> None:
        for obj in session.deleted:
            raise AgentAuthorityError(f"{agent} may not delete {type(obj).__name__} records")
        for obj in session.new:
            if not isinstance(obj, allowed_writes):
                raise AgentAuthorityError(f"{agent} may not create {type(obj).__name__} records")
        for obj in session.dirty:
            if session.is_modified(obj) and not isinstance(obj, allowed_writes):
                raise AgentAuthorityError(f"{agent} may not modify {type(obj).__name__} records")

    def do_orm_execute(state: ORMExecuteState) -> None:
        if not isinstance(state.statement, Select):
            raise AgentAuthorityError(f"{agent} may only execute read-only queries")

    event.listen(db, "before_flush", before_flush)
    event.listen(db, "do_orm_execute", do_orm_execute)
    try:
        yield
    finally:
        event.remove(db, "before_flush", before_flush)
        event.remove(db, "do_orm_execute", do_orm_execute)


def bounded_node(name: str, fn: Callable[[dict[str, Any]], dict[str, Any]]) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Run a graph node atomically with a bounded retry for transient database failures."""

    def run(state: dict[str, Any]) -> dict[str, Any]:
        settings = get_settings()
        db: Session = state["db"]
        max_attempts = max(1, settings.agent_max_node_attempts)
        for attempt in range(1, max_attempts + 1):
            try:
                result = fn(state)
                db.commit()
                return result
            except TRANSIENT_ERRORS as exc:
                db.rollback()
                if attempt >= max_attempts:
                    raise AgentRetryExhausted(name, attempt) from exc
                record_action(db, state["run_id"], node_name=name, tool_name=None, status="RETRYING", output_metadata={"attempt": attempt, "max_attempts": max_attempts}, error=safe_error(exc))
                db.commit()
                time.sleep(settings.agent_retry_backoff_seconds * attempt)
            except Exception:
                db.rollback()
                raise
        raise AgentRetryExhausted(name, max_attempts)  # pragma: no cover - loop always returns or raises

    run.__name__ = name
    return run
