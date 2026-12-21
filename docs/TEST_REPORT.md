# Instructor workflow verification

## Advanced AI engineering enhancements (Phase B) · 21 December 2026

Branch `feature/teachflow-ai-architecture-upgrade` (local, uncommitted; based on `main` at `4d8d46c`).

| Check | Result |
| --- | --- |
| `python -m pytest -q` (from `backend/`) | **148 backend tests passed** (120 earlier + 28 new in `test_ai_enhancements.py`), 2 warnings (upstream Pydantic V1 notice and local-Qdrant payload-index notice). |
| Migrations | Suite applies `0001`–`0020_ai_operations_tracing` to a fresh SQLite database and runs `alembic check`. Local dev DB migrated to `0020`. |
| New test coverage | Adaptive routing, query rewrite/expansion, compression budgets/dedupe/fallback, confidence levels/thresholds/validation caps, tracing/redaction/request ids, idempotent upload/understand/plan, async jobs/progress/cancel/retry/stale recovery, provider retries/fallback/capabilities/circuit breaker/concurrency/model selection, cache invalidation/TTL/key isolation, dashboard authorization/aggregation/isolation, enhancement evaluation metrics. |
| AI evaluation | `python scripts/evaluate_ai.py` regenerated [evaluation-results.md](evaluation-results.md) and `.json`. Phase B sections: fixed/adaptive/adaptive+compressed variants, 6/6 query optimization cases, 5/5 confidence cases (`calibrated=false`), compression check 651 → 47 estimated tokens with 1 duplicate removed, cache 12/12 hits. |
| Embedding / reranker | Local `BAAI/bge-m3` and cross-encoder were not cached, so results use the deterministic `hash@1:256` fallback and heuristic reranker; this is stated in the report. |
| Live LLM | Not run (`--live` requires a configured provider key); generation evaluation remains `not_run`. |
| Frontend | Existing workspace UI unchanged; new internal `GET /evaluation` dashboard verified in Chromium via `scripts/capture_screenshots.py`. Node frontend unit tests were not run because Node.js is not installed. |
| Remote branch | Not created: GitHub CLI is installed but not authenticated (`gh auth login` required). No commit, push or merge was performed. |

## AI architecture upgrade · 21 December 2026

Branch `feature/teachflow-ai-architecture-upgrade` (local, based on `main` at `4d8d46c`).

| Check | Result |
| --- | --- |
| `python -m pytest -q` (from `backend/`) | 120 backend tests passed (90 existing + 14 retrieval + 11 workflow + 5 evaluation). Two warnings: upstream Pydantic V1 notice and a local-Qdrant payload-index notice. |
| Migration | `0019_ai_architecture` verified earlier with `alembic upgrade head`, `alembic check` ("No new upgrade operations detected"), `alembic downgrade -1` and re-upgrade against a temporary SQLite database. |
| AI evaluation | `python scripts/evaluate_ai.py` wrote [evaluation-results.md](evaluation-results.md) and [evaluation-results.json](evaluation-results.json). Offline retrieval, guardrail (15/15) and workflow orchestration (5/5) checks ran; live generation was not run. |
| Embedding backend | The local `BAAI/bge-m3` model was not cached on the build machine, so the report records the deterministic `hash` fallback and heuristic reranker. Dense scores are not a measurement of `BAAI/bge-m3`. |
| Live LLM | Not exercised in this run; no provider key was configured. |
| Frontend | No frontend files were modified. The Node frontend suite was not run because Node.js is not installed on the build machine. |
| Remote branch | Not created: GitHub CLI is installed but not authenticated (`gh auth login` required). No commit, push or merge was performed. |

The synthetic HTTP/browser walkthrough and fixture server were kept compatible;
no existing route or response schema was removed.

## Instructor workflow updates

4 December 2026 · Branch `instructor-workflow-updates`, second pass from `0567288`.

| Check | Result |
| --- | --- |
| `python -m pytest -q` | 90 backend tests passed. One upstream Starlette TestClient deprecation warning. |
| `node --test frontend/tests/*.cjs` | 22 frontend tests passed. |
| Fresh database | Pytest runs `alembic upgrade head` and then `alembic check` against a temporary SQLite database. |
| Synthetic walkthrough | The HTTP and Chromium workflows exercised setup, graph edits, approvals, group progress, transcript review, assistant replies and navigation. |

The full backend and frontend suites ran after each change group. The final run used recorded model replies, simulated public-source responses and local SQLite. Live provider availability, live Brave results and assistive-technology behavior were outside this run.
