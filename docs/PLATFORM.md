# Instructor workspaces

## Start on Windows

Use Python 3.12, Docker Compose and Tesseract on PATH. Run these commands in a fresh checkout from the repository root. The installer downloads two public models, roughly 1 GB of weights plus Python dependencies. CPU inference works.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-ai.txt
python scripts/install_retrieval.py
python scripts/setup_platform.py
docker compose up -d --wait db
cd backend
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. Choose Create account, use the private TEACHFLOW_INVITE value from .env and set a password of at least 12 characters. The invite is reusable until the operator rotates it. Registration does not verify email ownership. Share the instructor ID through a trusted channel. Keep the first deployment local.

The setup script refuses to overwrite .env. For an existing installation, back up .env first. Merge the new entries from .env.example, choose a strong URL-safe POSTGRES_PASSWORD and put that same password in DATABASE_URL instead of CHANGE_ME. Set a separate random TEACHFLOW_INVITE and use the two paths printed by the model installer. Existing database volumes retain the password from their initial creation. Configure a supported LLM in .env for generated responses. Retrieval works without a provider. Blank model paths enable a lighter lexical mode. Restart and run `python -m app.reindex` from backend after changing embedding weights. Keep model folders immutable during service.

PostgreSQL startup provisions the registry and extension. Registration creates the instructor schema. The older Alembic chain targets SQLite. Do not run it against PostgreSQL.

## Import an existing workspace

Stop both apps and back up the SQLite file and adjacent materials directory. Upgrade an older SQLite copy through the existing SQLite migrations first. Register and sign out of a new empty PostgreSQL account. In backend with the PostgreSQL environment active, run the following command with the correct path and ID.

```powershell
python -m app.import_sqlite C:\backup\data\teachflow.db YOUR-INSTRUCTOR-UUID
```

The command opens SQLite read-only, copies rows and material files, and rebuilds vectors. It rejects occupied destinations. Check counts and open a sample course before switching. Browser drafts and chat history stay on the original browser. The import does not rewrite historical chunk citations. Re-upload a scan to apply OCR.

## Behavior and boundaries

- The new course form starts at the instructor’s learner level. Assistant requests include profile preferences. Treat subject and style as non-sensitive. The configured LLM receives relevant course content, history and preferences. Use synthetic data until privacy and retention controls are reviewed.
- PostgreSQL sessions select a UUID-derived schema per transaction. Planning workers inherit the authenticated context. A single database role serves all accounts. Use one application worker. The shared transcript inbox is disabled in account mode. Upload individual transcripts instead.
- Hand off sends an independent snapshot. It includes course metadata, the selected group, approved graph, current progress and targets. The recipient can accept or decline in Profile. The sender can cancel pending copies. Original materials, old plan versions, raw transcripts, chats and other groups stay private. Acceptance clears the pending payload. Later edits do not synchronize.
- The assistant retrieves matching records across the signed-in workspace. Only a uniquely identified course can receive a proposed session revision. A per-question checkbox allows reviewed public searches using configured interests. No agent node commits a course change. Approvals remain separate API actions.
- Detection rules filter selected injection patterns and reject fabricated source references and quotes. Citation matching cannot ensure every generated claim follows from its source. Review consequential drafts. LangChain formats provider prompts. LangGraph runs assistant retrieval, optional public reads, generation and verification, plus outline, consolidation and proposal stages for background planning. Existing providers and validators remain in use.
- Tesseract runs on PNG/JPEG and PDF pages under TF_OCR_WORDS (12 by default). Native text wins ties. Default budget is 20 attempted pages with a soft 60-second deadline. Install the Arabic pack and set TF_OCR_LANG=ara+eng for mixed text. Check the original if OCR is uncertain.
- PDF boundaries preserve pages. Markdown uses headings and fenced code. Python uses AST declaration boundaries. JS, TS and Java use declaration heuristics. Other text uses overlapping paragraph, sentence and line splits. Oversized blocks split again. PostgreSQL combines simple full-text search with cosine distance in pgvector via reciprocal rank fusion, then a multilingual cross-encoder reranks candidates. Exact vector scans suit small workspaces. Measure latency before adding approximate indexes.

## Validation and next steps

Run the default suite with TF_TEST_PG and TF_TEST_MODELS unset. For integration tests use a disposable PostgreSQL database with pgvector, never a live installation. Tests create accounts and leave fixtures in the disposable database.

```powershell
python -m pip install -r requirements-dev.txt
node --test frontend/tests/*.cjs
$env:TF_TEST_PG="1"
python -m pytest backend/tests/test_platform.py
python -m playwright install chromium
$env:TF_TEST_BROWSER="1"
python -m pytest backend/tests/test_browser.py
$env:TF_TEST_MODELS="1"
python -m pytest backend/tests/test_model_retrieval.py -s
```

Run the browser test from the repository root. It starts a temporary loopback server and supplies deterministic generation responses. It exercises two instructor accounts, creates disposable records and does not contact a live LLM. Set TEACHFLOW_CHROMIUM to use a specific executable.

Debrief suggestions search the full text for lexical matches and use up to 160 passages for optional multilingual embedding search. Local reranking narrows the candidates. A match can be irrelevant, especially for a missing topic. Suggested passages do not become evidence until selected.

Before public deployment, prioritize versioned schema upgrades, least-privilege database roles, verified invites and account recovery, shared rate limits, HTTPS with TF_LOCAL_HTTP removed, sandboxed document workers, retention rules and backups. Expand the four synthetic queries into a labeled bilingual course benchmark with distractors, answerability checks, recall at 5 and latency reporting.

## References

- [Adaptive chunking research](https://arxiv.org/abs/2603.25333)
- [Code retrieval study](https://arxiv.org/abs/2605.04763)
- [pgvector hybrid search](https://github.com/pgvector/pgvector#hybrid-search)
- [Multilingual E5 small](https://huggingface.co/intfloat/multilingual-e5-small)
- [Multilingual cross-encoder](https://huggingface.co/cross-encoder/mmarco-mMiniLMv2-L12-H384-v1)
- [OWASP RAG guidance](https://cheatsheetseries.owasp.org/cheatsheets/RAG_Security_Cheat_Sheet.html)
