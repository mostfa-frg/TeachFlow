# TeachFlow project status

**21 December 2026 · AI architecture upgrade + Phase B enhancements complete locally.** Branch `feature/teachflow-ai-architecture-upgrade` adds a LangGraph workflow layer, an ordered primary → fallback LLM provider pipeline, optional Qdrant hybrid retrieval with reranking, configurable embeddings and chunking, deterministic guardrails, workflow tracing and a reproducible evaluation harness. Phase B adds deterministic adaptive retrieval routing, query rewriting/expansion, overlapping-context compression, evidence-based confidence bands, retrieval caching, idempotent operations, bounded background AI jobs with cancellation/retry/recovery, provider retry jitter and outage circuit breaking, and an internal evaluation dashboard at `/evaluation`. The relational database and existing instructor workflow remain primary and backward compatible. Current verification (148 backend tests passed) is in [the test report](TEST_REPORT.md); evaluation output is in [evaluation-results.md](evaluation-results.md); design details are in [ai-architecture.md](ai-architecture.md). Live AI output quality remains unverified on this machine. The remote branch is not yet created (GitHub CLI authentication required), and no commit, push or merge has been made.

## What the AI upgrade added

| Area | What was added |
| --- | --- |
| Providers | Ordered primary (OpenRouter `openai/gpt-oss-120b`) → optional fallback (OpenAI `gpt-4.1`) pipeline with capability checks, retries (exponential backoff + jitter, `Retry-After`), normalized errors, transient-only fallback, primary outage circuit breaker, concurrency limit and optional simple-task model. Legacy `LLM_API_KEY` mode still works. |
| Retrieval | Optional Qdrant store with dense + BM25 sparse vectors, instructor/course isolation, RRF fusion, deduplication, cross-encoder/heuristic reranking, thresholds and explicit evidence states. Phase B adds adaptive query plans, query rewriting/expansion, context compression, confidence bands and a generation-aware TTL/LRU cache. SQLite/FTS5 stays the default and fallback. |
| Embeddings and chunking | Configurable embedding backend (`auto`/`sentence_transformers`/`hash`/`none`) with caching, batching, dimension validation and identity; structure/semantic/fixed chunking with parent-child context and transcript speaker/timestamps. |
| Workflows | LangGraph graphs for material understanding, roadmap generation, session planning, session debrief, teaching material, progress analysis and a human-approval interrupt. |
| Reliability | Durable `ai_operations` rows with `Idempotency-Key` replay/conflict handling, background bulk-index jobs with progress/cancel/retry, startup recovery for interrupted jobs, cooperative cancellation. |
| Guardrails | Input length/injection checks, source scope and embedded-instruction screening, citation/duration/objective validation, safe fallbacks and idempotent approval decisions. |
| Observability and evaluation | `ai_workflow_runs` telemetry with request ids, graph names, node order, retrieval/rerank/retry/fallback metrics; `/api/v1/ai/status`, `/api/v1/ai/runs`, optional LangSmith; internal `/evaluation` dashboard separating live metrics from offline results; `scripts/evaluate_ai.py` with a synthetic labelled dataset and Phase B comparisons. |
| Migrations and scripts | Additive migrations `0019_ai_architecture` and `0020_ai_operations_tracing`, `scripts/index_vectors.py` (status/backfill/verify/delete), `docker-compose.yml` for Qdrant. |

## Original single-instructor demo status

**3 December 2026 · Ready to rehearse the single-instructor localhost demo.** The synthetic instructor workflow passes on FastAPI and SQLite, from course setup through a cited assistant answer. The current verification results are in [the test report](TEST_REPORT.md). The demo uses recorded responses. Live AI output quality remains unverified.

| Instructor capability | What has been verified |
| --- | --- |
| Setup and materials | Direct group entry and local ICS/CSV import produce editable schedules. PDF, Markdown, text and supported code files expose extraction status and located chunks. Office files and scanned PDFs give export guidance. Truncation produces a warning. |
| Roadmap | Sessions can belong to multiple topics. Six directed link types and optional notes survive draft creation, editing, approval, a fresh GET and browser refresh. The version list and diff report session and link changes, including order changes. SQLite retains the original topic dependency table. |
| Citations | Each cited material must resolve to at least one passage. The editor lets the instructor choose the passage. Session details display every cited material with its available locators. |
| Dashboard and progress | Dashboard, keyboard-accessible session list, group targets and prerequisite reminders use saved course data. Changing group changes the progress and missing prerequisites. |
| Approvals and review | The queue opens draft roadmaps, transcript findings and follow-up packages. Findings have checked evidence offsets or an explicit absence of evidence. Four individual approvals finish a package. The queue count and timestamped history reflect saved decisions. |
| Assistant | Local retrieval uses the approved plan, material chunks and the selected group's facts. Responses carry references. With no provider, the UI identifies the unavailable answer and shows the retrieved sources. |

Suggestions replaced Tracker and Scout. Instructors save public interests across courses, generate proposals for a selected course, and approve or dismiss them.

The next instructor step is the [manual rehearsal](DEMO_WALKTHROUGH.md), including clipboard use and accessibility on the presentation machine. A live quality evaluation requires separate provider and budget approval. Optional assessments, richer history and folder synchronization belong to the later scope. [Approved scope](product/MVP_SCOPE.md) · [Decisions](DECISIONS.md) · [Current test report](TEST_REPORT.md)

The entries below describe earlier revisions. Use the table above for the current local demo.

## Historical audit · 21–22 November 2026

**Phase 00 discovery delivered for review. MVP incomplete.** The baseline, branch and inventory appear in the [audit](https://github.com/mostfa-frg/TeachFlow/blob/580fac6c9c1da89d12e5ddf7483fbbc50d380dee/docs/00_AUDIT.md). The branch fills the root instructions file and adds the audit, feasibility experiment, decision and verification records. The reconciled base already contains the canonical brief, project rules and all twelve prompts. The owner approved A1 option A on 22 November 2026. PR #5 merged at 58927ec.

| Workflow at the audited revision | Status | What an instructor can rely on |
| --- | --- | --- |
| Course, group, material and plan lifecycle | PARTIAL | Backend endpoints persist these records. The shell calls them. The tests exercise edits, approval, supersession and group progress. Model generation requires configuration. |
| Session graph and group progress | PARTIAL | Nodes, goals and completion exist. Only topic prerequisites survive persistence. Benchmark evidence and typed session edges remain outstanding. |
| Smart Setup | PARTIAL | Free-text group schedule preview and direct file upload exist. Calendar events, provenance and reliable refresh remain outstanding. |
| Instructor auth, immutable approval audit | MISSING | Plan version state and approval time exist. Actor-scoped access, edit/reject events and immutable audit are absent. Keep the inherited service local/trusted. |
| Transcript review, package, grounded assistant | MISSING | No persisted workflows or corresponding API tools. The Assistant navigation entry is a placeholder. |
| Attention dashboard | PARTIAL | Group completion is available. The approvals badge is hard-coded. A reliable approvals queue, upcoming occurrences and evidence-driven alerts remain outstanding. |
| Deployment | PARTIAL | Local FastAPI/SQLite and Alembic path exists. PostgreSQL operations, production isolation, release pipeline and restore drill remain unverified. |

[Tests and limits](TEST_REPORT.md) · [Requirement-by-requirement status](https://github.com/mostfa-frg/TeachFlow/blob/580fac6c9c1da89d12e5ddf7483fbbc50d380dee/docs/REQUIREMENTS_TRACEABILITY.md) · [Gate A1](DECISIONS.md)

## Historical roadmap UI follow-up · 22 November 2026

The existing instructor shell has been retained. The serpentine roadmap now places session status, title and duration below the path line, reserves outside lanes for curved row transitions, highlights progress-aware sequential segments, and uses a legible zoom floor with horizontal scrolling on narrow viewports. The existing click-to-open session detail panel, accessible dropdowns and approval/progress APIs remain unchanged. This is a presentation update, not a fix for typed session-edge persistence or unfinished MVP features. Visual browser acceptance and the full backend suite are still required.

## Transcript imports · 30 November 2026

Subtitle uploads and the optional local inbox create timestamped review drafts.
