# Architecture

FastAPI serves the instructor interface and versioned JSON endpoints. SQLAlchemy sessions select the signed-in instructor’s PostgreSQL schema. The shared registry stores accounts, logins and handoff offers. See [workspace isolation, pgvector and configuration](PLATFORM.md).

## Roadmap workflow

1. Create a course, its instructor groups, and materials.
2. Upload TXT, Markdown, or PDF files. The API enforces the byte limit, stores content at generated paths, extracts text, and records `processed`, `partial`, `empty`, `unsupported`, or `failed`.
3. Request `POST /api/v1/courses/{course_id}/roadmaps/generate`. Only successfully extracted text is passed to the configured provider. The provider result is parsed into a Pydantic proposal, checked for valid references and an acyclic topic dependency graph, then persisted as a new draft version.
4. Review with `GET /api/v1/roadmaps/{roadmap_id}` and optionally replace a draft with a validated edit using `PUT`.
5. Explicitly activate the draft with `POST /api/v1/roadmaps/{roadmap_id}/approve`. Approval supersedes the former approved version in a database transaction.

The workspace assistant uses authorized course records and retrieves relevant source excerpts. Transcript debriefs match objective text against sentences or timed subtitle cues. Suggested evidence requires instructor selection. The server validates saved excerpts against the original text.

The course wizard persists courses, groups, materials and proposals through the API. Approval activates a roadmap. A debrief has its own approval state and never updates progress automatically.

## Deployment boundary

Instructor accounts require an invite. Review the [deployment limits](PLATFORM.md) before exposing the service beyond localhost.
