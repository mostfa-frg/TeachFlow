"""AI evaluation dashboard aggregation from recorded runs and offline reports.

Live operational metrics are derived only from persisted ``ai_workflow_runs``,
``ai_operations``, ``approval_events`` and ``materials`` rows. Offline
evaluation results are loaded separately from the JSON written by
``scripts/evaluate_ai.py`` and never merged into live metrics.
"""

from __future__ import annotations

import hmac
import json
import os
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.evaluation.metrics import summarize_latencies
from app.models import AIOperation, AIWorkflowRun, ApprovalEvent, Material

SUCCESS_STATUSES = {"completed", "ok", "answered", "manual"}
FAILURE_STATUSES = {"failed", "error", "unavailable"}
FAILED_STEP_STATUSES = {"failed", "error", "invalid"}
DEFAULT_RESULTS_PATH = (
    Path(__file__).resolve().parents[4] / "docs" / "evaluation-results.json"
)


def _day_start(value: date) -> datetime:
    return datetime.combine(value, time.min, tzinfo=timezone.utc)


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def _percent(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def require_admin(request: Request) -> dict[str, str]:
    """Restrict the dashboard to authorized admins or local-only access."""
    expected = os.getenv("TEACHFLOW_ADMIN_TOKEN", "").strip()
    provided = (
        request.headers.get("X-TeachFlow-Admin-Token")
        or request.headers.get("X-Admin-Token")
        or ""
    )
    if not provided:
        authorization = request.headers.get("Authorization", "")
        if authorization.lower().startswith("bearer "):
            provided = authorization[7:].strip()
    if expected:
        if not provided or not hmac.compare_digest(provided, expected):
            raise HTTPException(403, "AI evaluation dashboard access is restricted to authorized admins.")
        return {"mode": "admin_token"}
    host = (request.client.host if request.client else "") or ""
    if host in {"127.0.0.1", "::1", "localhost", "testclient"}:
        return {"mode": "local_only"}
    raise HTTPException(
        403,
        "AI evaluation dashboard access is restricted. Set TEACHFLOW_ADMIN_TOKEN to authorize remote admins.",
    )


def load_offline_evaluation(path: str | Path | None = None) -> dict[str, Any]:
    configured = path or os.getenv("TEACHFLOW_EVALUATION_RESULTS") or DEFAULT_RESULTS_PATH
    target = Path(configured)
    base = {
        "available": False,
        "source": "offline_script",
        "path": str(target),
        "separate_from_live": True,
        "report": None,
    }
    if not target.is_file():
        return {
            **base,
            "reason": "Run `python scripts/evaluate_ai.py` (from backend) to generate offline evaluation results.",
        }
    try:
        report = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {**base, "reason": f"Offline evaluation results could not be read: {type(exc).__name__}."}
    if not isinstance(report, dict):
        return {**base, "reason": "Offline evaluation results have an unexpected format."}
    environment = report.get("environment") or {}
    return {
        **base,
        "available": True,
        "generated_at": environment.get("generated_at"),
        "embedding": (report.get("retrieval") or {}).get("embedding"),
        "report": report,
        "note": "Offline results come from deterministic evaluation fixtures and are not live user traffic.",
    }


def _pricing_table() -> dict[str, float]:
    raw = os.getenv("LLM_COST_PER_MILLION_TOKENS", "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    pricing: dict[str, float] = {}
    for key, value in data.items():
        try:
            rate = float(value)
        except (TypeError, ValueError):
            continue
        if rate >= 0:
            pricing[str(key)] = rate
    return pricing


def _estimate_cost(rows: list[AIWorkflowRun]) -> dict[str, Any] | None:
    pricing = _pricing_table()
    if not pricing:
        return None
    cost = 0.0
    covered = 0
    considered = 0
    for row in rows:
        tokens = row.tokens
        if tokens is None:
            continue
        considered += 1
        candidates = []
        if row.provider and row.model:
            candidates.append(f"{row.provider}/{row.model}")
        if row.model:
            candidates.append(row.model)
        if row.provider:
            candidates.append(row.provider)
        rate = next((pricing[key] for key in candidates if key in pricing), None)
        if rate is None:
            continue
        cost += (tokens / 1_000_000.0) * rate
        covered += 1
    if covered == 0:
        return {
            "amount": None,
            "currency": "USD",
            "covered_runs": 0,
            "runs_with_tokens": considered,
            "complete": False,
            "note": "No recorded provider/model matched LLM_COST_PER_MILLION_TOKENS.",
        }
    return {
        "amount": round(cost, 6),
        "currency": "USD",
        "covered_runs": covered,
        "runs_with_tokens": considered,
        "complete": covered == considered,
        "note": "Estimated from blended per-million-token pricing; traces do not record prompt/completion token split.",
    }


def _retrieval_live(rows: list[AIWorkflowRun]) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    for row in rows:
        metrics = row.metrics or {}
        recorded = metrics.get("retrievals") if isinstance(metrics, dict) else None
        if isinstance(recorded, list) and recorded:
            entries.extend(item for item in recorded if isinstance(item, dict))
            continue
        for step in row.steps or []:
            if isinstance(step, dict) and step.get("name") == "retrieval":
                entries.append(step)
    if not entries:
        return {
            "recorded": False,
            "samples": 0,
            "note": "No retrieval telemetry has been recorded for the selected runs.",
            "avg_selected": None,
            "avg_latency_ms": None,
            "p95_latency_ms": None,
            "avg_confidence_score": None,
            "confidence_levels": {},
            "strategies": {},
            "cache_hit_rate": None,
            "refinement_attempts": 0,
        }
    selected = [float(e["selected"]) for e in entries if isinstance(e.get("selected"), (int, float))]
    latencies = [float(e["latency_ms"]) for e in entries if isinstance(e.get("latency_ms"), (int, float))]
    scores: list[float] = []
    for entry in entries:
        value = entry.get("confidence_score")
        if isinstance(value, (int, float)):
            scores.append(float(value))
    confidence_levels: dict[str, int] = {}
    strategies: dict[str, int] = {}
    cache_values: list[bool] = []
    refinement = 0
    for entry in entries:
        level = entry.get("confidence_level")
        if level:
            confidence_levels[str(level)] = confidence_levels.get(str(level), 0) + 1
        strategy = entry.get("strategy")
        if strategy:
            strategies[str(strategy)] = strategies.get(str(strategy), 0) + 1
        cached = entry.get("cache_hit", entry.get("cached"))
        if isinstance(cached, bool):
            cache_values.append(cached)
        if entry.get("refinement_attempted"):
            refinement += 1
    latency_summary = summarize_latencies(latencies) if latencies else {}
    return {
        "recorded": True,
        "samples": len(entries),
        "avg_selected": _mean(selected),
        "avg_latency_ms": latency_summary.get("mean_ms"),
        "p95_latency_ms": latency_summary.get("p95_ms"),
        "avg_confidence_score": _mean(scores),
        "confidence_levels": confidence_levels,
        "strategies": strategies,
        "cache_hit_rate": _percent(sum(1 for value in cache_values if value), len(cache_values)),
        "refinement_attempts": refinement,
    }


def _rerank_live(rows: list[AIWorkflowRun]) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    for row in rows:
        metrics = row.metrics or {}
        recorded = metrics.get("rerank_results") if isinstance(metrics, dict) else None
        if isinstance(recorded, list):
            entries.extend(item for item in recorded if isinstance(item, dict))
    latencies = [float(e["latency_ms"]) for e in entries if isinstance(e.get("latency_ms"), (int, float))]
    rerankers: dict[str, int] = {}
    for entry in entries:
        name = entry.get("reranker") or "unknown"
        rerankers[str(name)] = rerankers.get(str(name), 0) + 1
    summary = summarize_latencies(latencies) if latencies else {}
    return {
        "recorded": bool(entries),
        "samples": len(entries),
        "avg_latency_ms": summary.get("mean_ms"),
        "rerankers": rerankers,
    }


def _agent_live(
    db: Session,
    rows: list[AIWorkflowRun],
    *,
    start: datetime | None,
    end: datetime | None,
) -> dict[str, Any]:
    total = len(rows)
    succeeded = sum(1 for row in rows if row.status in SUCCESS_STATUSES)
    failed = sum(1 for row in rows if row.status in FAILURE_STATUSES)
    node_runs: dict[str, dict[str, int]] = {}
    total_steps = 0
    failed_steps = 0
    for row in rows:
        for step in row.steps or []:
            if not isinstance(step, dict):
                continue
            name = str(step.get("name") or "unknown")
            status = str(step.get("status") or "")
            bucket = node_runs.setdefault(name, {"runs": 0, "failures": 0})
            bucket["runs"] += 1
            total_steps += 1
            if status in FAILED_STEP_STATUSES:
                bucket["failures"] += 1
                failed_steps += 1
    latencies = [float(row.latency_ms) for row in rows if isinstance(row.latency_ms, (int, float))]
    retried = sum(1 for row in rows if (row.retry_attempts or 0) > 0)
    approval_query = select(ApprovalEvent)
    if start is not None:
        approval_query = approval_query.where(ApprovalEvent.timestamp >= start)
    if end is not None:
        approval_query = approval_query.where(ApprovalEvent.timestamp < end)
    events = list(db.scalars(approval_query).all())
    approved_events = sum(1 for event in events if event.state == "approved")
    rejected_events = sum(1 for event in events if event.state == "rejected")
    workflow_breakdown: dict[str, dict[str, Any]] = {}
    for row in rows:
        bucket = workflow_breakdown.setdefault(
            row.workflow, {"runs": 0, "successful": 0, "failed": 0, "latencies": [], "retries": 0}
        )
        bucket["runs"] += 1
        if row.status in SUCCESS_STATUSES:
            bucket["successful"] += 1
        if row.status in FAILURE_STATUSES:
            bucket["failed"] += 1
        if isinstance(row.latency_ms, (int, float)):
            bucket["latencies"].append(float(row.latency_ms))
        bucket["retries"] += int(row.retry_attempts or 0)
    latency_summary = summarize_latencies(latencies) if latencies else {}
    return {
        "total_runs": total,
        "successful_runs": succeeded,
        "failed_runs": failed,
        "success_rate": _percent(succeeded, total),
        "success_statuses": sorted(SUCCESS_STATUSES),
        "steps": total_steps,
        "failed_steps": failed_steps,
        "node_failure_rate": _percent(failed_steps, total_steps),
        "nodes": {
            name: {
                "runs": bucket["runs"],
                "failures": bucket["failures"],
                "failure_rate": _percent(bucket["failures"], bucket["runs"]),
            }
            for name, bucket in sorted(node_runs.items())
        },
        "retry_rate": _percent(retried, total),
        "avg_retry_attempts": round(sum(row.retry_attempts or 0 for row in rows) / total, 4) if total else None,
        "avg_execution_time_ms": latency_summary.get("mean_ms"),
        "p95_execution_time_ms": latency_summary.get("p95_ms"),
        "human_approval": {
            "approved": approved_events,
            "rejected": rejected_events,
            "approval_rate": _percent(approved_events, approved_events + rejected_events),
        },
        "workflows": {
            workflow: {
                "runs": bucket["runs"],
                "success_rate": _percent(bucket["successful"], bucket["runs"]),
                "failed_runs": bucket["failed"],
                "retry_attempts": bucket["retries"],
                "avg_execution_time_ms": _mean(bucket["latencies"]),
            }
            for workflow, bucket in sorted(workflow_breakdown.items())
        },
    }


def _provider_live(rows: list[AIWorkflowRun]) -> dict[str, Any]:
    total = len(rows)
    usage: dict[str, int] = {}
    fallback_runs = 0
    failed = 0
    latencies: list[float] = []
    tokens: list[int] = []
    for row in rows:
        name = row.provider or "unrecorded"
        usage[name] = usage.get(name, 0) + 1
        if row.fallback_used:
            fallback_runs += 1
        if row.status in FAILURE_STATUSES:
            failed += 1
        if isinstance(row.latency_ms, (int, float)):
            latencies.append(float(row.latency_ms))
        if isinstance(row.tokens, int):
            tokens.append(row.tokens)
    latency_summary = summarize_latencies(latencies) if latencies else {}
    cost = _estimate_cost(rows)
    return {
        "total_runs": total,
        "usage_counts": usage,
        "primary_runs": total - fallback_runs,
        "fallback_runs": fallback_runs,
        "fallback_rate": _percent(fallback_runs, total),
        "failure_rate": _percent(failed, total),
        "latency_ms": latency_summary or None,
        "tokens": {
            "recorded_runs": len(tokens),
            "total": sum(tokens) if tokens else None,
            "mean": _mean([float(value) for value in tokens]),
        },
        "estimated_cost": cost,
        "estimated_cost_available": cost is not None,
        "estimated_cost_note": (
            None if cost is not None else "No blended pricing configured (set LLM_COST_PER_MILLION_TOKENS JSON to estimate cost)."
        ),
    }


def _system_live(
    db: Session,
    rows: list[AIWorkflowRun],
    *,
    start: datetime | None,
    end: datetime | None,
) -> dict[str, Any]:
    material_query = select(Material)
    operation_query = select(AIOperation).where(AIOperation.kind == "bulk_index")
    if start is not None:
        material_query = material_query.where(Material.created_at >= start)
        operation_query = operation_query.where(AIOperation.created_at >= start)
    if end is not None:
        material_query = material_query.where(Material.created_at < end)
        operation_query = operation_query.where(AIOperation.created_at < end)
    materials = list(db.scalars(material_query).all())
    statuses = {status: 0 for status in ("processed", "partial", "empty", "unsupported", "failed")}
    for material in materials:
        statuses[material.status] = statuses.get(material.status, 0) + 1
    usable = statuses.get("processed", 0) + statuses.get("partial", 0)
    operations = list(db.scalars(operation_query).all())
    operation_statuses: dict[str, int] = {}
    durations: list[float] = []
    for operation in operations:
        operation_statuses[operation.status] = operation_statuses.get(operation.status, 0) + 1
        if operation.started_at and operation.finished_at:
            delta = operation.finished_at - operation.started_at
            durations.append(delta.total_seconds() * 1000)
    retrieval = _retrieval_live(rows)
    rerank = _rerank_live(rows)
    return {
        "ingestion": {
            "materials": len(materials),
            "statuses": statuses,
            "success_rate": _percent(usable, len(materials)),
        },
        "indexing": {
            "operations": len(operations),
            "statuses": operation_statuses,
            "completed": operation_statuses.get("completed", 0),
            "failed": operation_statuses.get("failed", 0),
            "cancelled": operation_statuses.get("cancelled", 0),
            "interrupted": operation_statuses.get("interrupted", 0),
            "avg_duration_ms": _mean(durations),
        },
        "embedding_generation_latency_ms": None,
        "embedding_note": "Embedding latency is not recorded separately; indexing duration is reported from bulk index operations.",
        "retrieval": {
            "recorded": retrieval["recorded"],
            "samples": retrieval["samples"],
            "avg_latency_ms": retrieval["avg_latency_ms"],
            "p95_latency_ms": retrieval["p95_latency_ms"],
            "cache_hit_rate": retrieval["cache_hit_rate"],
        },
        "rerank": rerank,
    }


def _generation_live(rows: list[AIWorkflowRun]) -> dict[str, Any]:
    total = len(rows)
    tokens = [row.tokens for row in rows if isinstance(row.tokens, int)]
    latencies = [float(row.latency_ms) for row in rows if isinstance(row.latency_ms, (int, float))]
    unavailable = sum(1 for row in rows if row.status == "unavailable")
    insufficient = sum(1 for row in rows if row.status == "insufficient")
    return {
        "total_runs": total,
        "unavailable_runs": unavailable,
        "insufficient_runs": insufficient,
        "avg_tokens": _mean([float(value) for value in tokens]),
        "avg_latency_ms": _mean(latencies),
        "faithfulness": None,
        "answer_relevance": None,
        "citation_correctness": None,
        "unsupported_claim_rate": None,
        "structured_output_validity": None,
        "note": "Live traces do not grade answer quality; see offline_evaluation generation results or run the live generation evaluation.",
    }


def build_live_metrics(
    db: Session,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    workflow: str | None = None,
    provider: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, "date_from must be on or before date_to.")
    query = select(AIWorkflowRun)
    start = _day_start(date_from) if date_from else None
    end = _day_start(date_to) + timedelta(days=1) if date_to else None
    if start is not None:
        query = query.where(AIWorkflowRun.created_at >= start)
    if end is not None:
        query = query.where(AIWorkflowRun.created_at < end)
    if workflow:
        query = query.where(AIWorkflowRun.workflow == workflow)
    if provider:
        query = query.where(AIWorkflowRun.provider == provider)
    if model:
        query = query.where(AIWorkflowRun.model == model)
    rows = list(db.scalars(query.order_by(AIWorkflowRun.created_at.desc())).all())
    workflows = sorted(
        value for value in db.scalars(select(AIWorkflowRun.workflow).distinct()).all() if value
    )
    providers = sorted(
        value for value in db.scalars(select(AIWorkflowRun.provider).distinct()).all() if value
    )
    models = sorted(
        value for value in db.scalars(select(AIWorkflowRun.model).distinct()).all() if value
    )
    return {
        "scope": "live_operational_metrics",
        "note": "Computed from recorded workflow runs, operations and approval events. Missing data is reported as null, never estimated.",
        "filters": {
            "date_from": date_from.isoformat() if date_from else None,
            "date_to": date_to.isoformat() if date_to else None,
            "workflow": workflow,
            "provider": provider,
            "model": model,
        },
        "options": {"workflows": workflows, "providers": providers, "models": models},
        "recorded_runs": len(rows),
        "has_data": bool(rows),
        "retrieval": _retrieval_live(rows),
        "generation": _generation_live(rows),
        "agent": _agent_live(db, rows, start=start, end=end),
        "provider": _provider_live(rows),
        "system": _system_live(db, rows, start=start, end=end),
    }


def build_dashboard(
    db: Session,
    *,
    request: Request | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    workflow: str | None = None,
    provider: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    auth = require_admin(request) if request is not None else {"mode": "direct"}
    for name, value in (("workflow", workflow), ("provider", provider), ("model", model)):
        if value is not None and len(value) > 120:
            raise HTTPException(400, f"{name} filter cannot exceed 120 characters.")
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "authorization": auth,
        "live_operational_metrics": build_live_metrics(
            db,
            date_from=date_from,
            date_to=date_to,
            workflow=workflow,
            provider=provider,
            model=model,
        ),
        "offline_evaluation": load_offline_evaluation(),
    }


__all__ = [
    "build_dashboard",
    "build_live_metrics",
    "load_offline_evaluation",
    "require_admin",
]
