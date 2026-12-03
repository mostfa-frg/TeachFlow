# Instructor workflow verification

3 December 2026 · Branch `instructor-workflow-updates`, second pass from `0567288`.

| Check | Result |
| --- | --- |
| `python -m pytest -q` | 90 backend tests passed. One upstream Starlette TestClient deprecation warning. |
| `node --test frontend/tests/*.cjs` | 22 frontend tests passed. |
| Fresh database | Pytest runs `alembic upgrade head` and then `alembic check` against a temporary SQLite database. |
| Synthetic walkthrough | The HTTP and Chromium workflows exercised setup, graph edits, approvals, group progress, transcript review, assistant replies and navigation. |

The full backend and frontend suites ran after each change group. The final run used recorded model replies, simulated public-source responses and local SQLite. Live provider availability, live Brave results and assistive-technology behavior were outside this run.
