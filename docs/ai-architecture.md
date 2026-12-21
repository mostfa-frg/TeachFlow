# TeachFlow AI Architecture

This document describes the AI architecture added on branch
`feature/teachflow-ai-architecture-upgrade`. It is written against the actual
repository (`main` at `4d8d46c`), not the hypothetical "PostgreSQL + pgvector +
existing LangGraph" stack in the original brief.

## 1. Design rules

- **Relational database stays primary.** SQLite (or `DATABASE_URL`) and the
  existing FTS5 index remain the source of truth for courses, roadmaps,
  approvals, materials and reviews. Qdrant is an optional, additive vector store;
  no existing table, column, vector or row is deleted.
- **Instructor owns decisions.** AI proposes; the instructor approves. Roadmaps,
  transcript findings, follow-up packages, suggestions and session descriptions
  keep their draft → approved flow and approval history.
- **No student accounts, no new infrastructure.** No Redis, Celery, auth or
  microservices. The FastAPI modular monolith and the browser UI are unchanged
  in behavior.
- **Deterministic validation around the model.** Pydantic schemas, quote
  verification, duration/objective checks, roadmap graph validation and
  retrieval isolation run in code, not in prompts.
- **Safe degradation.** Without provider credentials everything falls back to
  the existing offline/manual flows; without Qdrant retrieval uses the existing
  SQLite path; without the local embedding model a deterministic hash backend
  is used and reported as such.
- **No fabricated evaluation results.** Every number in
  [evaluation-results.md](evaluation-results.md) is produced by
  `scripts/evaluate_ai.py` and the backend used is recorded in the report.

### Note on the brief

The original brief mentions PostgreSQL with pgvector and an existing LangGraph
implementation. The inspected repository uses **SQLite + FTS5** with optional
local sentence-transformers embeddings stored inside the FTS table, and
`backend/app/graph.py` is a typed session-graph validator, not LangGraph. The
upgrade therefore adapts the goals of the brief to the real codebase:

- LangGraph is introduced in `backend/app/ai/` and wired into existing HTTP
  contracts without breaking them.
- Qdrant is optional and additive (`docker-compose.yml` provides a server).
- PostgreSQL remains supported only as an optional `DATABASE_URL`; no migration
  to PostgreSQL is performed.

## 2. Module layout

```text
backend/app/
  ai_api.py                 new /api/v1 endpoints for workflows, approvals, status, runs
  ai/
    config.py               env-driven settings (embedding, chunking, qdrant, retrieval, guardrails, observability)
    embeddings.py           SentenceTransformer/auto/hash/none backends, batching, cache, identity, dimension checks
    local_models.py         fast HuggingFace cache detection and offline env guards
    chunking.py             structure / semantic / fixed strategies, parent-child context, transcript cues
    guardrails.py           input, retrieval, citation and plan checks plus safe fallbacks
    observability.py        WorkflowTrace, trace_workflow, recent_runs, optional LangSmith status
    prompts.py              versioned system/user instructions for each workflow
    schemas.py              Pydantic structured outputs (understanding, plan, debrief, material, ...)
    agents/__init__.py      six logical agents, each backed by one explicit graph
    providers/
      base.py               ProviderConfig, capabilities, error taxonomy, transient classification
      registry.py           env resolution for primary/fallback providers and provider catalog
      openai_compat.py      httpx adapter: chat completions / responses, JSON schema, tool calls, retries
      service.py            LLMService: ordered primary -> fallback, usage history, status()
    retrieval/
      qdrant_store.py       named dense + sparse vectors, payload filters, health, collection schema
      sparse.py             BM25 sparse encoder for Qdrant sparse vectors
      reranker.py           CrossEncoderReranker + deterministic HeuristicReranker fallback
      hybrid.py             HybridRetriever: dense + sparse + RRF fusion, dedup, rerank, thresholds
      indexing.py           upload/delete hooks, best-effort indexing, backfill/verify/delete helpers
    workflows/
      common.py             run_structured, graph invocation, checkpointer helper, error types
      material_understanding.py
      roadmap.py
      session_planning.py
      debrief.py
      teaching_material.py
      progress.py
      approval.py
    evaluation/
      dataset.py            synthetic labelled retrieval queries, guardrail cases, progress scenario
      metrics.py            precision/recall/MRR/nDCG and latency percentiles
      runner.py             retrieval/guardrail/workflow/live-generation evaluation and Markdown report
  migrations/versions/
    0019_ai_architecture.py additive columns on material_chunks + ai_workflow_runs table
```

## 3. Architecture overview

```mermaid
flowchart LR
  subgraph UI["Browser UI (unchanged)"]
    F["frontend/ (vanilla JS)"]
  end
  subgraph API["FastAPI modular monolith"]
    R["app/api/v1/router.py<br/>existing routes"]
    A["app/ai_api.py<br/>new workflow routes"]
    AS["app/assistant.py<br/>grounded assistant"]
    PL["app/planning.py<br/>durable roadmap jobs"]
    RV["app/review.py<br/>debrief + package"]
  end
  subgraph WF["LangGraph workflows (app/ai/workflows)"]
    G1["material_understanding"]
    G2["roadmap"]
    G3["session_planning"]
    G4["debrief / teaching_material"]
    G5["progress"]
    G6["approval (interrupt)"]
  end
  subgraph AI["AI services"]
    P["providers/<br/>primary -> fallback"]
    E["embeddings.py"]
    C["chunking.py"]
    H["retrieval/hybrid.py"]
    Q["retrieval/qdrant_store.py"]
    GR["guardrails.py"]
    OB["observability.py"]
  end
  DB[("Relational DB<br/>SQLite/PostgreSQL<br/>+ FTS5")]
  QD[("Qdrant (optional)<br/>dense + sparse vectors")]
  LLM["OpenRouter<br/>openai/gpt-oss-120b<br/>or configured provider"]
  FB["OpenAI gpt-4.1<br/>optional fallback"]
  LS["LangSmith<br/>(optional)"]

  F --> R --> WF
  F --> A --> WF
  R --> PL --> G2
  R --> RV --> G4
  R --> AS --> H
  A --> G1 & G3 & G5 & G6
  WF --> P --> LLM
  P -. transient failures .-> FB
  WF --> GR
  RV --> H
  AS --> H
  H --> Q --> QD
  H --> E
  H -. disabled / error .-> DB
  C --> DB
  WF --> OB --> DB
  OB -. optional traces .-> LS
  R --> DB
  A --> DB
```

## 4. LLM provider abstraction

`backend/app/ai/providers/` replaces ad-hoc provider pools with one explicit
pipeline while keeping the legacy `LLM_API_KEY` mode working when
`LLM_PROVIDER` is unset.

- **Primary**: `LLM_PROVIDER=openrouter`, `LLM_MODEL=openai/gpt-oss-120b`,
  `OPENROUTER_API_KEY`. Any of `openai`, `groq`, `gemini` or `compat` is also
  supported.
- **Fallback**: `FALLBACK_LLM_PROVIDER=openai`, `FALLBACK_LLM_MODEL=gpt-4.1`,
  `OPENAI_API_KEY`. `LLMService` uses the fallback **only** for transient
  failures (timeout, connection error, 429, 5xx) after primary retries are
  exhausted. Authentication errors, invalid requests, schema failures and other
  non-retryable errors never trigger the fallback.
- **Capabilities**: `capabilities_for(provider, model)` decides whether JSON
  schema output, tool calls and reasoning effort are available; unsupported
  options are dropped instead of sent.
- **Structured output**: JSON Schema from Pydantic models; optional
  `responses` and `chat_completions` API styles; JSON repair for truncated
  envelopes where the provider supports it.
- **Retries**: bounded retries with exponential backoff and
  `Retry-After` handling, using `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES`,
  `LLM_RETRY_BACKOFF_SECONDS`, `LLM_RETRY_AFTER_CAP_SECONDS`.
- **Telemetry**: per-call `LLMCallRecord` history (provider, model, role,
  attempts, latency, usage, error category), exposed without secrets through
  `GET /api/v1/ai/status`.
- **Secrets**: only read from the environment; never logged or returned.
  `.env.example` lists every variable with empty keys.

## 5. Embeddings and chunking

**Embeddings** (`app/ai/embeddings.py`):

- Backends: `EMBEDDING_BACKEND=auto | sentence_transformers | hash | none`.
  `auto` uses a locally available sentence-transformers model (`BAAI/bge-m3` by
  default, or `TEACHFLOW_EMBEDDING_MODEL`) and otherwise the deterministic
  `hash` backend.
- Local-only by default: `EMBEDDING_LOCAL_FILES_ONLY=true` and
  `EMBEDDING_ALLOW_DOWNLOAD=false` mean no network access during model loading.
  `local_models.py` checks the HuggingFace cache layout before importing
  sentence-transformers so an uncached model returns immediately instead of
  hanging on network checks.
- Batching (`EMBEDDING_BATCH_SIZE`), long-input truncation
  (`EMBEDDING_MAX_CHARS`), an LRU result cache (`EMBEDDING_CACHE_SIZE`),
  L2-normalized vectors, optional dimension pin (`EMBEDDING_DIMENSION`) with
  mismatch rejection, and identity metadata (`backend`, model, dimension,
  version) used to prevent mixing incompatible vectors.
- Model versions map to distinct Qdrant collection names, so switching models
  requires re-indexing into a new collection instead of mixing vectors.

**Chunking** (`app/ai/chunking.py`):

- `CHUNKING_STRATEGY=structure | semantic | fixed | transcript`.
- `structure` keeps the legacy Markdown-heading / page / sentence-boundary
  behavior and locators (`Chars a–b`, `Heading, lines a–b`, `Page N, chars a–b`)
  byte-for-byte, with configurable `CHUNK_SIZE`, `CHUNK_OVERLAP`,
  `CHUNK_MIN_SIZE`, `CHUNK_MAX_SIZE`.
- `semantic` splits on sentence-embedding similarity threshold
  (`SEMANTIC_CHUNK_THRESHOLD`); `fixed` uses a sliding window.
- **Hierarchical parent-child**: with `PARENT_CHILD_RETRIEVAL=true`, child
  chunks store a `parent_id` and `parent_text` (bounded by
  `PARENT_CONTEXT_CHARS`) so retrieval can return focused children with parent
  context. New nullable columns on `material_chunks` store this metadata.
- **Transcripts**: VTT/SRT cues are parsed into speaker/start_ms/end_ms
  metadata and grouped by time and speaker; DOCX/TXT paragraphs keep offsets.
- `ingestion.document_chunks()` delegates to this module so existing callers
  and locators are unchanged.

## 6. Qdrant vector store (optional)

- Enabled only when `QDRANT_URL` (e.g. `http://localhost:6333` from
  `docker-compose.yml`) or `QDRANT_PATH` is set **and** `QDRANT_ENABLED=true`.
  Otherwise `qdrant.enabled` is false and all retrieval uses the existing
  SQLite/FTS5 path.
- Collection schema: named dense vector (`QDRANT_DENSE_VECTOR`, default
  `dense`, dimension from the embedding service) and named sparse vector
  (`QDRANT_SPARSE_VECTOR`, default `sparse`, BM25).
- Payload metadata: `instructor_id`, `course_id`, `material_id`, `document_id`,
  `chunk_id`, `source_type`, `source_file`, `locator`, `section_title`,
  `content_type`, speaker and timestamps for transcript chunks.
- **Isolation**: every query carries mandatory `instructor_id` and `course_id`
  filters; there is no API that returns points from another instructor or
  course. The instructor id comes from `TEACHFLOW_INSTRUCTOR_ID` (local
  single-instructor MVP).
- **Indexing hooks**: material upload indexes chunks best-effort after the
  relational write; material/course deletion removes the corresponding Qdrant
  points. Failures are logged and never block the SQLite flow.
- **Backfill and verification** (`scripts/index_vectors.py`):
  `status`, `backfill [--course-id ID]`, `verify [--course-id ID]`,
  `delete --course-id ID`. Backfill reads chunks from the relational database
  and upserts them; it does not modify SQLite. Verification compares indexed
  points against relational chunks.
- **Rollback**: disable Qdrant by removing `QDRANT_URL`/`QDRANT_PATH` or setting
  `QDRANT_ENABLED=false`; TeachFlow immediately uses SQLite again and no
  relational data was changed. `delete --course-id` removes only Qdrant points.
- The migration `0019_ai_architecture` is additive and reversible with
  `alembic downgrade -1`; it adds nullable metadata columns to
  `material_chunks` and creates `ai_workflow_runs`.

## 7. Hybrid retrieval and reranking

`app/ai/retrieval/hybrid.py` implements:

1. **Dense** search over Qdrant dense vectors (when enabled).
2. **Sparse** BM25 search over Qdrant sparse vectors (when enabled).
3. **RRF fusion** (`RETRIEVAL_RRF_K`) of the two candidate lists with
   de-duplication and optional per-document cap (`RETRIEVAL_MAX_PER_DOCUMENT`).
4. **Reranking** with a cross-encoder (`RERANKER_MODEL`,
   `BAAI/bge-reranker-v2-m3`, local-only by default) when available, otherwise
   the deterministic `HeuristicReranker`. The report always records which
   reranker was actually used.
5. **Thresholds and evidence states**: `RETRIEVAL_MIN_SCORE` drops weak
   results; `RETRIEVAL_LOW_CONFIDENCE_SCORE` marks weak-but-present evidence.
   The result exposes `status` = `sufficient | low_confidence |
   insufficient_evidence | no_documents`, plus a bounded context
   (`RETRIEVAL_MAX_CONTEXT_CHARS`) and attribution labels (`label`, `locator`,
   `source_file`).
6. **Fallback**: `retrieve_hybrid_sources()` returns `None` when Qdrant is
   disabled or unavailable, and callers use the existing SQLite retrieval
   (`assistant.retrieve`, `ranked_chunks`).

Module boundaries: `qdrant_store.py` (storage), `sparse.py` (BM25),
`reranker.py` (ranking), `hybrid.py` (orchestration), `indexing.py` (lifecycle
hooks and CLI helpers). They can be tested and replaced independently.

Phase B extends this pipeline with deterministic adaptive query planning,
query rewriting/expansion, overlapping-context compression, evidence-based
confidence levels and a TTL/LRU retrieval cache. See
[section 16](#16-adaptive-retrieval-query-rewriting-compression-and-confidence).

## 8. Guardrails

`app/ai/guardrails.py` provides deterministic checks used by workflows and the
assistant. Each check records its decision in the active `WorkflowTrace`.

| Stage | Checks |
| --- | --- |
| Input | Pydantic request schemas (`extra="forbid"`), empty/oversized question or transcript limits (`GUARDRAIL_MAX_*`), prompt-injection and jailbreak patterns in English and Arabic (`GUARDRAIL_BLOCK_PROMPT_INJECTION`), course/group/material ownership checks and 404/422 responses |
| Retrieval | Mandatory instructor/course filters (`check_source_scope`), source truncation (`GUARDRAIL_MAX_SOURCE_CHARS`), detection of instruction-like text embedded in course materials (`screen_sources`; flagged in warnings by default, optionally dropped with `GUARDRAIL_BLOCK_SUSPICIOUS_CHUNKS=true`), explicit insufficient-evidence states |
| Output | Pydantic validation of structured outputs, exact-quote citation verification (`verify_citations`), plan duration budget (`check_plan_duration`), objective presence (`check_objectives`), roadmap graph validation (cycles, references, citations), safe fallbacks (`safe_fallback`) and bounded retries with feedback |
| Human in the loop | `approval` graph uses LangGraph `interrupt()` / `Command(resume=...)`; approval requests pause in `awaiting_approval` until an explicit decision; decisions are idempotent and recorded in `ApprovalEvent` |
| Security | API keys only from env, never echoed (`GET /ai/status` reports presence only), sanitized error messages, no secrets in workflow traces or logs, course data sent only to the configured provider |

## 9. LangGraph workflows and logical agents

Every workflow is an explicit `StateGraph` with a typed `TypedDict` state,
named nodes, conditional edges, bounded retries, structured Pydantic output,
error handling and a `WorkflowTrace`. They are exposed both as functions and
through six logical agents in `app/ai/agents/__init__.py`
(`CourseUnderstandingAgent`, `RoadmapAgent`, `SessionPlanningAgent`,
`SessionDebriefAgent`, `TeachingMaterialAgent`, `ProgressAlertAgent`).

| Workflow | Graph nodes | Retry / HITL | Wired into |
| --- | --- | --- | --- |
| Material understanding | `validate_input → generate → verify` (retry edge `verify → generate`) | up to 2 attempts with validation feedback; invalid → `status=invalid` (HTTP 502) | `POST /courses/{course}/materials/{material}/understand`; `CourseUnderstandingAgent` |
| Roadmap generation | `generate → validate` (retry edge back to `generate` on schema/graph/citation failure) | up to 2 attempts with feedback; raises `InvalidRoadmap` at the limit to preserve the existing contract | existing `POST /courses/{course}/roadmaps/generate` via `planning.py`; `RoadmapAgent` |
| Session planning | `validate_input → generate → verify` | duration/objective/citation checks with feedback and retry | `POST /groups/{group}/sessions/{session}/plan`; `SessionPlanningAgent` |
| Session debrief | `validate_input → generate` | input guards, quote verification in existing review service | `POST /groups/{group}/sessions/{session}/reviews`; `SessionDebriefAgent` |
| Teaching material | `validate_input → generate` | input guards + schema validation | `POST /reviews/{id}/package`; `TeachingMaterialAgent` |
| Progress & alert | `validate_input → analyze → finalize` | deterministic rules only (no LLM call) | `GET /groups/{group}/progress-analysis`; `ProgressAlertAgent` |
| Approval gate | `approval_gate → finalize` | `interrupt()` pauses; `resolve_approval` resumes with approve/reject; idempotent repeat decision | `POST /approvals/requests`, `GET /approvals/requests/{id}`, `POST /approvals/requests/{id}/decision` |

```mermaid
flowchart TD
  S((START)) --> VI[validate_input]
  VI -->|guardrail violation| E((END))
  VI --> G[generate]
  G --> V[verify / validate]
  V -->|ok| E
  V -->|retry feedback, attempts left| G
  V -->|attempts exhausted| E

  S2((START)) --> AG[approval_gate<br/>interrupt]
  AG -->|resume approved| F[finalize]
  AG -->|resume rejected| F
  F --> E2((END))
```

Checkpointing uses LangGraph `MemorySaver`. For approval requests, the
`thread_id` returned by `POST /approvals/requests` identifies the paused
interrupt and lets a later decision resume it. Approved session-description
requests are applied by the API (`session.description`) and recorded as an
`ApprovalEvent`; nothing is applied without an explicit decision.

## 10. New API endpoints

All routes are additive and live under `/api/v1`.

| Method & path | Purpose |
| --- | --- |
| `POST /courses/{course_id}/materials/{material_id}/understand` | Structured summary, concepts, objectives, prerequisites and verified citations for a material |
| `POST /groups/{group_id}/sessions/{session_id}/plan` | Session plan validated against duration, objectives and evidence; `requires_approval` is true |
| `GET /groups/{group_id}/progress-analysis?as_of=YYYY-MM-DD` | Deterministic progress metrics, overdue/missing-prerequisite alerts and suggested next session |
| `POST /approvals/requests` (202) | Create a human-approval request; pauses in `awaiting_approval` |
| `GET /approvals/requests/{thread_id}` | Current approval status |
| `POST /approvals/requests/{thread_id}/decision` | Approve or reject; applies the change and writes approval history |
| `GET /ai/status` | Provider, embedding, Qdrant, retrieval, chunking, guardrail, observability and workflow capabilities without secrets |
| `GET /ai/runs?workflow=&limit=20` | Recent workflow runs with steps, guardrails, latency, tokens, fallback usage and errors |
| `POST /courses/{course_id}/index-jobs` (202) | Queue an idempotent background bulk-index operation (`Idempotency-Key` optional) |
| `GET /ai/operations?kind=&status=&course_id=&limit=` | List durable AI operations with status, progress, attempts and results |
| `GET /ai/operations/{operation_id}` | Operation status, progress, result or normalized error |
| `POST /ai/operations/{operation_id}/cancel` | Cooperative cancellation request for a queued or running operation |
| `POST /ai/operations/{operation_id}/retry` (202) | Safely retry a failed, cancelled or interrupted operation |
| `GET /ai/evaluation/dashboard?date_from=&date_to=&workflow=&provider=&model=` | Internal live operational metrics separated from offline evaluation results; requires `TEACHFLOW_ADMIN_TOKEN` off loopback |

`POST /courses/{course_id}/materials`, `POST .../understand` and
`POST /groups/{group_id}/sessions/{session_id}/plan` also accept an optional
`Idempotency-Key` header. Reusing a key with the same payload replays the
stored response; reusing it with a different payload returns `409`.

## 11. Observability

- `WorkflowTrace` collects steps (with status, latency and details), guardrail
  decisions, provider/model, tokens, fallback usage, latency and errors.
- `trace_workflow(name, db=...)` is a context manager that always finalizes the
  trace, logs a structured JSON line to the `teachflow.ai` logger, and persists
  an `AIWorkflowRun` row when `TEACHFLOW_AI_PERSIST_RUNS=true` (default).
- `GET /ai/runs` exposes recent runs; `GET /ai/status` exposes configuration
  and health.
- Optional LangSmith tracing is off by default and enabled only when
  `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` are set
  (`LANGSMITH_PROJECT`, `LANGCHAIN_TRACING_V2`/`LANGCHAIN_API_KEY` aliases are
  recognized).
- Phase B adds correlation ids, graph names, executed-node order, retrieval and
  rerank records, retry/fallback events, outage events and sanitized spans.
  HTTP responses echo a sanitized `X-Request-ID` (accepted from `X-Request-ID`
  or `X-Correlation-ID`). Secrets, prompts and raw course content are replaced
  with `[redacted]` before logs or `ai_workflow_runs` writes.

## 12. Evaluation

`scripts/evaluate_ai.py` runs a reproducible evaluation and writes
`docs/evaluation-results.json` and `docs/evaluation-results.md`:

- **Retrieval**: a synthetic labelled dataset (`app/ai/evaluation/dataset.py`,
  13 chunks across 2 courses, 12 queries including Arabic, transcript and an
  out-of-scope query) indexed into an in-memory Qdrant collection. It compares
  `sparse_only`, `dense_only`, `hybrid_rrf` and `hybrid_rerank` on
  Precision@k, Recall@k, MRR, nDCG@k, evidence-status accuracy, isolation
  violations and latency percentiles. The report records which embedding
  backend and reranker were actually used.
- **Guardrails**: deterministic checks for benign/injection/oversized input,
  embedded instructions, exact citations, duration budgets and empty
  objectives.
- **Workflows**: five orchestration cases using a scripted stub generator
  (material retry and invalid handling, session-plan retry over budget, progress
  rules, approval interrupt/resume/repeat/reject). The report labels these as
  control-flow checks, not model quality.
- **Live generation**: not run unless `--live` is passed and a provider is
  configured. When run, it calls the configured provider for material
  understanding and session planning and records results.
- **Retrieval enhancements (Phase B)**: the same run also evaluates
  `fixed_baseline`, `adaptive` and `adaptive_compressed` variants on the
  labelled dataset, six deterministic EN/AR query-optimization cases, five
  confidence-classification cases (explicitly `calibrated=false`), a synthetic
  long-passage compression check, and a repeat-query cache check. The report
  labels short-fixture dataset token ratios separately from the long-passage
  compression check.

Offline run on 2026-12-21 (see [evaluation-results.md](evaluation-results.md)):
the local `BAAI/bge-m3` model was not cached on the build machine, so the
deterministic hash embedding fallback and heuristic reranker were used and the
report says so explicitly. Re-run on a host with the models cached to measure
real embeddings and cross-encoder reranking. Live generation was `not_run`.

## 13. Tests

Mocked tests cover the new modules and keep all existing API contracts
unchanged:

| File | Focus |
| --- | --- |
| `backend/tests/test_ai_retrieval.py` | Chunking strategies and legacy locators, transcript cues, embeddings identity/cache/dimension, Qdrant store isolation, hybrid retrieval, reranking, backfill/verify/delete |
| `backend/tests/test_ai_workflows.py` | Input/retrieval/output guardrails, roadmap retry with feedback, material understanding retry/invalid/unavailable, session-plan validation and retries, progress analysis, approval interrupt/resume/idempotency, `/ai/status` secret safety, assistant injection rejection |
| `backend/tests/test_ai_evaluation.py` | Metric bounds, dataset integrity, offline evaluation report structure, Markdown rendering, `not_run` without provider |
| `backend/tests/test_ai_enhancements.py` | Adaptive routing, query rewriting/expansion, compression, confidence bands and caps, tracing/redaction and request ids, idempotent upload/understand/plan, async jobs and stale recovery, provider retries/fallback/capabilities/circuit breaker/concurrency/simple model, cache invalidation/TTL/keys, dashboard authorization/aggregation/isolation, enhancement evaluation metrics |

Run from the repository root:

```sh
python -m pytest -q
```

On 2026-12-21 the backend suite passed **148 tests** (120 earlier + 28 Phase B
enhancement tests) including fresh SQLite migrations through
`0020_ai_operations_tracing` and an Alembic `check` comparison. The Node
frontend suite requires Node.js, which was not installed on the build machine;
the evaluation dashboard was verified in Chromium via
`scripts/capture_screenshots.py`.

## 14. Configuration reference

All variables are documented with defaults in [`.env.example`](../.env.example).
Summary of groups added by this upgrade:

| Group | Variables |
| --- | --- |
| Provider pipeline | `LLM_PROVIDER`, `LLM_MODEL`, `<PROVIDER>_API_KEY`, `LLM_PROVIDER_API_KEY`, `<PROVIDER>_BASE_URL`, `LLM_API_STYLE`, `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES`, `LLM_RETRY_BACKOFF_SECONDS`, `LLM_RETRY_AFTER_CAP_SECONDS`, `LLM_REASONING_EFFORT`, `OPENROUTER_SITE_URL`, `OPENROUTER_APP_NAME` |
| Fallback provider | `FALLBACK_LLM_PROVIDER`, `FALLBACK_LLM_MODEL`, `FALLBACK_LLM_API_KEY`, `FALLBACK_LLM_BASE_URL`, `FALLBACK_LLM_TIMEOUT_SECONDS`, `FALLBACK_LLM_MAX_RETRIES`, `FALLBACK_LLM_REASONING_EFFORT`, `FALLBACK_LLM_API_STYLE` |
| Legacy mode | `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_STYLE` (used only when `LLM_PROVIDER` is blank) |
| Embeddings | `EMBEDDING_BACKEND`, `EMBEDDING_MODEL`, `TEACHFLOW_EMBEDDING_MODEL`, `EMBEDDING_DIMENSION`, `EMBEDDING_BATCH_SIZE`, `EMBEDDING_MAX_CHARS`, `EMBEDDING_CACHE_SIZE`, `EMBEDDING_LOCAL_FILES_ONLY`, `EMBEDDING_ALLOW_DOWNLOAD`, `HASH_EMBEDDING_DIMENSION` |
| Chunking | `CHUNKING_STRATEGY`, `CHUNK_SIZE`, `CHUNK_OVERLAP`, `CHUNK_MIN_SIZE`, `CHUNK_MAX_SIZE`, `PARENT_CHILD_RETRIEVAL`, `PARENT_CONTEXT_CHARS`, `SEMANTIC_CHUNK_THRESHOLD` |
| Qdrant | `QDRANT_URL`, `QDRANT_API_KEY`, `QDRANT_PATH`, `QDRANT_COLLECTION`, `QDRANT_ENABLED`, `QDRANT_TIMEOUT_SECONDS`, `TEACHFLOW_INSTRUCTOR_ID`, `QDRANT_DENSE_VECTOR`, `QDRANT_SPARSE_VECTOR` |
| Retrieval & rerank | `RETRIEVAL_TOP_K`, `RETRIEVAL_CANDIDATE_K`, `RETRIEVAL_RRF_K`, `RETRIEVAL_MIN_SCORE`, `RETRIEVAL_LOW_CONFIDENCE_SCORE`, `RETRIEVAL_MAX_CONTEXT_CHARS`, `RETRIEVAL_MAX_PER_DOCUMENT`, `RETRIEVAL_DENSE_ENABLED`, `RETRIEVAL_SPARSE_ENABLED`, `RERANKER_ENABLED`, `RERANKER_MODEL`, `RERANKER_TOP_N`, `RERANKER_MAX_LENGTH`, `RERANKER_ALLOW_DOWNLOAD` |
| Guardrails | `GUARDRAIL_MAX_QUESTION_CHARS`, `GUARDRAIL_MAX_TRANSCRIPT_CHARS`, `GUARDRAIL_MAX_SOURCE_CHARS`, `GUARDRAIL_BLOCK_PROMPT_INJECTION`, `GUARDRAIL_CONTEXT_MARKERS`, `GUARDRAIL_BLOCK_SUSPICIOUS_CHUNKS` |
| Observability | `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGCHAIN_TRACING_V2`, `LANGCHAIN_API_KEY`, `LANGSMITH_PROJECT`, `TEACHFLOW_AI_PERSIST_RUNS` |
| Provider reliability (Phase B) | `LLM_RETRY_JITTER_SECONDS`, `LLM_OUTAGE_THRESHOLD`, `LLM_OUTAGE_COOLDOWN_SECONDS`, `LLM_MAX_CONCURRENCY`, `LLM_CONCURRENCY_TIMEOUT_SECONDS`, `LLM_SIMPLE_MODEL` |
| Advanced retrieval (Phase B) | `ADAPTIVE_RETRIEVAL_ENABLED`, `QUERY_REWRITE_ENABLED`, `QUERY_EXPANSION_ENABLED`, `QUERY_MAX_VARIANTS`, `CONTEXT_COMPRESSION_ENABLED`, `RETRIEVAL_MAX_CONTEXT_TOKENS`, `CONTEXT_DEDUPE_OVERLAP`, `CONTEXT_COMPRESSION_MIN_CHARS`, `CONFIDENCE_HIGH_THRESHOLD`, `CONFIDENCE_MEDIUM_THRESHOLD`, `CONFIDENCE_LOW_THRESHOLD`, `RETRIEVAL_CACHE_ENABLED`, `RETRIEVAL_CACHE_TTL_SECONDS`, `RETRIEVAL_CACHE_SIZE` |
| Jobs and dashboard (Phase B) | `AI_JOBS_MAX_WORKERS`, `TEACHFLOW_ADMIN_TOKEN`, `TEACHFLOW_EVALUATION_RESULTS`, `LLM_COST_PER_MILLION_TOKENS` |

## 15. Migration, compatibility and rollback

- `backend/migrations/versions/0019_ai_architecture.py` only adds nullable
  columns to `material_chunks` and creates `ai_workflow_runs` with indexes.
  Existing rows and migrations are untouched.
- Existing routes and response shapes are preserved; new fields are additive.
- Existing workflow functions accept the same generator interface
  (`generate` or `generate_structured`) so existing test doubles and
  `scripts/fixture_app.py` work unchanged.
- Migration `0020_ai_operations_tracing` adds the `ai_operations` table and
  additive columns (`request_id`, `graph`, `retry_attempts`, `metrics`) on
  `ai_workflow_runs`. Both Phase B migrations are additive and reversible with
  `alembic downgrade`; existing data is untouched. Stale queued/running
  operations are marked `interrupted` on startup and can be retried safely.
- Rollback steps: stop the server, `alembic downgrade -1` to remove the new
  columns/table (existing data in other tables is unaffected), and disable
  Qdrant with `QDRANT_ENABLED=false` or by clearing `QDRANT_URL`/`QDRANT_PATH`.
  Qdrant points can be removed with `scripts/index_vectors.py delete
  --course-id ID`; the relational database stays the source of truth.

## 16. Adaptive retrieval, query rewriting, compression and confidence

All Phase B retrieval enhancements are deterministic and run inside
`HybridRetriever.search()` except the optional LLM-assisted rewrite path, which
is skipped for exact keyword/identifier searches.

- **Adaptive routing** (`retrieval/adaptive.py`): `plan_query()` classifies the
  query with lightweight rules into `conceptual`, `keyword`, `transcript`,
  `parent_child`, `metadata_filtered` or `hybrid` plans and adjusts dense
  `top_k`, sparse `top_k`, fusion candidates, rerank `top_n` and context budget.
  It does not call an LLM per request. `fixed_plan()` reproduces the earlier
  fixed configuration for comparisons.
- **Query rewriting and expansion** (`retrieval/query_rewrite.py`):
  `optimize_query()` preserves the original question, resolves pronouns and
  follow-up references from conversation history, expands short queries and
  multi-clause questions, understands "What did we cover last time?" as the
  latest completed session/transcript/objectives intent, handles polite
  Arabic/English phrasing and records `rewritten`, `expansions`, `reasons` and
  `skipped`. Exact keyword, code and identifier searches are not rewritten.
  Course/instructor filters stay independent of rewritten text.
- **Context compression** (`retrieval/context_compression.py`):
  `compress_context()` drops near-duplicate overlapping chunks by 3-token
  shingle containment, extracts query-focused sentence windows with surrounding
  context and enforces token/character budgets while preserving `chunk_id`,
  `document_id`, `source_type`, locators, page numbers and transcript
  timestamps. It never mutates stored documents or candidate dicts; a bounded
  fallback keeps one trimmed excerpt when normal selection yields nothing.
- **Evidence-based confidence** (`retrieval/confidence.py`):
  `assess_confidence()` combines retrieval relevance, reranker scores, number
  of supporting sources, source diversity, query-term coverage, contradictions
  and optional output/citation/schema validation caps. Levels are `high`,
  `medium`, `low` and `insufficient` with actions (`answer`, `answer_with_caveat`,
  `refine_retrieval`, `ask_for_clarification`). Responses always state
  `calibrated=False`; these bands are heuristic, not calibrated probabilities.
- **Retrieval cache** (`retrieval/cache.py`): bounded TTL/LRU in-memory cache.
  Keys include collection identity (embedding model/version/dimension),
  instructor scope, course, query hash, parsed filters, plan, adaptive flag and
  a generation counter. Indexing or deletion bumps the generation and clears
  entries, so cached results never outlive source or permission changes.
- **Metrics** recorded on each search include `strategy`, `adaptive`, `plan`,
  `semantic_available`, `compression`, `context_tokens`,
  `input_context_tokens`, `confidence_level`, `confidence_score`, `cache_hit`
  and `latency_ms`.

Toggles: `ADAPTIVE_RETRIEVAL_ENABLED`, `QUERY_REWRITE_ENABLED`,
`QUERY_EXPANSION_ENABLED`, `QUERY_MAX_VARIANTS`, `CONTEXT_COMPRESSION_ENABLED`,
`RETRIEVAL_MAX_CONTEXT_TOKENS`, `CONTEXT_DEDUPE_OVERLAP`,
`CONTEXT_COMPRESSION_MIN_CHARS`, `CONFIDENCE_*_THRESHOLD`,
`RETRIEVAL_CACHE_*`.

## 17. Idempotency, reliable execution and asynchronous AI workflows

- **Durable operations** (`app/ai/operations.py`, model `AIOperation`, table
  `ai_operations`): every side-effecting AI request can carry an
  `Idempotency-Key`. The row stores a normalized key, kind, course id, request
  fingerprint, status, progress, attempts, cancellation flag, result and error.
  `run_idempotent()` replays completed work, rejects key reuse with a different
  payload (`409`), rejects concurrent active work (`409`) and safely resets a
  failed operation for retry. Instructor-approved actions are never
  auto-duplicated.
- **Idempotent endpoints**: material upload fingerprints the uploaded content;
  material understanding and session planning store their JSON result on the
  operation row and return the identical response on replay.
- **Background jobs** (`app/ai/jobs.py`): bounded in-process
  `ThreadPoolExecutor` (`AI_JOBS_MAX_WORKERS`, default 2) runs `bulk_index`
  and registered runners. Jobs report progress through `JobContext`, check
  cooperative cancellation and persist status transitions
  (`queued → running → completed | failed | cancelled`). Rows left
  `queued`/`running` by a previous process are marked `interrupted` at startup
  (`interrupt_stale_operations()`) and can be retried. No Celery/Redis is
  required for this single-process deployment; a shared external queue would be
  needed only for multi-worker deployments and is intentionally not introduced.
- **Provider reliability** (`providers/service.py`,
  `providers/openai_compat.py`): exponential backoff with jitter, honored
  `Retry-After` (capped), normalized error categories, transient-only fallback
  to an independent provider, capability checks before fallback (structured
  output, tool calling, context length), controlled `LLMCapabilityError` when
  no route can satisfy required capabilities, a primary outage circuit breaker,
  a shared concurrency semaphore with timeout, and optional cheaper model
  selection for `complexity="simple"`. Request records note which provider and
  model served each call; provider generation calls have no side effects, so a
  provider timeout does not imply duplicate writes.

## 18. Internal evaluation dashboard

`GET /evaluation` (static page `frontend/evaluation.html` +
`frontend/js/evaluation.js`, same visual language as the workspace) calls
`GET /api/v1/ai/evaluation/dashboard` and renders:

- **Live operational metrics** computed on request from recorded database rows:
  retrieval samples, strategies, confidence levels, cache hit rate, generation
  token/latency signals, agent success/node failure/retry/human approval rates,
  provider usage/fallback/latency/failure/tokens/estimated cost and system
  ingestion/indexing/rerank stats. Missing measurements render as `—` with an
  explanatory note; nothing is estimated when not recorded.
- **Offline evaluation results** loaded from `TEACHFLOW_EVALUATION_RESULTS` or
  `docs/evaluation-results.json`, clearly separated from live metrics, with
  retrieval variants, Phase B enhancement variants/checks, workflow checks and
  environment identity.
- Filters for date range (UTC day bounds), workflow, provider and model.
- Authorization via `require_admin`: when `TEACHFLOW_ADMIN_TOKEN` is set, the
  token must be sent as `X-TeachFlow-Admin-Token`, `X-Admin-Token` or
  `Authorization: Bearer`; when unset, loopback and test client requests are
  allowed and remote requests are rejected with `403`. No course content,
  prompts, API keys or secrets are included.
- Optional cost estimates use `LLM_COST_PER_MILLION_TOKENS` JSON pricing; when
  unset or incomplete the dashboard reports cost as unavailable or partial.

## 19. Phase B verification and honest limitations

- `python -m pytest -q` from `backend/`: **148 passed** (28 new Phase B tests
  in `tests/test_ai_enhancements.py`, plus all 120 earlier tests). The
  migration test applies `0001`–`0020` and runs `alembic check`.
- `python scripts/evaluate_ai.py`: regenerated `docs/evaluation-results.md` and
  `.json`. Retrieval variants tie on the short synthetic dataset (Precision@4
  0.2292, Recall@4 0.9167, MRR/nDCG 0.9167, status accuracy 1.0, isolation
  violations 0) with hash embeddings and heuristic reranker; adaptive routing
  distributed queries as conceptual 6 / hybrid 5 / keyword 1; query
  optimization 6/6; confidence classification 5/5 with `calibrated=false`;
  compression check 651 → 47 estimated tokens with 1 duplicate removed; cache
  12/12 hits with consistent results and lower repeat latency.
- **Not verified on this machine**: real `BAAI/bge-m3` embeddings and
  cross-encoder reranker (models not cached locally), live LLM generation
  (`--live` was not run; no provider key configured), Node frontend unit tests
  (Node.js not installed), and multi-process job durability beyond the
  documented stale-row recovery. No commit, push or merge was performed.
