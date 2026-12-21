"""Structured AI workflow tracing persisted to AIWorkflowRun and teachflow.ai logs."""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterator

from app.ai.config import ObservabilitySettings, get_ai_settings

logger = logging.getLogger("teachflow.ai")

_REQUEST_ID_SAFE_RE = re.compile(r"[^A-Za-z0-9._:-]+")
_SENSITIVE_KEY_RE = re.compile(r"(api[_-]?key|authorization|password|secret)", re.IGNORECASE)
_PRIVATE_KEYS = {
    "prompt",
    "question",
    "query",
    "transcript",
    "content",
    "text",
    "source_text",
    "document",
    "chunk_text",
    "system_prompt",
    "instructions",
    "answer",
    "messages",
}
_MAX_LOG_STRING = 400


def sanitize_request_id(value: Any) -> str | None:
    cleaned = _REQUEST_ID_SAFE_RE.sub("", str(value or "").strip())[:80]
    return cleaned or None


def _sanitize(value: Any, *, depth: int = 0) -> Any:
    """Keep traces free of credentials, prompts and raw course content."""
    if depth > 6:
        return "[truncated]"
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            lowered = name.casefold()
            if _SENSITIVE_KEY_RE.search(lowered) or lowered in _PRIVATE_KEYS:
                cleaned[name] = "[redacted]"
            else:
                cleaned[name] = _sanitize(item, depth=depth + 1)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_sanitize(item, depth=depth + 1) for item in value[:50]]
    if isinstance(value, str):
        return value if len(value) <= _MAX_LOG_STRING else value[:_MAX_LOG_STRING] + "…"
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _sanitize(str(value), depth=depth + 1)


@dataclass
class WorkflowTrace:
    workflow: str
    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    request_id: str | None = None
    graph: str | None = None
    course_id: str | None = None
    group_id: str | None = None
    status: str = "running"
    provider: str | None = None
    model: str | None = None
    fallback_used: bool = False
    tokens: int | None = None
    steps: list[dict[str, Any]] = field(default_factory=list)
    executed_nodes: list[str] = field(default_factory=list)
    guardrails: list[dict[str, Any]] = field(default_factory=list)
    retrievals: list[dict[str, Any]] = field(default_factory=list)
    rerank_results: list[dict[str, Any]] = field(default_factory=list)
    retry_attempts: int = 0
    fallback_events: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    started: float = field(default_factory=time.perf_counter)
    latency_ms: int | None = None
    error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    _step_depth: int = 0

    def add_step(
        self,
        name: str,
        *,
        status: str = "ok",
        latency_ms: int | None = None,
        **details: Any,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "name": name,
            "status": status,
            "at": datetime.now(timezone.utc).isoformat(),
        }
        if latency_ms is not None:
            entry["latency_ms"] = latency_ms
        for key, value in _sanitize({key: value for key, value in details.items() if value is not None}).items():
            entry[key] = value
        self.steps.append(entry)
        self.executed_nodes.append(name)
        return entry

    def record_retrieval(
        self,
        *,
        strategy: str | None = None,
        status: str | None = None,
        selected: int | None = None,
        confidence_level: str | None = None,
        latency_ms: int | None = None,
        cached: bool | None = None,
        variants: int | None = None,
        **details: Any,
    ) -> dict[str, Any]:
        entry = {
            "at": datetime.now(timezone.utc).isoformat(),
            "strategy": strategy,
            "status": status,
            "selected": selected,
            "confidence_level": confidence_level,
            "latency_ms": latency_ms,
            "cached": cached,
            "variants": variants,
            **details,
        }
        entry = {key: _sanitize(value) for key, value in entry.items() if value is not None}
        self.retrievals.append(entry)
        return entry

    def record_rerank(
        self,
        *,
        reranker: str | None = None,
        candidates: int | None = None,
        latency_ms: int | None = None,
        error: str | None = None,
        **details: Any,
    ) -> dict[str, Any]:
        entry = {
            "at": datetime.now(timezone.utc).isoformat(),
            "reranker": reranker,
            "candidates": candidates,
            "latency_ms": latency_ms,
            "error": error,
            **details,
        }
        entry = {key: _sanitize(value) for key, value in entry.items() if value is not None}
        self.rerank_results.append(entry)
        return entry

    def record_provider_retry(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        attempt: int | None = None,
        delay_seconds: float | None = None,
        category: str | None = None,
        **details: Any,
    ) -> dict[str, Any]:
        self.retry_attempts += 1
        entry = {
            "at": datetime.now(timezone.utc).isoformat(),
            "provider": provider,
            "model": model,
            "attempt": attempt,
            "delay_seconds": round(float(delay_seconds), 4) if delay_seconds is not None else None,
            "category": category,
            **details,
        }
        entry = {key: _sanitize(value) for key, value in entry.items() if value is not None}
        self.metrics.setdefault("provider_retries", []).append(entry)
        return entry

    def record_fallback(
        self,
        *,
        from_provider: str | None = None,
        to_provider: str | None = None,
        from_model: str | None = None,
        to_model: str | None = None,
        reason: str | None = None,
        **details: Any,
    ) -> dict[str, Any]:
        self.fallback_used = True
        entry = {
            "at": datetime.now(timezone.utc).isoformat(),
            "from_provider": from_provider,
            "to_provider": to_provider,
            "from_model": from_model,
            "to_model": to_model,
            "reason": reason,
            **details,
        }
        entry = {key: _sanitize(value) for key, value in entry.items() if value is not None}
        self.fallback_events.append(entry)
        return entry

    def record_llm(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        fallback_used: bool | None = None,
        tokens: int | None = None,
    ) -> None:
        if provider:
            self.provider = provider
        if model:
            self.model = model
        if fallback_used is not None:
            self.fallback_used = self.fallback_used or bool(fallback_used)
        if tokens is not None:
            total = (self.tokens or 0) + int(tokens)
            self.tokens = total

    def record_generator(self, generator: Any) -> None:
        service = getattr(generator, "service", None)
        config = getattr(generator, "config", None)
        if service is not None:
            self.record_llm(
                provider=getattr(service, "last_provider", None) or service.provider_name,
                model=getattr(service, "last_model", None) or service.model,
                fallback_used=getattr(service, "last_fallback_used", False),
                tokens=getattr(service, "last_tokens", None),
            )
            return
        clients = getattr(generator, "clients", None)
        if isinstance(clients, dict) and clients:
            first = next(iter(clients.values()))
            config = getattr(first, "config", config)
        if config is not None:
            self.record_llm(
                provider=getattr(config, "llm_provider", None) or _provider_from_url(getattr(config, "llm_base_url", "")),
                model=getattr(config, "llm_model", None),
                tokens=getattr(generator, "last_tokens", None),
            )

    def finalize(self, status: str | None = None, error: str | None = None) -> None:
        self.latency_ms = int((time.perf_counter() - self.started) * 1000)
        if status:
            self.status = status
        elif self.status == "running":
            self.status = "failed" if error else "completed"
        if error:
            self.error = error[:2000]

    def metrics_dict(self) -> dict[str, Any]:
        data = dict(self.metrics)
        data.setdefault("executed_nodes", list(self.executed_nodes))
        data.setdefault("retrievals", list(self.retrievals))
        data.setdefault("rerank_results", list(self.rerank_results))
        data.setdefault("fallback_events", list(self.fallback_events))
        data.setdefault("retry_attempts", self.retry_attempts)
        return _sanitize(data)

    def as_dict(self, *, include_text: bool = True) -> dict[str, Any]:
        data = {
            "run_id": self.run_id,
            "request_id": self.request_id,
            "workflow": self.workflow,
            "graph": self.graph,
            "course_id": self.course_id,
            "group_id": self.group_id,
            "status": self.status,
            "provider": self.provider,
            "model": self.model,
            "fallback_used": self.fallback_used,
            "fallback_events": _sanitize(self.fallback_events),
            "tokens": self.tokens,
            "latency_ms": self.latency_ms,
            "retry_attempts": self.retry_attempts,
            "executed_nodes": list(self.executed_nodes),
            "retrievals": _sanitize(self.retrievals),
            "rerank_results": _sanitize(self.rerank_results),
            "steps": _sanitize(self.steps) if include_text else [step.get("name") for step in self.steps],
            "guardrails": _sanitize(self.guardrails),
            "metrics": self.metrics_dict(),
            "error": self.error,
        }
        return data

    def log(self) -> None:
        payload = _sanitize(self.as_dict(include_text=True))
        logger.info("ai_workflow %s", json.dumps(payload, ensure_ascii=False, default=str))


def _provider_from_url(url: str | None) -> str | None:
    value = (url or "").lower()
    for name in ("openrouter", "openai", "groq", "gemini", "generativelanguage"):
        if name in value:
            return "gemini" if name == "generativelanguage" else name
    return "compat" if value else None


_current_trace: ContextVar[WorkflowTrace | None] = ContextVar("teachflow_ai_trace", default=None)
_current_request_id: ContextVar[str | None] = ContextVar("teachflow_request_id", default=None)


def current_trace() -> WorkflowTrace | None:
    return _current_trace.get()


def set_trace(trace: WorkflowTrace | None):
    return _current_trace.set(trace)


def reset_trace(token) -> None:
    _current_trace.reset(token)


def current_request_id() -> str | None:
    return _current_request_id.get()


def set_request_id(value: Any):
    return _current_request_id.set(sanitize_request_id(value))


def reset_request_id(token) -> None:
    _current_request_id.reset(token)


def record_guardrail(decision: dict[str, Any]) -> None:
    trace = current_trace()
    if trace is not None:
        trace.guardrails.append(decision)


@contextmanager
def step_span(name: str, **details: Any) -> Iterator[dict[str, Any]]:
    trace = current_trace()
    if trace is None:
        yield {}
        return
    started = time.perf_counter()
    entry: dict[str, Any] = {}
    try:
        yield entry
    except Exception as exc:
        trace.add_step(
            name,
            status="error",
            latency_ms=int((time.perf_counter() - started) * 1000),
            error=f"{type(exc).__name__}: {exc}"[:400],
            **details,
        )
        raise
    else:
        trace.add_step(
            name,
            status=entry.pop("status", "ok"),
            latency_ms=int((time.perf_counter() - started) * 1000),
            **details,
            **entry,
        )


def _persist(trace: WorkflowTrace, db: Any, observability: ObservabilitySettings) -> None:
    if not observability.persist_runs or db is None:
        return
    try:
        from app.models import AIWorkflowRun

        row = AIWorkflowRun(
            id=trace.run_id,
            workflow=trace.workflow,
            course_id=trace.course_id,
            group_id=trace.group_id,
            status=trace.status,
            provider=trace.provider,
            model=trace.model,
            fallback_used=trace.fallback_used,
            tokens=trace.tokens,
            latency_ms=trace.latency_ms,
            steps=_sanitize(trace.steps),
            guardrails={"decisions": _sanitize(trace.guardrails)},
            error=trace.error,
            request_id=trace.request_id,
            graph=trace.graph,
            retry_attempts=trace.retry_attempts,
            metrics=trace.metrics_dict(),
        )
        db.add(row)
        db.commit()
    except Exception as exc:  # pragma: no cover - telemetry must never break a request
        try:
            db.rollback()
        except Exception:
            pass
        logger.warning("Failed to persist AI workflow trace: %s", exc)


@contextmanager
def _langsmith_span(workflow: str, trace: WorkflowTrace, settings: ObservabilitySettings):
    if not (settings.langsmith_tracing and settings.langsmith_api_key):
        yield
        return
    try:
        from langsmith import trace as langsmith_trace
    except Exception:
        logger.info("LangSmith tracing requested but the langsmith package is unavailable; using local traces.")
        yield
        return
    with langsmith_trace(
        name=workflow,
        run_type="chain",
        project_name=settings.langsmith_project,
        metadata={"course_id": trace.course_id, "group_id": trace.group_id},
    ):
        yield


def langsmith_status(settings: ObservabilitySettings | None = None) -> dict[str, Any]:
    current = settings or get_ai_settings().observability
    installed = True
    try:
        import langsmith  # noqa: F401
    except Exception:
        installed = False
    return {
        "enabled": bool(current.langsmith_tracing and current.langsmith_api_key),
        "installed": installed,
        "project": current.langsmith_project,
    }


@contextmanager
def trace_workflow(
    workflow: str,
    *,
    db: Any = None,
    course_id: str | None = None,
    group_id: str | None = None,
    status: str = "completed",
    graph: str | None = None,
    request_id: str | None = None,
    observability: ObservabilitySettings | None = None,
) -> Iterator[WorkflowTrace]:
    settings = observability or get_ai_settings().observability
    trace = WorkflowTrace(
        workflow=workflow,
        course_id=course_id,
        group_id=group_id,
        graph=graph,
        request_id=sanitize_request_id(request_id) or current_request_id(),
    )
    token = _current_trace.set(trace)
    try:
        with ExitStack() as stack:
            stack.enter_context(_langsmith_span(workflow, trace, settings))
            yield trace
    except Exception as exc:
        trace.finalize(status="failed", error=f"{type(exc).__name__}: {exc}")
        trace.log()
        _persist(trace, db, settings)
        raise
    else:
        trace.finalize(status=trace.status if trace.status != "running" else status)
        trace.log()
        _persist(trace, db, settings)
    finally:
        _current_trace.reset(token)


def recent_runs(db: Any, *, workflow: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
    from sqlalchemy import select

    from app.models import AIWorkflowRun

    query = select(AIWorkflowRun).order_by(AIWorkflowRun.created_at.desc()).limit(max(1, min(limit, 200)))
    if workflow:
        query = query.where(AIWorkflowRun.workflow == workflow)
    rows = db.scalars(query).all()
    return [
        {
            "id": row.id,
            "request_id": getattr(row, "request_id", None),
            "workflow": row.workflow,
            "graph": getattr(row, "graph", None),
            "course_id": row.course_id,
            "group_id": row.group_id,
            "status": row.status,
            "provider": row.provider,
            "model": row.model,
            "fallback_used": row.fallback_used,
            "tokens": row.tokens,
            "latency_ms": row.latency_ms,
            "retry_attempts": getattr(row, "retry_attempts", None) or 0,
            "steps": [step.get("name") if isinstance(step, dict) else str(step) for step in (row.steps or [])],
            "executed_nodes": (getattr(row, "metrics", None) or {}).get("executed_nodes"),
            "retrievals": (getattr(row, "metrics", None) or {}).get("retrievals"),
            "rerank_results": (getattr(row, "metrics", None) or {}).get("rerank_results"),
            "fallback_events": (getattr(row, "metrics", None) or {}).get("fallback_events"),
            "metrics": getattr(row, "metrics", None) or {},
            "guardrails": row.guardrails,
            "error": row.error,
            "created_at": row.created_at,
        }
        for row in rows
    ]


__all__ = [
    "WorkflowTrace",
    "current_request_id",
    "current_trace",
    "langsmith_status",
    "recent_runs",
    "record_guardrail",
    "reset_request_id",
    "reset_trace",
    "sanitize_request_id",
    "set_request_id",
    "set_trace",
    "step_span",
    "trace_workflow",
]
