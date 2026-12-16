# Instructor platform update

The SQLite suite passed 95 tests. Both PostgreSQL integration tests passed separately. The local E5 and mMARCO test ranked the expected material first on four synthetic queries. The LLM was stubbed. All 22 frontend tests passed. Chromium exercised registration, onboarding and offline chat. See [test commands and limits](PLATFORM.md).

# Instructor workflow verification

4 December 2026 · Branch `instructor-workflow-updates`, second pass from `0567288`.

| Check | Result |
| --- | --- |
| `python -m pytest -q` | 90 backend tests passed. One upstream Starlette TestClient deprecation warning. |
| `node --test frontend/tests/*.cjs` | 22 frontend tests passed. |
| Fresh database | Pytest runs `alembic upgrade head` and then `alembic check` against a temporary SQLite database. |
| Synthetic walkthrough | The HTTP and Chromium workflows exercised setup, graph edits, approvals, group progress, transcript review, assistant replies and navigation. |

The full backend and frontend suites ran after each change group. The final run used recorded model replies, simulated public-source responses and local SQLite. Live provider availability, live Brave results and assistive-technology behavior were outside this run.
