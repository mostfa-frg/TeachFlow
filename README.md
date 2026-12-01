# TeachFlow

TeachFlow helps one instructor plan a course, track each group's progress, review a transcript and prepare a follow-up. The presentation app runs on localhost with FastAPI, SQLite and the existing browser interface.

## Local storage and AI privacy

TeachFlow is a local single-instructor MVP. Authentication is out of scope. Run it on localhost. Storage is currently SQLite only. When live AI is enabled, course text, transcripts and questions are sent to the configured LLM provider (Groq, Gemini or OpenRouter) for the relevant task. Ollama is a future local-model option.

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

This entry point stores local data under `backend/data`. Without provider credentials, roadmap generation returns 503, review and package editors offer manual drafting, and the Assistant shows locally retrieved references. Provider selection and live quality evaluation require an owner decision.

## Instructor workflow

1. Create a course and groups. Enter schedules directly or edit and confirm an ICS/CSV preview.
2. Upload materials and inspect extraction status and source locations.
3. Review the proposed sessions, edit topics and typed links, then approve the roadmap.
4. Switch between groups to update objectives, set target dates and open incomplete prerequisites.
5. Upload a synthetic TXT/MD transcript from session details. Review evidence and approve the findings.
6. Edit and approve each follow-up item. Copy approved text when ready.
7. Ask the Assistant a question about the selected course or group and inspect its references.

## Verification and reference

- [Demo commands and manual browser checklist](docs/DEMO_WALKTHROUGH.md)
- [Test results, milestone commits and verification limits](docs/TEST_REPORT.md)
- [Project status](docs/PROJECT_STATUS.md) and [approved local scope](docs/product/MVP_SCOPE.md)
- [API outline, file formats and configuration](docs/development.md)
- [Engineering decisions](docs/DECISIONS.md)

On 24 November 2026 the local suite passed 54 backend tests, 20 frontend tests and both Chromium acceptance checks. The automated run used synthetic data and recorded responses. Live AI output quality remains unverified.

From the repository root, run the backend and frontend suites with these commands. Chromium setup and commands are in the walkthrough.

```sh
python -m pytest -q
node --test frontend/tests/roadmap-layout.test.cjs frontend/tests/session-graph.test.cjs frontend/tests/workspace.test.cjs
```

In the empty demo, Generate roadmap builds a local outline from the current course
details and uploaded passages. This mode uses up to five passages per file and
labels the result as an offline outline. The seeded walkthrough still uses its
recorded Python plan. To generate a live AI proposal, configure the provider in
the repository-root .env and use the persistent local server commands above.

## Course updates and transcript imports

Open **AI Assistant → Course technology updates** with a course selected. **Track
releases** checks supported technologies for versions, deprecations and breaking
changes. **Scout teaching tools** finds recent open-source repositories and
shows a teaching score based on their metadata. Each finding includes a source
and fetch date. Accept or dismiss findings in **Approvals**. Roadmap edits follow
the separate roadmap approval workflow. Public checks default to off while
[D2 awaits owner approval](docs/DECISIONS.md#d2--public-course-technology-monitoring).

In an approved session, **Session transcripts** accepts TXT, MD, VTT and SRT.
Subtitle exports retain timestamps. Set `TRANSCRIPT_WATCH_DIR` to import
exports automatically as local review drafts. The session screen shows the
required subfolder. See [setup and API details](docs/development.md#tracker-scout-and-the-local-transcript-inbox).

Open [/timing](http://127.0.0.1:8000/timing) on the same TeachFlow origin to compare local workflow durations with your own timed manual baseline. Setup runs from opening a new draft through submitting materials. Roadmap generation and approval are separate intervals. Transcript and package timings run from draft creation through approval, including any time away from the app. Assistant timing runs from submission through the response. The report records completed browser workflows and stores durations only.

Material uploads are indexed in SQLite FTS5. For semantic retrieval, install sentence-transformers and set TEACHFLOW_EMBEDDING_MODEL to a local model directory before indexing. TeachFlow merges lexical and semantic ranks and falls back to lexical search when the encoder is unavailable.

## Suggestions and assistant tools

Review the proposed sources in `config/suggestion_sources.json`. Each source is disabled until you enable it. Brave Search also requires `BRAVE_SEARCH_API_KEY` and sends only the instructor-entered public focus topics. GitHub Trending and the selected blogs use fixed feeds. Generating suggestions sends the course context, including group progress and approved coverage evidence, to your configured model. Approving an insertion or content addition edits the shared active plan for all groups. Later items are retained for planning.
