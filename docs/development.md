# Local development

Use the [README](../README.md) to install and start the application. The supported presentation configuration is one FastAPI process bound to 127.0.0.1 with a SQLite database. The browser and API use the same origin. The [fixture runner](../scripts/demo_walkthrough.py) starts an isolated instance and overrides the generator only in that process.

## Configuration

| Setting | Local behavior |
| --- | --- |
| DATABASE_URL | Defaults to `sqlite:///./data/teachflow.db`, relative to the server working directory. Run migration and server from `backend/`. |
| TEACHFLOW_DATA_DIR | Defaults to `./data`. Original files and text exports are stored in its materials directory. |
| MAX_UPLOAD_BYTES | Default material limit is 10 MiB. Calendar previews accept up to 512,000 bytes, transcripts up to 100,000 bytes. |
| LLM_API_KEY, LLM_BASE_URL, LLM_MODEL, LLM_API_STYLE | Legacy provider adapter settings. Leave credentials unset for the offline and manual flows. |
| LLM_PROVIDER, LLM_MODEL, OPENROUTER_API_KEY | Ordered provider pipeline (primary). Example: `openrouter` / `openai/gpt-oss-120b`. Leave `LLM_PROVIDER` blank for legacy mode. |
| FALLBACK_LLM_PROVIDER, FALLBACK_LLM_MODEL, OPENAI_API_KEY | Optional independent fallback, used only for transient failures after primary retries. |
| LLM_TIMEOUT_SECONDS, LLM_MAX_RETRIES, LLM_RETRY_BACKOFF_SECONDS, LLM_RETRY_AFTER_CAP_SECONDS, LLM_REASONING_EFFORT | Provider timeouts, retries and reasoning effort (reasoning-capable models only). |
| EMBEDDING_BACKEND, EMBEDDING_MODEL, TEACHFLOW_EMBEDDING_MODEL | `auto`, `sentence_transformers`, `hash` or `none`; default model `BAAI/bge-m3`, loaded from local cache only unless download is allowed. |
| CHUNKING_STRATEGY, CHUNK_SIZE, CHUNK_OVERLAP, PARENT_CHILD_RETRIEVAL | `structure`, `semantic`, `fixed` or `transcript`; parent/child context for retrieval. |
| QDRANT_URL / QDRANT_PATH, QDRANT_API_KEY, QDRANT_COLLECTION | Optional Qdrant vector store. Leave both URL and path blank to keep SQLite-only retrieval. `docker-compose up -d qdrant` starts a local server on port 6333. |
| RETRIEVAL_*, RERANKER_* | Top-k, RRF constant, minimum and low-confidence scores, context budget and local cross-encoder reranker settings. |
| GUARDRAIL_* | Input length limits, prompt-injection blocking, embedded-instruction flagging/blocking. |
| LANGSMITH_TRACING, LANGSMITH_API_KEY, LANGSMITH_PROJECT, TEACHFLOW_AI_PERSIST_RUNS | Optional LangSmith tracing and persisted `ai_workflow_runs` telemetry. |
| TEACHFLOW_CHROMIUM | Optional path to a Chromium executable for the browser checks. |

The complete annotated list is in [`.env.example`](../.env.example). See [ai-architecture.md](ai-architecture.md#14-configuration-reference) for defaults and semantics.

## API outline

Interactive request/response schemas are at `/docs`. Health endpoints are `/health` and `/health/ready`. Paths below are relative to `/api/v1`. Braces mark path parameters.

| Area | Routes |
| --- | --- |
| Course | GET/POST `/courses`; GET/PUT/DELETE `/courses/{course}` |
| Group | GET/POST `/courses/{course}/groups`; PUT/DELETE `/courses/{course}/groups/{group}` |
| Schedule | POST multipart file to `/calendar/preview`; confirm edited records with the group endpoints |
| Materials | GET/POST `/courses/{course}/materials`; DELETE `/courses/{course}/materials/{material}`. Results contain extraction status, warnings and chunk IDs with locators. |
| Roadmaps | POST `/courses/{course}/roadmaps/generate` with Idempotency-Key. GET `/courses/{course}/roadmaps` for versions. GET `/courses/{course}/roadmaps/approved`. POST `/courses/{course}/roadmaps/draft-from-approved`. |
| Draft and history | GET/PUT `/roadmaps/{version}`; POST `/roadmaps/{version}/approve`; GET `/roadmaps/{old}/diff/{new}` |
| Progress | PUT `/groups/{group}/sessions/{session}/progress` or `/benchmark`; GET `/groups/{group}/progress` or `/overview`. A null target clears the explicit date. |
| Reviews | GET/POST multipart `/groups/{group}/sessions/{session}/reviews`; GET/PUT `/reviews/{id}`; POST `/reviews/{id}/approve` |
| Packages | POST `/reviews/{id}/package`; GET `/packages/{id}`; PUT `/packages/{id}/items/{item}` with text and approve |
| Instructor workspace | GET `/courses/{course}/approvals` and `/history`; POST `/courses/{course}/assistant` with group_id and question |
| AI workflows | POST `/courses/{course}/materials/{material}/understand`; POST `/groups/{group}/sessions/{session}/plan`; GET `/groups/{group}/progress-analysis` |
| Approvals (LangGraph) | POST `/approvals/requests`; GET `/approvals/requests/{thread_id}`; POST `/approvals/requests/{thread_id}/decision` |
| AI status and traces | GET `/ai/status`; GET `/ai/runs?workflow=&limit=` |

### Frontend modules

The FastAPI process serves `frontend/index.html`. The page handles navigation and mounts the instructor screens. `frontend/js/api.js` owns HTTP paths, the fetch call, JSON decoding and response errors. It emits the recorded-demo event. `courses.js` maps the API records into course state and saves setup data. `workspace.js` renders lists, benchmarks, approvals and the demo banner. `graph.js` maps stable IDs and renders citations. Setup, review and assistant interactions live in their own modules. The Node tests exercise the HTTP client without a browser. Playwright covers the mounted UI against the fixture server.

### Roadmap contract

Use stable identifiers matching `^[A-Za-z0-9_-]{1,80}$` in proposals. Session edges carry from_session_id, to_session_id, edge_type and optional note. Primary topic_id in a GET identifies the database record, while topic_ids and edge endpoints are stable identifiers. Proposal topic references use stable identifiers. Topic and session array order is saved explicitly.

Prerequisite and depends_on point from required to dependent session. The combined hard-edge graph must be acyclic. Reinforces, extends, introduces and applies run from acting to referenced session. Link identity is the directed endpoints plus type. A note edit appears under changed in a diff. Changing direction or type removes one identity and adds another.

Existing topic dependencies and within-topic order provide the legacy graph backfill. An explicitly empty session_edges array saves an empty graph. Stable session identity carries cohort progress across versions. Changing the objective list resets its completion indexes. Recorded links lost before the migration cannot be recovered.

### Schedule and material formats

CSV uses one header and one group per row:

```csv
name,weekday,start_time,duration_minutes,start_date
Saturday group,Saturday,10:00,60,2026-11-28
```

Use an English weekday, a 24-hour wall-clock time and an ISO date. ICS supports timed VEVENTs with SUMMARY, DTSTART, DTEND, and basic weekly RRULE with optional BYDAY. Check the displayed wall-clock time and date. Unsupported recurrence rules produce preview errors. Direct group entry is always available.

UTF-8 TXT, Markdown, PY, JS, TS, JAVA and JSON, and text-based PDFs, produce chunks with source locations. Source code is read as text. Export Office documents and scanned PDFs to readable text. Legacy exports use character offsets when original page boundaries are unavailable. Generation is bounded to 30 materials, 20,000 characters per material and 100,000 total source characters. The proposal carries warnings for omissions and sessions lacking source citations. For a session that cites materials, every listed source must resolve to a chunk in the course. A legacy material-only reference resolves automatically when exactly one passage is available. For an ambiguous source, an editor PUT returns 422 until the instructor selects a passage. A chunk from a different material cannot satisfy that requirement. The detail panel lists the filename and selected locations for every cited file.

An unsupported Office file returns material status `unsupported` and instructions to export to text or text-based PDF. The browser also explains the conversion at file selection. A PDF with no extractable text returns `empty` and requests a text export. No OCR is performed.

### Review and assistant contracts

Evidence offsets are zero-based Unicode code points with an exclusive end. Each objective receives one finding. Covered and partial findings require matching transcript text. Review and package editors identify manual drafts when AI is unavailable. The package uses the approved review, and each of its four items has an individual approval state.

The Assistant uses local keyword matching over material chunks, approved sessions/links and the selected group's facts. Its response contains a status, answer and reference list. The generated answer uses validated excerpts so its passages can be checked against their sources. An unsupported quotation produces an insufficient-evidence response. There are no assistant write tools.

## Reproduce verification

From the repository root, after activating the environment and installing Chromium for Playwright, run the following commands.

```sh
python -m pytest -q
node --test frontend/tests/roadmap-layout.test.cjs frontend/tests/session-graph.test.cjs frontend/tests/workspace.test.cjs
python scripts/demo_walkthrough.py --browser
```

On 24 November 2026 these commands passed 54 backend tests, 20 frontend tests and the full HTTP/browser walkthrough on port 8000. The independent graph refresh check and migration commands are in the [test report](TEST_REPORT.md). Live AI output quality remains unverified.

For the AI architecture upgrade (21 December 2026) the backend suite passed 120 tests. The new evaluation and Qdrant index tools run from the repository root:

```sh
python scripts/evaluate_ai.py                  # offline retrieval, guardrail and workflow checks
python scripts/evaluate_ai.py --live           # also call the configured LLM provider
python scripts/index_vectors.py status          # requires QDRANT_URL or QDRANT_PATH
python scripts/index_vectors.py backfill        # index existing relational chunks into Qdrant
python scripts/index_vectors.py verify          # compare Qdrant points with relational chunks
```

To start the optional vector store locally, run `docker compose up -d qdrant` and set `QDRANT_URL=http://localhost:6333` in the repository-root `.env`. Without it TeachFlow keeps using SQLite/FTS5 retrieval.

## Local transcript inbox

Set `TRANSCRIPT_WATCH_DIR` to an existing local folder to enable polling.

The transcript review upload endpoint accepts UTF-8 TXT, MD, VTT and SRT up to
100 KB. VTT and SRT preserve the original body and expose cue ranges and
timestamps in review detail. Uploaded TXT, MD, VTT and SRT transcripts are sent to the configured provider for live analysis. Follow-up generation sends the approved findings.

For automatic imports, open **Session transcripts** on an approved session.
After setting the inbox path in the repository-root `.env`, restart TeachFlow.
Under **Automatic folder import**, select **Create session folder**, then **Copy folder path**.
Set that folder as the destination for your transcription app’s exports.
Select **Refresh reviews** to see newly imported drafts. The server checks
every three seconds and imports stable copies into Approvals as manual review
drafts. Original files stay in place. Each group's session deduplicates unchanged
content across restarts. Use the new session folder if the approved roadmap is
replaced. Folder polling and manual follow-up drafts run locally. Asking for live course-context assistance or suggestions can send approved review evidence, including evidence from folder imports, to the configured provider. Check the local
server log for export errors or invalid session folders.

## Suggestions and instructor interests

`GET` and `PUT /api/v1/instructor/interests` read and replace the public interests of the local instructor. Migration 0016 imports the union of the previous course preferences. Migration 0017 adds per-instructor GitHub Trending and Brave Search switches. Migration 0018 adds Keenable Search with the same preference behavior. Suggestions reads them at `GET /api/v1/instructor/suggestion-tools` and saves each change with `PUT /api/v1/instructor/suggestion-tools/{tool}`. Existing installations inherit source configuration until the instructor changes a switch. Brave requires `BRAVE_SEARCH_API_KEY` and receives only saved public interests.

`POST /api/v1/courses/{course_id}/suggestions/generate` creates proposals for review. The course's `GET /updates` and `PUT /updates/{finding_id}` routes list and decide proposals. Existing decisions remain accessible.

The planning worker summarizes passages and combines up to four outlines per reduction request. Each run permits up to 32 provider calls across retries and fallback providers. Resume a stopped planning job to reuse completed checkpoints.
