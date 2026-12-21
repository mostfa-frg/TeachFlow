# TeachFlow

TeachFlow helps one instructor plan a course, track each group's progress, review a transcript and prepare a follow-up. The presentation app runs on localhost with FastAPI, SQLite and the existing browser interface.

![TeachFlow dashboard](docs/images/01-dashboard.png)

> The screenshots in this README were captured from the built-in synthetic replay demo (`scripts/capture_screenshots.py`). The banner in each screenshot marks that recorded provider responses are being used; no live AI provider was called.

## Screens

| Course roadmap with session details | Materials and extracted source locations |
| --- | --- |
| ![Roadmap](docs/images/03-roadmap.png) | ![Materials](docs/images/02-materials.png) |

| Transcript review with verified evidence | Approvals and decision history |
| --- | --- |
| ![Transcript review](docs/images/04-session-review.png) | ![Approvals](docs/images/05-approvals.png) |

| Grounded AI assistant with sources | Suggestions with search-source switches |
| --- | --- |
| ![Assistant](docs/images/06-assistant.png) | ![Suggestions](docs/images/07-suggestions.png) |

## Local storage and AI privacy

TeachFlow is a local single-instructor MVP. Authentication is out of scope. Run it on localhost. Storage is SQLite only by default; SQLAlchemy also accepts `DATABASE_URL` for another relational database. Qdrant is an **optional** vector store — when enabled it receives material chunk vectors and metadata, while the relational database and FTS5 index remain the primary data store. When live AI is enabled, course text, transcripts and questions are sent to the configured LLM provider (OpenRouter by default, or OpenAI, Groq, Gemini, a compatible endpoint, or the legacy `LLM_API_KEY` mode) for the relevant task. API keys are read from the environment only and are never logged or returned by `/api/v1/ai/status`.

## Try the synthetic demonstration

From the repository root in Windows PowerShell, with Python installed, run the following commands.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python scripts/demo_walkthrough.py --serve
```

Open http://127.0.0.1:8000. The command creates a temporary database, applies migrations, loads the sample Python course, exercises the full API workflow and leaves the app open. The banner identifies recorded synthetic responses. Ctrl+C closes the demo and releases its temporary data. Use `--empty --serve` to perform the setup yourself.

## Run with persistent local data

```powershell
cd backend
python -m alembic upgrade head
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

This entry point stores local data under `backend/data`. Without provider credentials, roadmap generation returns 503, review and package editors offer manual drafting, and the Assistant shows locally retrieved references. Copy `.env.example` to `.env` in the repository root to configure the provider pipeline, embeddings, chunking, guardrails and observability.

Optional Qdrant vector store (Docker):

```sh
docker compose up -d qdrant
# then set QDRANT_URL=http://localhost:6333 in .env
```

Without `QDRANT_URL`/`QDRANT_PATH`, TeachFlow uses the existing SQLite/FTS5 retrieval path. See [AI architecture](docs/ai-architecture.md) for the migration, backfill, verification and rollback steps.

## Instructor workflow

1. Create a course and groups. Enter schedules directly or edit and confirm an ICS/CSV preview.
2. Upload materials and inspect extraction status and source locations.
3. Review the proposed sessions, edit topics and typed links, then approve the roadmap.
4. Switch between groups to update objectives, set target dates and open incomplete prerequisites.
5. Upload a synthetic TXT/MD transcript from session details. Review each quote and its reasoning, then approve the findings.
6. Edit and approve each follow-up item. Copy approved text when ready.
7. Open the Assistant in general chat, choose a course or group, or mention its name. Inspect references for course-specific answers. General chat allows 20 requests per client per minute.

## AI architecture upgrade

This branch adds a modern AI layer without replacing the relational database, changing the frontend design or removing existing API contracts.

![AI architecture](docs/images/architecture.svg)

### What was added

- **LangGraph workflows** for material understanding, roadmap generation, session planning, session debrief, teaching material, progress analysis and a human-approval interrupt graph. Each has typed state, named nodes, conditional edges, retries and structured outputs. See [workflows](docs/ai-architecture.md#9-langgraph-workflows-and-logical-agents).
- **LLM provider abstraction**: primary `openrouter` / `openai/gpt-oss-120b` with an optional independent `openai` / `gpt-4.1` fallback used only for transient failures after retries. Capability checks, retries, normalized errors and usage tracking are included; legacy `LLM_API_KEY` mode still works when `LLM_PROVIDER` is unset.
- **Optional Qdrant vector store** with named dense + BM25 sparse vectors, mandatory instructor/course filters, upload/delete hooks and `scripts/index_vectors.py` for status, backfill, verify and delete.
- **Embeddings and chunking**: `EMBEDDING_BACKEND=auto|sentence_transformers|hash|none` (`BAAI/bge-m3` by default, local-only with a deterministic hash fallback), batching, cache, dimension checks and model identity; structure/semantic/fixed chunking with parent-child context and transcript speaker/timestamp metadata.
- **Hybrid retrieval and reranking**: dense + sparse candidates, RRF fusion, deduplication, cross-encoder reranker with heuristic fallback, thresholds, context budget and explicit evidence states (`sufficient`, `low_confidence`, `insufficient_evidence`, `no_documents`).
- **Guardrails**: input length and prompt-injection checks (English and Arabic), instructor/course scope, embedded-instruction screening, exact citation verification, duration/objective checks, safe fallbacks and an idempotent human approval gate.
- **Observability and evaluation**: `WorkflowTrace` persisted to `ai_workflow_runs`, `GET /api/v1/ai/status`, `GET /api/v1/ai/runs`, optional LangSmith tracing and a reproducible evaluation harness.

### Workflows

![LangGraph workflows](docs/images/workflows.svg)

New additive endpoints under `/api/v1`:

| Endpoint | Purpose |
| --- | --- |
| `POST /courses/{course_id}/materials/{material_id}/understand` | Structured material understanding with verified citations |
| `POST /groups/{group_id}/sessions/{session_id}/plan` | Session plan checked against duration, objectives and evidence |
| `GET /groups/{group_id}/progress-analysis` | Deterministic progress metrics, alerts and suggested next session |
| `POST /approvals/requests`, `GET /approvals/requests/{id}`, `POST /approvals/requests/{id}/decision` | Human-in-the-loop approval gate backed by a LangGraph interrupt |
| `GET /ai/status`, `GET /ai/runs` | Configuration/health without secrets and recent workflow traces |
| `POST /courses/{course_id}/index-jobs`, `GET /ai/operations`, `GET /ai/operations/{id}`, `POST /ai/operations/{id}/cancel`, `POST /ai/operations/{id}/retry` | Idempotent background bulk-index operations with progress, cancellation, retry and startup recovery |
| `GET /ai/evaluation/dashboard` and `/evaluation` page | Internal live operational metrics separated from offline evaluation results, with filters and optional admin-token restriction |

### Evaluation

![AI evaluation dashboard](docs/images/08-evaluation-dashboard.png)

`python scripts/evaluate_ai.py` runs a reproducible offline evaluation (in-memory Qdrant retrieval, deterministic guardrail checks and scripted-stub workflow checks) and optionally `--live` generation when a provider is configured. It writes [docs/evaluation-results.md](docs/evaluation-results.md) and `docs/evaluation-results.json`. Every number is produced by the script; the report records which embedding backend and reranker actually ran. On the build machine the local `BAAI/bge-m3` and cross-encoder models were not cached, so the report states that the hash embedding fallback and heuristic reranker were used, and live generation is marked **not run**.

Open [/evaluation](http://127.0.0.1:8000/evaluation) for the internal AI evaluation dashboard. It shows live operational metrics computed from recorded workflow runs and operations (retrieval, generation, agents, providers, system health) with date/workflow/provider/model filters, and keeps them visually separate from the offline evaluation report. Set `TEACHFLOW_ADMIN_TOKEN` to require a token (`X-TeachFlow-Admin-Token`, `X-Admin-Token` or Bearer) for non-loopback access; leave it unset for localhost-only use. Missing measurements are shown as `—` rather than estimated.

### Advanced AI engineering enhancements

Phase B extends the AI layer without replacing PostgreSQL/SQLite, Qdrant or existing endpoints:

- **Adaptive retrieval** — deterministic query planning routes each request to a conceptual, keyword, transcript, parent-child, metadata-filtered or hybrid strategy, adjusting dense/sparse candidates, fusion, rerank depth and context budget without an extra LLM call.
- **Query rewriting and expansion** — resolves follow-up references from conversation history, expands short/multi-clause queries (English and Arabic), understands "what did we cover last time?" and skips exact keyword/identifier searches while preserving the original query.
- **Context compression** — removes overlapping chunks, extracts query-focused sentence windows and enforces token/character budgets while preserving source IDs, locators, page numbers and transcript timestamps; stored documents are never modified.
- **Evidence-based confidence** — combines retrieval relevance, reranker scores, supporting sources, diversity, coverage, contradictions and output validation into `high` / `medium` / `low` / `insufficient` levels with explicit actions. These bands are heuristic and explicitly **not calibrated probabilities**.
- **Tracing and observability** — each workflow records request id, graph, executed-node order, node latency, provider/model, tokens, retrieval and rerank details, retry/fallback/outage events and guardrail decisions; secrets, prompts and course content are redacted. `X-Request-ID` is propagated and echoed.
- **Idempotent execution** — optional `Idempotency-Key` on material upload, material understanding and session planning replays completed results, rejects conflicting payloads (`409`) and tracks attempts. Instructor-approved actions are never duplicated.
- **Asynchronous AI jobs** — bounded in-process background workers run bulk indexing with durable `ai_operations` rows, progress, cooperative cancellation, retry and startup recovery of interrupted jobs (no Celery/Redis required for this single-process deployment).
- **Provider error recovery** — exponential backoff with jitter, honored `Retry-After`, primary outage circuit breaker, concurrency limiting, capability-checked fallback (structured output, tool calling, context length), controlled capability errors and optional simpler model for simple tasks.
- **Performance and cost** — generation-aware TTL/LRU retrieval cache, duplicate-work avoidance, batch embeddings and token-aware context selection. Cache keys include embedding identity, instructor/course scope, filters, plan and index generation so invalidation follows source or permission changes.
- **Internal evaluation dashboard** — `GET /evaluation` + `GET /api/v1/ai/evaluation/dashboard` separate live operational metrics from offline evaluation results and restrict access with `TEACHFLOW_ADMIN_TOKEN` off loopback.

New additive endpoints: `POST /courses/{course_id}/index-jobs`, `GET /ai/operations`, `GET /ai/operations/{operation_id}`, `POST /ai/operations/{operation_id}/cancel`, `POST /ai/operations/{operation_id}/retry` and `GET /ai/evaluation/dashboard?date_from=&date_to=&workflow=&provider=&model=`.

### Verification and reference

- [AI architecture](docs/ai-architecture.md) — modules, providers, embeddings/chunking, Qdrant, hybrid retrieval, guardrails, workflows, observability, configuration, migration and rollback, plus Phase B adaptive retrieval, compression, confidence, idempotency, async jobs, provider reliability and dashboard
- [Evaluation results](docs/evaluation-results.md) — output of the latest `scripts/evaluate_ai.py` run including Phase B retrieval enhancement comparisons
- [Test report](docs/TEST_REPORT.md) — verification commands, results and limitations
- [Demo commands and manual browser checklist](docs/DEMO_WALKTHROUGH.md)
- [Project status](docs/PROJECT_STATUS.md) and [approved local scope](docs/product/MVP_SCOPE.md)
- [API outline, file formats and configuration](docs/development.md)
- [Engineering decisions](docs/DECISIONS.md) and [future plan](docs/FUTURE_PLAN.md)

On 21 December 2026, **148 backend tests** passed (90 existing + 14 retrieval + 11 workflow + 5 evaluation + 28 Phase B enhancement tests), including fresh SQLite migrations through `0020_ai_operations_tracing` and an Alembic schema comparison. The internal `/evaluation` dashboard was verified in Chromium and captured as `docs/images/08-evaluation-dashboard.png`. The Node frontend suite was not run on the build machine because Node.js is not installed there. In the offline evaluation, local `BAAI/bge-m3` and cross-encoder models were not cached, so retrieval numbers use the deterministic hash embedding fallback and heuristic reranker; live generation is marked not run. No commit, push or merge was performed, and no remote branch was created because GitHub CLI is not authenticated.

From the repository root, run the backend and frontend suites with these commands. Chromium setup and commands are in the walkthrough.

```sh
python -m pytest -q
node --test frontend/tests/roadmap-layout.test.cjs frontend/tests/session-graph.test.cjs frontend/tests/workspace.test.cjs
```

To regenerate the README screenshots from the replay demo:

```sh
python scripts/capture_screenshots.py
```

In the empty demo, Generate roadmap builds a local outline from the current course
details and uploaded passages. This mode uses up to five passages per file and
labels the result as an offline outline. The seeded walkthrough still uses its
recorded Python plan. To generate a live AI proposal, configure the provider in
the repository-root `.env` and use the persistent local server commands above.

## Transcript imports

In an approved session, **Session transcripts** accepts TXT, MD, VTT and SRT.
Subtitle exports retain timestamps. Set `TRANSCRIPT_WATCH_DIR` to import
exports automatically as local review drafts. The session screen shows the
required subfolder. See [setup and API details](docs/development.md#local-transcript-inbox).

Open [/timing](http://127.0.0.1:8000/timing) on the same TeachFlow origin to compare local workflow durations with your own timed manual baseline. Setup runs from opening a new draft through submitting materials. Roadmap generation and approval are separate intervals. Transcript and package timings run from draft creation through approval, including any time away from the app. Assistant timing runs from submission through the response. The report records completed browser workflows and stores durations only.

Material uploads are indexed in SQLite FTS5. For vector retrieval, set `QDRANT_URL`/`QDRANT_PATH` to enable the optional Qdrant hybrid index; embeddings come from `BAAI/bge-m3` when the model is available locally, otherwise a deterministic hash backend is used and reported. Retrieval merges dense and lexical ranks with RRF and reranks when a model is available, falling back to the existing SQLite/FTS5 search when Qdrant is unavailable.

## Suggestions and assistant tools

Open **Suggestions** to add a technology, topic or blog. Choose **Show all interests** to see saved entries. Hover over an entry or focus its × button to remove it. TeachFlow saves them for the local instructor across courses and restarts.

Use the GitHub Trending, Brave Search and Keenable Search switches at the top of Suggestions. Your choices are saved across courses and sessions. All three start off in the default installation. Brave Search also requires `BRAVE_SEARCH_API_KEY` and sends only the instructor-entered public focus topics. Keenable uses `KEENABLE_API_KEY` to search those same public interests and returns titles, links and short excerpts for Suggestions. Restart TeachFlow after changing the project `.env`. Configure reviewed RSS/Atom feeds in `config/suggestion_sources.json`. Generating suggestions sends the course context, including group progress and approved coverage evidence, to your configured model. Approving an insertion or content addition edits the shared active plan for all groups. Later items are retained for planning.
