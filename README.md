# TeachFlow

TeachFlow helps instructors plan courses, track group progress, review transcript evidence and prepare follow-ups.

[Connect Microsoft Teams or set up TeachFlow Capture](docs/TEAMS.md) to turn scheduled lessons into reviewable session debriefs.

**[Start the PostgreSQL instructor platform](docs/PLATFORM.md)** for sign-in, profile setup, private workspaces, group handoff and multilingual hybrid retrieval.

## AI privacy

The optional provider receives relevant course records, retrieved evidence, instructor preferences, conversation history and questions. Transcript analysis shares transcript text with the configured provider. Tesseract, embeddings and reranking run locally. Do not put private data in public search interests.

## Instructor workflow

1. Create a course and groups. Enter schedules directly or edit and confirm an ICS/CSV preview.
2. Upload materials and inspect extraction status and source locations.
3. Review the proposed sessions, edit topics and typed links, then approve the roadmap.
4. Switch between groups to update objectives, set target dates and open incomplete prerequisites.
5. Open **Session debrief** from a session. Paste notes or upload a transcript. Check gaps and approve the debrief.
6. Edit and approve each follow-up item. Copy approved text when ready.
7. Ask the Assistant about any of your courses and groups. Mention the course name to target a proposed revision. Inspect the references before using an answer.

## Verification and reference

- [API outline, file formats and configuration](docs/development.md)

For the default suite, the test harness uses an isolated in-memory database. The PostgreSQL integration tests use a separate disposable database. The backend suite includes a fresh SQLite migration and an Alembic schema comparison.

From the repository root, run the backend and frontend suites with these commands.

```sh
python -m pytest -q
node --test frontend/tests/roadmap-layout.test.cjs frontend/tests/session-graph.test.cjs frontend/tests/workspace.test.cjs
```

## Session debrief

Use pasted text, TXT, MD, VTT or SRT up to 100 KB. Remove sensitive details before submitting. The configured provider receives the text. If generation is unavailable, enter coverage manually.

For objectives without evidence, local search proposes up to two excerpts. Check the context and subtitle time, then choose **Use quote** or select another passage. Covered and partial findings require exact evidence. Approval produces a copyable list of gaps to revisit or verify. It leaves group progress unchanged.

Open [/timing](http://127.0.0.1:8000/timing) on the same TeachFlow origin to compare local workflow durations with your own timed manual baseline. Setup runs from opening a new draft through submitting materials. Roadmap generation and approval are separate intervals. Transcript and package timings run from draft creation through approval, including any time away from the app. Assistant timing runs from submission through the response. The report records completed browser workflows and stores durations only.

## Suggestions and assistant tools

Open **Suggestions** to add a technology, topic or blog. Choose **Show all interests** to see saved entries. Hover over an entry or focus its × button to remove it. TeachFlow saves them for the local instructor across courses and restarts.

Use the GitHub Trending, Brave Search and Keenable Search switches at the top of Suggestions. Your choices are saved across courses and sessions. All three start off in the default installation. Brave Search also requires `BRAVE_SEARCH_API_KEY` and sends only the instructor-entered public focus topics. Keenable uses `KEENABLE_API_KEY` to search those same public interests and returns titles, links and short excerpts for Suggestions. Restart TeachFlow after changing the project `.env`. Configure reviewed RSS/Atom feeds in `config/suggestion_sources.json`. Generating suggestions sends the course context, including group progress and approved coverage evidence, to your configured model. Approving an insertion or content addition edits the shared active plan for all groups. Later items are retained for planning.
