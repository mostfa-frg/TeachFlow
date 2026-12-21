# Data model

- **Course** owns instructor groups, material metadata, and immutable roadmap versions.
- **InstructorGroup** represents an offering of a course. It does not own a separate roadmap.
- **Material** stores relational metadata and processing outcome; original bytes and extracted-text sidecars live separately under server-generated filenames.
- **RoadmapVersion** tracks a per-course version number and `draft`, `approved`, or `superseded` review state.
- **Topic** is a learning unit within one roadmap version. Its stable ID is scoped to the roadmap version.
- **TeachingSession** belongs to one topic and roadmap version. A topic can have multiple sessions.
- **TopicDependency** is a directed prerequisite edge between topics within one version. Proposal validation rejects dangling, self-referential, duplicate, and cyclic edges.
- **GroupSessionProgress** records a session state for one group, unique per group/session pair. It is separate from course roadmap approval and other groups' progress.

Courses and their dependent records are deleted with cascade behavior. A draft proposal is stored separately and never overwrites an approved roadmap. Approval changes the new version to approved and the previous approved version to superseded.

Material chunks retain source locations and text for roadmap citations. Sessions may link to multiple topics and to other sessions through typed edges. Reviews belong to a group and session and store objective findings and quoted transcript evidence.

Planning jobs belong to courses. Each job retains its draft version ID, current stage and content-addressed source outlines. AI runs record each planning attempt, its provider, model, elapsed milliseconds, outcome and token total when supplied.

## AI additions (migration 0019)

- **MaterialChunk metadata**: additive nullable columns store hierarchical parent context (`parent_id`, `parent_text`), content type, section title, speaker and transcript timestamps. Existing chunks keep their original `text`, `locator` and offsets.
- **AIWorkflowRun** (`ai_workflow_runs`): one row per traced workflow execution with `workflow`, optional `course_id`/`group_id`, `status`, `provider`, `model`, `fallback_used`, `tokens`, `latency_ms`, JSON `steps` and `guardrails`, `error` and `created_at`. Rows are append-only execution telemetry and are not referenced by course data.
- **Qdrant points** (optional, outside the relational database): dense and sparse vectors plus payload metadata (`instructor_id`, `course_id`, `material_id`, `chunk_id`, source locator, transcript timing). They are derived from relational chunks and can be rebuilt with `scripts/index_vectors.py backfill`.

All changes are additive: no existing table, column, row or migration is removed, and `alembic downgrade -1` removes only the new columns/table.
