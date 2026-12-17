# TeachFlow walkthrough

[Repository home](../README.md) · [Local setup](PLATFORM.md) · [Teams and Capture](TEAMS.md) · [Developer reference](#developer-reference)

Follow one lesson in **Python Foundations**. These screenshots come from the running app in Chromium using synthetic course data and simulated AI responses.

## 1. Find the next lesson

The **Dashboard** shows the Monday group’s progress. Three sessions are complete. **Functions** is the next unfinished session, followed by Lists and tuples and Dictionaries. Switching to another group changes the progress you see.

![Instructor dashboard showing the Monday group’s progress, its next action and its next three lessons](screenshots/dashboard.png)

## 2. Check the remaining objective

Open **Roadmaps** and select **Functions**. The group has defined a function and used a return value. The remaining goal is to test different inputs. The detail panel also links back to the relevant lines in `functions.md`.

![Course roadmap with Functions selected, two checked objectives and a link to the source material](screenshots/roadmap.png)

## 3. Check what happened in class

Choose **Session debrief**. Paste teaching notes or upload a TXT, MD, VTT or SRT file up to 100 KB. For automatic imports, use the [Teams setup guide](TEAMS.md). Remove sensitive details before sharing text with your provider.

Here the transcript shows one test price. Choose **Read in context** to inspect the surrounding text. If evidence is missing, review up to two suggested excerpts or select a passage yourself. Covered and partial findings require an exact quote. Without AI generation, you can complete the review manually.

![Partial coverage for testing a function with different inputs, supported by an excerpt at 37 minutes and 5 seconds](screenshots/debrief.png)

## 4. Prepare the next lesson

Choose **Approve and draft follow-up**. The draft homework asks learners to compare results for three prices, addressing the gap from the debrief. Each item has its own approval. The instructor decides what to copy and share.

![Draft instructor summary, recap, homework and group message, each with separate save and approve controls](screenshots/follow-up.png)

## Other instructor tools

- **AI Assistant** searches the signed-in instructor’s courses and groups. Name a course when asking for a proposed revision and check the references before using the answer.
- **Suggestions** saves public interests across courses. Enable GitHub Trending, Brave Search or Keenable Search as needed. All three start off. Brave and Keenable require `BRAVE_SEARCH_API_KEY` and `KEENABLE_API_KEY` respectively. Restart the server after changing `.env`. Configure feeds in [suggestion_sources.json](../config/suggestion_sources.json). Use only public interests. Generation can share course context, progress and approved evidence with the configured model. Approved changes to the shared plan affect all groups.
- **[Workflow timing](http://127.0.0.1:8000/timing)** compares completed browser workflows with a manual baseline. It stores durations only. Course setup ends at material submission. Generation and approval are timed separately. Review and package timings include time away from the app.

## Developer reference

| Task | Documentation |
| --- | --- |
| Set up accounts, storage and retrieval | [Platform](PLATFORM.md) · [Project status](PROJECT_STATUS.md) |
| Understand the implementation | [Architecture](architecture.md) · [Data model](data-model.md) · [API and file formats](development.md) |
| Verify Teams and Capture | [Setup and tests](TEAMS.md) · [Requirement coverage](REQUIREMENTS_TRACEABILITY.md) · [Rollout risks](RISKS.md) |
| Check test coverage and limits | [Test report](TEST_REPORT.md) · [Integration test setup](PLATFORM.md#validation-and-next-steps) |
| Understand product decisions | [Decisions](DECISIONS.md) · [Product definition](product/PRD.md) · [Pilot metrics](product/SUCCESS_METRICS.md) |
| Explore earlier scope and plans | [Original MVP](product/MVP_SCOPE.md) · [Requirements catalogue](requirements/TRACEABILITY.md) · [Future plan](FUTURE_PLAN.md) |

For the default test suites, run these commands from the repository root with Python and Node.js installed. Leave the integration test flags unset.

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
node --test frontend/tests/*.cjs
```

The default backend suite uses an isolated in-memory database and checks the historical SQLite migrations. Use a separate disposable PostgreSQL database for account and browser integration tests.
