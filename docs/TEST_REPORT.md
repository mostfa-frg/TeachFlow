# Instructor platform verification

The default suite passed 98 backend tests and 22 frontend tests. All five opt-in tests passed separately on disposable PostgreSQL with pgvector. They cover isolation and handoff, read-only import, Chromium workflows and two local retrieval evaluations. The four material queries and one cross-language transcript query are smoke checks. They do not measure general accuracy.

Chromium used deterministic AI responses. The two-account flow covered registration, onboarding, CSV schedule import, materials, roadmap editing and approval, interests, chat, a transcript upload, pasted notes, evidence edits, debrief approval, follow-up approvals, handoff, mobile layout, logout and sign-in. Live generation and external search services remain unverified. See [test commands](PLATFORM.md).

## Historical verification

4 December 2026 · Branch `instructor-workflow-updates`, second pass from `0567288`.

| Check | Result |
| --- | --- |
| `python -m pytest -q` | 90 backend tests passed. One upstream Starlette TestClient deprecation warning. |
| `node --test frontend/tests/*.cjs` | 22 frontend tests passed. |
| Fresh database | Pytest runs `alembic upgrade head` and then `alembic check` against a temporary SQLite database. |
| Synthetic walkthrough | The HTTP and Chromium workflows exercised setup, graph edits, approvals, group progress, transcript review, assistant replies and navigation. |

The full backend and frontend suites ran after each change group. The final run used recorded model replies, simulated public-source responses and local SQLite. Live provider availability, live Brave results and assistive-technology behavior were outside this run.
