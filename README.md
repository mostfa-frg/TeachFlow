# TeachFlow

TeachFlow helps instructors teach the same course to groups moving at different speeds. Turn course materials into a session roadmap, track each group’s progress, and check what a lesson actually covered before planning the next one.

[Run locally](docs/PLATFORM.md) · [Take the screenshot tour](docs/README.md) · [Connect Microsoft Teams](docs/TEAMS.md) · [Watch the 48-second demo](submission/presentation/README.md)

![Python Foundations roadmap with three completed sessions, Functions in progress, and two of three goals checked for the Monday group](docs/screenshots/roadmap.png)

*The Monday group has finished three of nine sessions. In Functions, the instructor can see which goal is still open and jump to the supporting course material.*

## From lesson plan to follow-up

| When | What the instructor does |
| --- | --- |
| Before the course | Upload materials, add groups and schedules, then edit and approve the proposed sessions and prerequisites. |
| During the course | Switch groups to check progress, mark individual objectives complete and see which prerequisites need attention. |
| After a lesson | Paste notes, upload a transcript or import one from Teams. Compare each finding with its source before approving it. |
| Before the next lesson | Review a summary, learner recap, homework and group message. Edit and approve each item separately. |

### Why was this goal marked partial?

The goal was to test a function with **different inputs**. At 37:05, the transcript shows the group tried only one price. The instructor can inspect the quote, correct the finding or plan another example. Approving the debrief leaves the progress checklist unchanged.

![Session debrief showing two covered goals and one partial goal, with a timestamped quote and a suggestion to test zero and a decimal price](docs/screenshots/debrief.png)

*Screenshots show the running app in Chromium with a sample Python course and simulated AI responses. No real classroom data is shown.*

## Run TeachFlow locally

Start with the **[Windows setup guide](docs/PLATFORM.md#start-on-windows)**. You’ll need Python 3.12, Docker Compose and Tesseract. The guide configures PostgreSQL with pgvector, downloads the local retrieval models and starts FastAPI.

1. Open [TeachFlow on localhost](http://127.0.0.1:8000), choose **Create account** and enter the private `TEACHFLOW_INVITE` from your local `.env`.
2. Complete your instructor profile. For AI-generated roadmaps and responses, copy the [provider settings](.env.example) into your private `.env` and fill them in, then restart the server.
3. Create a course using the [sample schedule](examples/schedules/monday.csv) and [Python materials](examples/materials). After approving a roadmap, open a session and try **Session debrief** with the [sample transcript](examples/transcript.txt).

**Microsoft Teams is optional.** [Link a recurring meeting or install TeachFlow Capture](docs/TEAMS.md) for local speech transcription. You can also use pasted notes or TXT, MD, VTT and SRT files.

## What runs where

- **On your server** — FastAPI serves the JavaScript interface. PostgreSQL stores instructor workspaces. OCR, embeddings, reranking and optional Whisper transcription run locally.
- **With your configured AI provider** — LangGraph breaks long lessons into excerpts and checks quoted evidence against the original text. Generation can send relevant course records, transcript text, instructor preferences, retrieved sources, chat history and questions to the provider. Remove sensitive details before submitting.
- **Under instructor control** — AI changes start as proposals. Handoffs give another instructor an independent copy of one group after acceptance. Files, transcripts and private chats stay with the original instructor.

[Developer guide](docs/development.md) · [Architecture](docs/architecture.md) · [Tests and verification limits](docs/TEST_REPORT.md) · [Rollout risks](docs/RISKS.md)
