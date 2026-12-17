# Teams and TeachFlow Capture

Use [platform setup](PLATFORM.md) first. Run one FastAPI worker with PostgreSQL and pgvector. Existing installations should back up the database, update dependencies and restart. Startup adds a connection registry and two tables per instructor. Existing reviews and materials are preserved.

Two independent routes lead to a session debrief. Prefer Graph when your organization provides Teams transcripts. Use Capture for a permitted browser lesson without a native transcript. Using both for the same session can create two different drafts.

## Microsoft Teams

1. Register a confidential **Web** application in Microsoft Entra for accounts in organizational directories. The integration uses the Microsoft organizations endpoint and delegated work or school sign-in. Set the web redirect URI to `http://127.0.0.1:8000/account`. For this exact HTTP loopback address follow Microsoft's [manifest instructions](https://learn.microsoft.com/en-us/entra/identity-platform/reply-url#prefer-127001-over-localhost). Keep the sign-in origin and redirect host identical.
2. Add delegated Microsoft Graph permissions `OnlineMeetings.Read` and `OnlineMeetingTranscript.Read.All`. The app also requests `offline_access` so the server can poll after sign-in. Have your tenant administrator approve access when required. No organization-wide application permissions or webhook endpoint are used.
3. Put the application ID, client secret **value**, redirect URI and encryption key into the repository-root private `.env`. Never commit this file. New installations generate the key with `scripts/setup_platform.py`. Existing installations can generate one locally with the last command below. Keep it stable and separate from database backups.

```powershell
python -m pip install -r requirements.txt
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

```dotenv
TEAMS_CLIENT_ID=
TEAMS_CLIENT_SECRET=
TEAMS_REDIRECT_URI=http://127.0.0.1:8000/account
TEAMS_TOKEN_KEY=
```

4. Restart the app. Open [Profile](http://127.0.0.1:8000/account) and select **Connect Microsoft Teams**. Sign in with the meeting organizer's account. Choose a course group, paste the exact scheduled meeting join URL from the calendar, verify its IANA time zone and confirm permission. Assign a separate meeting link to each group.
5. Set a weekday, start date and start time on the group and approve a roadmap. Enable transcription in Teams in accordance with organizational policy and participant permissions. Linking a meeting does not start Teams transcription or recording. Sync considers only transcripts created after linking.
6. Leave TeachFlow running. A background task checks connected instructors roughly every five minutes. **Sync now** checks immediately. In Profile, open matched drafts or choose a session for a pending transcript. **Ignore** suppresses that event. A failed download stays pending for manual retry. Use the Approvals page to find saved drafts.

**Matching.** The linked group fixes the course. Graph's transcript creation timestamp is a proxy for lesson time. TeachFlow requires one scheduled session between 15 minutes early and the earlier of 45 minutes late or the session duration. Completed sessions, changed target dates, missing schedules, clock-change ambiguities and ties require confirmation. Pending events store the transcript identifier and time. The transcript body is fetched only for an automatic or confirmed match. Repeated syncs use a unique meeting and transcript key. A restarted transcription can produce a separate event.

**Disconnect** deletes the locally encrypted refresh token, meeting links and pending metadata. It leaves reviews intact. Revoke the application's consent in Microsoft if required. Sign-out alone leaves authorized background sync active. Changing encryption keys requires reconnecting. Sync processes accounts serially, so long analyses can delay later polls. Check the last sync message if no draft appears. Graph availability depends on meeting type, transcript retention, join link format and tenant policy.

[Microsoft authorization](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow) · [Meeting lookup](https://learn.microsoft.com/en-us/graph/api/onlinemeeting-get) · [Transcript listing](https://learn.microsoft.com/en-us/graph/api/onlinemeeting-list-transcripts) · [Transcript content](https://learn.microsoft.com/en-us/graph/api/calltranscript-get)

## TeachFlow Capture

For Chrome 116 or newer on a desktop, sign in at exactly `http://127.0.0.1:8000`. The extension only hands audio to this local destination. From the repository root run the following.

```powershell
python -m pip install -r requirements-capture.txt
python scripts/install_capture.py --model small
```

Set `TF_WHISPER_MODEL` in `.env` to the printed directory. Restart the server. The script downloads public multilingual weights. The transcriber loads local files only. A smaller `tiny` model is useful for testing.

1. Open `chrome://extensions`, enable Developer mode, select **Load unpacked** and choose the repository's `extension` directory. Pin TeachFlow Capture.
2. Use the web version of Teams. Inform everyone and obtain permission before recording. The organization must allow this workflow. Select the extension, opt into your microphone if needed, confirm permission, then choose the Teams tab with **Share tab audio** enabled. Verify the selected tab yourself. Capture cannot identify the speakers or detect Teams mute. An enabled microphone records even when muted in Teams.
3. Keep the recorder tab open. Chrome's sharing picker requests a display track, which the extension disables. Only audio goes into MediaRecorder. Stop within two hours or 48 MB. Preview and discard or choose **Transfer to TeachFlow**. Closing the recorder loses the in-memory copy.
4. In the newly opened signed-in account tab select **Transcribe locally**. The server allows a single transcription at a time. Check the editable WebVTT transcript. Choose the group, verify the proposed session based on capture start time or choose one, then select **Analyze and open debrief**. Discard the recorder copy after transfer. No audio file is saved by TeachFlow.

## Analysis and follow-up

Graph and Capture accept up to 224,000 UTF-8 bytes of transcript per import. The manual file picker retains its 100 KB limit. The LangGraph workflow divides long text into at most eight excerpts, favoring subtitle boundaries. The configured generation provider receives objectives and transcript text. Quoted evidence must resolve to the original text. For each objective the strongest supported finding is shown for review. A matching quote does not establish teaching quality or student mastery.

With no configured LLM, the instructor receives an editable manual review. Check the evidence, correct missing coverage and select **Approve and draft follow-up**. The provider receives approved findings and objectives to draft an instructor summary, learner recap, homework and group message. Approve each item separately. TeachFlow never sends messages to Teams or changes group progress from these drafts.

## Verification

Use an isolated disposable database. Run the normal suite separately from integration tests. On a system with Chromium, FFmpeg with the flite filter and local Whisper weights, run these commands from the repository root.

```powershell
python -m pip install -r requirements-dev.txt -r requirements-capture.txt
python -m playwright install chromium
$env:TF_TEST_PG="1"
$env:TF_TEST_BROWSER="1"
$env:TF_TEST_CAPTURE="1"
python -m pytest -q backend/tests/test_browser.py backend/tests/test_platform.py backend/tests/test_meetings.py
```

Microsoft consent, Graph, Chrome extension messaging, screen selection and LLM responses are simulated. The optional audio test uses real browser recording, synthetic speech and local inference. Before rollout, exercise one consented meeting in your own tenant and a short unpacked-extension session, including tab audio, microphone, a rejected match, and disconnect.
