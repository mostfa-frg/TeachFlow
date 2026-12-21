# Architecture

TeachFlow is a single FastAPI modular monolith. The browser prototype is served by FastAPI and communicates with versioned JSON endpoints. API handlers validate requests and coordinate persistence and application services; document extraction and roadmap generation live behind replaceable service interfaces. SQLAlchemy 2.x uses synchronous sessions through FastAPI dependency injection. Alembic owns schema changes. Storage is currently SQLite only. PostgreSQL is a future plan. Course text, transcripts and questions are sent to the configured LLM provider for live generation.

## Roadmap workflow

1. Create a course, its instructor groups, and materials.
2. Upload TXT, Markdown, or PDF files. The API enforces the byte limit, stores content at generated paths, extracts text, and records `processed`, `partial`, `empty`, `unsupported`, or `failed`.
3. Request `POST /api/v1/courses/{course_id}/roadmaps/generate`. Only successfully extracted text is passed to the configured provider. The provider result is parsed into a Pydantic proposal, checked for valid references and an acyclic topic dependency graph, then persisted as a new draft version.
4. Review with `GET /api/v1/roadmaps/{roadmap_id}` and optionally replace a draft with a validated edit using `PUT`.
5. Explicitly activate the draft with `POST /api/v1/roadmaps/{roadmap_id}/approve`. Approval supersedes the former approved version in a database transaction.

The assistant can request a bounded read-only tool. The server controls its execution and treats material, conversation history, memory and tool output as untrusted. Instructors approve changes before they affect a course. Missing provider configuration fails clearly instead of synthesizing a roadmap. A request idempotency key prevents duplicate versions when a caller safely retries.

The course-setup wizard now calls the API for course/group persistence, material uploads, generation, draft editing, and approval. Existing sample-course exploration and some non-core dashboard/navigation behavior remain browser-local.

## AI layer

The AI layer lives in `backend/app/ai/` and is documented in [ai-architecture.md](ai-architecture.md). In short: an ordered primary → fallback LLM provider pipeline (OpenRouter `openai/gpt-oss-120b`, optional OpenAI `gpt-4.1` fallback), configurable embeddings and structure-aware parent-child chunking, an optional Qdrant hybrid vector store with RRF fusion and reranking, deterministic guardrails, explicit LangGraph workflows for material understanding, roadmap generation, session planning, session debrief, teaching material and progress analysis, a human-approval interrupt graph, and workflow tracing persisted in `ai_workflow_runs`. The relational database and FTS5 index remain primary; Qdrant is additive and optional, and all new routes and fields are additive.

## Deployment boundary

The service has no instructor authentication yet. Treat it as local development software only; add identity and per-instructor authorization before exposing course or material data to a network. There is no student-facing interface, Frappe LMS dependency, task queue, Redis, or microservice boundary.
