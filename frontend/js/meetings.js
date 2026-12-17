// Runs on the signed-in account page. OAuth codes stay out of the URL query.
async function meetings(owner, request, fragment) {
  const root = document.getElementById("meetings");
  root.hidden = false;
  const api = (path = "", data) => request("/api/v1/meetings" + path, data);
  const add = (host, tag, text = "") => {
    const el = document.createElement(tag);
    el.textContent = text;
    host.append(el);
    return el;
  };
  function action(host, title, fn, secondary = false) {
    const button = add(host, "button", title);
    if (secondary) button.className = "secondary";
    button.onclick = async () => {
      button.disabled = true;
      notice.textContent = "Working…";
      try {
        await fn();
        if (notice.textContent === "Working…") notice.textContent = "";
      } catch (e) {
        notice.textContent = e.message;
      } finally {
        button.disabled = false;
      }
    };
    return button;
  }
  function choose(host, label, items) {
    const select = add(add(host, "label", label), "select");
    select.add(new Option("Choose…", ""));
    for (const item of items)
      select.add(
        new Option(item.name || item.title, item.id || item.session_id),
      );
    return select;
  }
  const notice = add(root, "p");
  notice.setAttribute("role", "status");
  if (fragment.has("error"))
    notice.textContent =
      "Microsoft sign-in was declined or failed. Check tenant consent.";
  if (fragment.has("code")) {
    try {
      await api("/callback", {
        code: fragment.get("code"),
        state: fragment.get("state"),
      });
    } catch (e) {
      notice.textContent = e.message;
    }
  }
  const data = await api();
  const { groups, account } = data;
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const reload = () => location.replace("/account?meetings=1");
  function openReview(group, id) {
    if (!id) return reload();
    location.assign(
      "/#" +
        new URLSearchParams({
          review: id,
          group: group.id,
          course: group.course,
        }),
    );
  }
  const capture = add(root, "section");
  if (!account?.connected) {
    if (data.configured)
      action(root, "Connect Microsoft Teams", async () =>
        location.assign((await api("/connect", {})).url),
      );
    else
      add(
        root,
        "p",
        "Teams is not configured on this server. See docs/TEAMS.md for Microsoft account setup.",
      );
  } else {
    add(
      root,
      "p",
      "Teams connected · Sync runs about every five minutes while the server is running.",
    );
    if (account.checked)
      add(
        root,
        "small",
        new Date(account.checked).toLocaleString() + " · " + account.message,
      );
    add(root, "br");
    action(root, "Sync now", async () => {
      await api("/sync", {});
      reload();
    });
    action(
      root,
      "Disconnect",
      async () => {
        if (
          confirm(
            "Stop sync and remove meeting links and pending matches? Existing reviews stay in TeachFlow.",
          )
        ) {
          await api("/disconnect", {});
          reload();
        }
      },
      true,
    );
    for (const event of data.events) {
      const group = groups.find((g) => g.id === event.group_id);
      if (!group) continue;
      const row = add(root, "article");
      add(
        row,
        "strong",
        group.name + " · " + new Date(event.started).toLocaleString(),
      );
      if (event.review_id) {
        add(row, "br");
        action(row, "Open debrief", () => openReview(group, event.review_id));
        continue;
      }
      const session = choose(row, "Which session was this?", group.sessions);
      action(row, "Create debrief", async () => {
        if (!session.value) throw Error("Choose a session first.");
        const result = await api("/events/" + event.id, {
          session: session.value,
        });
        openReview(group, result.review);
      });
      action(
        row,
        "Ignore",
        async () => {
          await api("/events/" + event.id, {});
          row.remove();
        },
        true,
      );
    }
    for (const g of groups.filter((g) => g.zone)) {
      const row = add(root, "article");
      add(row, "p", g.name + " · " + g.zone);
      action(
        row,
        "Unlink",
        async () => {
          if (
            confirm(
              "Stop automatic imports and remove pending matches for this group?",
            )
          ) {
            await api("/groups/" + g.id + "/unlink", {});
            reload();
          }
        },
        true,
      );
    }
    if (groups.some((g) => !g.zone)) {
      const panel = add(root, "article");
      add(panel, "h3", "Link a recurring meeting");
      const group = choose(
        panel,
        "Course and group",
        groups.filter((g) => !g.zone),
      );
      const link = add(add(panel, "label", "Teams join link"), "input");
      link.type = "url";
      const tz = add(add(panel, "label", "Schedule time zone"), "input");
      tz.value = timezone;
      const consent = add(
        add(
          panel,
          "label",
          "I have permission to import future transcripts for this group and send the text to the configured AI provider. ",
        ),
        "input",
      );
      consent.type = "checkbox";
      action(panel, "Link meeting", async () => {
        if (!group.value || !link.value || !consent.checked)
          throw Error(
            "Choose the group, add its join link and confirm permission.",
          );
        await api("/groups/" + group.value + "/link", {
          url: link.value,
          zone: tz.value,
          consent: true,
        });
        reload();
      });
    } else if (!groups.length)
      add(root, "p", "Create a course and group before linking a meeting.");
  }
  if (!fragment.has("capture")) {
    add(
      root,
      "p",
      data.capture
        ? "TeachFlow Capture · Start the Chrome extension on your Teams call to transcribe locally."
        : "For local audio transcription, install TeachFlow Capture and configure TF_WHISPER_MODEL.",
    );
    return;
  }
  add(capture, "h3", "TeachFlow Capture");
  if (!data.capture) {
    add(
      capture,
      "p",
      "Set TF_WHISPER_MODEL on the server first. Keep the recording tab open.",
    );
    return;
  }
  const extension = fragment.get("capture"),
    ticket = fragment.get("ticket");
  if (!/^[a-p]{32}$/.test(extension) || !ticket || !window.chrome?.runtime)
    throw Error("Open this page from TeachFlow Capture.");
  const send = (message) =>
    chrome.runtime.sendMessage(extension, { ticket, ...message });
  let audio, started;
  const button = action(capture, "Transcribe locally", async () => {
    if (!audio) {
      const chunks = [];
      let offset = 0,
        size;
      do {
        const part = await send({ offset });
        if (!part?.data || part.size > 48000000 || offset >= 48000000)
          throw Error("Transfer unavailable. Retry from Capture.");
        started = part.started;
        size = part.size;
        const bytes = Uint8Array.from(atob(part.data), (c) => c.charCodeAt(0));
        chunks.push(bytes);
        offset += bytes.length;
      } while (offset < size);
      audio = new Blob(chunks, { type: "audio/webm" });
      await send({ done: true });
    }
    notice.textContent = "Transcribing locally. Keep this tab open.";
    const response = await fetch("/api/v1/meetings/transcribe", {
      method: "POST",
      headers: { "X-TeachFlow": owner, "X-Capture-Consent": "confirmed" },
      body: audio,
    });
    const result = await response.json();
    if (!response.ok)
      throw Error(result.error?.message || "Transcription failed.");
    audio = null;
    button.remove();
    notice.textContent =
      "Check the transcript before sharing it with your AI provider.";
    const notes = add(add(capture, "label", "Transcript (WebVTT)"), "textarea");
    notes.rows = 8;
    notes.value = result.text;
    const group = choose(capture, "Course and group", groups);
    const session = choose(capture, "Session", []);
    group.onchange = async () => {
      const g = groups.find((g) => g.id === group.value);
      session.length = 1;
      if (!g) return;
      for (const item of g.sessions)
        session.add(new Option(item.title, item.session_id));
      try {
        const match = await api("/groups/" + g.id + "/match", {
          started,
          zone: g.zone || timezone,
        });
        if (group.value === g.id && !session.value)
          session.value = match.session || "";
      } catch (e) {
        notice.textContent = e.message;
      }
    };
    action(capture, "Analyze and open debrief", async () => {
      if (!session.value) throw Error("Choose a group and session.");
      const g = groups.find((g) => g.id === group.value);
      const review = await api(
        "/groups/" + g.id + "/sessions/" + session.value + "/capture",
        { transcript: notes.value },
      );
      openReview(g, review.id);
    });
  });
}
