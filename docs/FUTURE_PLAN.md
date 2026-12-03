# Future plan

TeachFlow currently runs on localhost for one instructor. These changes belong to a future multi-user release.

| Work | Outcome |
| --- | --- |
| Authentication | Give each instructor a sign-in and associate courses, settings and audit events with their identity. |
| Coordinator interface, roles and permissions | Let a coordinator manage assigned courses and groups. Enforce read, edit and approval permissions on the API and surface those permissions in the interface. |
| PostgreSQL | Verify the migration path from SQLite, concurrent approvals, retrieval and backup restoration before supporting shared deployments. |
| Local model support | Add a local provider such as Ollama and evaluate structured output, evidence quality and hardware requirements on the same instructor workflows. |
| Split the large index.html script | Move the wizard, roadmap editor and screen initialization into separate modules while preserving navigation, keyboard support and saved drafts. |
