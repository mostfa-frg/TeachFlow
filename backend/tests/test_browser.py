"""Opt-in Chromium workflow. Requires an isolated disposable PostgreSQL database."""

import os
import socket
import time
from dataclasses import replace
from datetime import UTC
from threading import Thread
from uuid import uuid4

import pytest
import uvicorn
from app.api.v1 import router
from app.api.v1.router import get_roadmap_generator
from app.db import hosted
from app.main import app
from test_api import StubGenerator
from test_graph import proposal


class BrowserProvider(StubGenerator):
    async def generate_structured(self, context, schema, instructions):
        if schema.__name__ == "GeneratedCoverage":
            return schema(
                findings=[
                    {
                        "objective_index": i,
                        "status": "unclear",
                        "confidence": 0,
                        "reason": "Check manually.",
                        "evidence": [],
                    }
                    for i, _ in enumerate(context["objectives"])
                ]
            )
        if schema.__name__ == "PackageDraft":
            return schema(
                **dict.fromkeys(schema.model_fields, "Review Python concepts.")
            )
        return schema(answer="Practice Python")


@pytest.mark.skipif(
    not hosted or os.getenv("TF_TEST_BROWSER") != "1" or os.getenv("TF_TEST_PG") != "1",
    reason="Requires disposable PostgreSQL and Chromium",
)
def test_instructor_workflow(tmp_path, monkeypatch):
    from datetime import datetime, timedelta

    from app import msgraph
    from cryptography.fernet import Fernet
    from playwright.sync_api import sync_playwright

    for key, value in {
        "CLIENT_ID": "fixture",
        "CLIENT_SECRET": "fixture",
        "REDIRECT_URI": "http://localhost/account",
        "TOKEN_KEY": Fernet.generate_key().decode(),
    }.items():
        monkeypatch.setenv("TEAMS_" + key, value)
    monkeypatch.setattr(
        msgraph,
        "exchange",
        lambda **kwargs: ("access", msgraph.vault().encrypt(b"fixture").decode()),
    )
    monkeypatch.setattr(msgraph.Graph, "resolve", lambda self, url: "lesson")
    started = (datetime.now(UTC) + timedelta(days=1)).replace(hour=2, minute=0)
    monkeypatch.setattr(
        msgraph.Graph,
        "transcripts",
        lambda self, m: [{"id": "1", "createdDateTime": started.isoformat()}],
    )
    monkeypatch.setattr(
        msgraph.Graph,
        "content",
        lambda self, m, t: (
            b"WEBVTT\n\n00:00.000 --> 00:05.000\nExplain the key concepts."
        ),
    )
    invite = uuid4().hex
    monkeypatch.setenv("TEACHFLOW_INVITE", invite)
    monkeypatch.setenv("TF_LOCAL_HTTP", "1")
    monkeypatch.setattr(router, "settings", replace(router.settings, data_dir=tmp_path))
    monkeypatch.setitem(
        app.dependency_overrides,
        get_roadmap_generator,
        lambda: BrowserProvider(proposal()),
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(300):
                if server.started or not thread.is_alive():
                    break
                time.sleep(0.1)
            assert server.started
            with sync_playwright() as p:
                workflow(p, f"http://127.0.0.1:{sock.getsockname()[1]}/", invite)
        finally:
            server.should_exit = True
            thread.join(10)


def workflow(p, url, invite):
    from playwright.sync_api import expect

    errors = []
    b = p.chromium.launch(executable_path=os.getenv("TEACHFLOW_CHROMIUM"))

    def signup(email):
        page = b.new_page(viewport={"width": 1440, "height": 920})
        page.set_default_timeout(12000)
        page.on("pageerror", errors.append)
        page.goto(url)
        page.click("#toggle")
        for key, value in {
            "email": email,
            "password": "testPassphrase!",
            "invite": invite,
        }.items():
            page.fill("[name=" + key + "]", value)
        page.click("#login button:first-of-type")
        for key, value in {
            "name": "Mary",
            "subject": "Data",
            "style": "Simple",
        }.items():
            page.fill("[name=" + key + "]", value)
        page.click("#profile button:first-of-type")
        page.wait_for_selector("[data-action=create]")
        return page

    recipient_email = uuid4().hex + "@example.com"
    other = signup(recipient_email)
    recipient = other.locator("body").get_attribute("data-owner")
    page = signup(uuid4().hex + "@example.com")

    def act(name):
        page.locator('[data-action="' + name + '"]').first.click()

    act("create")
    page.fill("#name", "Course test")
    act("continue")
    page.locator("#calendar-file").set_input_files("examples/schedules/monday.csv")
    act("confirm-calendar")
    act("continue")
    page.locator("#file-input").set_input_files("examples/materials/loops.txt")
    expect(page.locator(".file-info").first).to_contain_text("processed")
    act("continue")
    page.fill("#edit-title", "Learn Python")
    act("approve")
    page.wait_for_selector("[data-action=edit-roadmap]")
    page.locator("[data-action=edit-roadmap]").click()
    page.wait_for_selector("#edit-title")
    page.locator("[data-action=select-node][data-id=practice-session]").click()
    page.locator("[data-action=remove-prereq][data-type=reinforces]").click()
    # Choose a relationship through the actual editor controls.
    page.locator("#prereq-picker").select_option("foundation-practice", force=True)
    page.locator("#link-kind").select_option("extends", force=True)
    page.locator("#link-note").fill("Edited in the browser")
    page.locator("[data-action=add-prereq]").click()
    assert page.locator("#prereq-picker").input_value() == ""
    assert page.locator("#link-note").input_value() == ""
    page.locator("[data-action=approve]").click()
    page.locator("[data-action=edit-roadmap]").wait_for()
    page.reload()
    page.locator("#course-select").wait_for(state="attached")
    page.locator("[data-action=roadmap]").first.click()
    page.locator("[data-action=select-node][data-id=practice-session]").click()
    panel = page.locator("#session-detail-panel")
    assert (
        "Edited in the browser" in panel.inner_text()
        and "extends" in panel.inner_text()
    )
    assert "depends_on" in panel.inner_text()
    page.locator("[data-action=select-node][data-id=foundation-practice]").click()
    assert "prerequisite" in panel.inner_text() and not errors, errors

    act("materials")
    page.get_by_role("heading", name="loops.txt").first.wait_for()
    act("suggestions")
    page.get_by_label("Technology, topic or blog", exact=True).fill("Lighting")
    page.get_by_role("button", name="Add interest").click()
    act("assistant")
    page.fill("#chat-question", "Hello")
    page.click("#assistant-workspace button[type=submit]")
    page.wait_for_selector(".chat-response")
    act("roadmap")
    page.locator("[data-action=select-node]").first.click()
    act("open-session-review")
    page.locator("#transcript-file").set_input_files("examples/transcript.txt")
    page.click("#upload-transcript")
    page.wait_for_selector("#approve-review")
    page.locator("[data-find]").first.click()
    page.locator("[data-source] pre").evaluate("""el=>{
      const range=document.createRange();
      range.setStart(el.firstChild,0);
      range.setEnd(el.firstChild,10);
      window.getSelection().removeAllRanges();
      window.getSelection().addRange(range);
    }""")
    page.click("[data-attach]")
    expect(page.locator("[data-quotes] blockquote span").first).to_have_text(
        "A function"
    )
    page.click("#save-findings")
    page.wait_for_selector("#approve-review:enabled")
    act("roadmap")
    page.locator("[data-action=select-node]").first.click()
    act("open-session-review")
    page.fill(
        "#session-notes",
        "Today we covered the key concepts with a practical exercise. We discussed examples.",
    )
    page.click("#upload-transcript")
    page.locator("[data-use]").first.click()
    page.locator("[data-quotes] blockquote").first.wait_for()
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    page.set_viewport_size({"width": 1440, "height": 920})
    page.locator("[data-remove]").first.click()
    page.locator("[data-use]").first.click()
    page.locator("fieldset select").first.select_option("partial")
    page.locator("[name=reason]").first.fill("Revisit key concepts next week.")
    page.click("#save-findings")
    page.get_by_text("1 partial", exact=False).first.wait_for()
    page.locator("[data-quotes] blockquote").first.wait_for()
    page.click("#approve-review")
    expect(page.locator("[data-next]")).to_contain_text(
        "Revisit key concepts next week."
    )
    page.click("#package")
    for key in ("summary", "recap", "homework", "group_message"):
        section = page.locator("[data-item=" + key + "]")
        section.locator("textarea").fill("Checked " + key)
        section.get_by_role("button", name="Approve item").click()
        section.get_by_role("button", name="Copy").wait_for()

    act("approvals")
    page.click("[data-handoff]")
    page.fill("[name=recipient]", recipient)
    page.click("dialog [type=submit]")
    page.wait_for_selector("dialog", state="detached")
    page = other
    page.click('a[href="/account"]')
    page.get_by_role("button", name="Accept").click()
    page.wait_for_selector("[data-handoff]")
    act("roadmap")
    page.locator(".reference-roadmap").wait_for()
    for width in (768, 390, 320):
        page.set_viewport_size({"width": width, "height": 844})
        page.evaluate("document.fonts.ready")
        page.evaluate(
            "Promise.all(document.getAnimations().filter(a => a.effect.getTiming().iterations===1).map(a=>a.finished.catch(()=>{})))"
        )
        assert page.evaluate(
            'document.documentElement.scrollWidth === innerWidth && document.querySelector(".topbar").scrollWidth <= document.querySelector(".topbar").clientWidth'
        )
    expect(page.locator(".topbar-group-delete")).to_have_accessible_name(
        "Delete selected group"
    )
    expect(page.locator(".delete-label")).to_be_visible()
    page.click('a[href="/account"]')
    page.click("#logout")
    page.wait_for_selector("#toggle")
    page.fill("[name=email]", recipient_email)
    page.fill("[name=password]", "testPassphrase!")
    page.click("#login button:first-of-type")
    page.wait_for_selector("[data-handoff]")
    assert page.locator("body").get_attribute("data-owner") == recipient
    check_teams(page, url)
    if os.getenv("TF_TEST_CAPTURE") == "1":
        from capture_browser import check_capture

        check_capture(page, url)
    assert not errors, errors
    b.close()


def check_teams(page, url):
    """Intercept the Microsoft consent screen. Exercise the real account page and database."""
    from urllib.parse import parse_qs, urlsplit

    def consent(route):
        state = parse_qs(urlsplit(route.request.url).query)["state"][0]
        route.fulfill(
            status=302,
            headers={"Location": url + "account#code=fixture&state=" + state},
            body="",
        )

    page.route("https://login.microsoftonline.com/**", consent)
    page.goto(url + "account")
    page.get_by_text("Connect Microsoft Teams", exact=True).click()
    panel = page.locator("#meetings")
    panel.locator("select").first.select_option(index=1)
    panel.locator("input[type=url]").fill("https://teams.microsoft.com/meet/123")
    panel.locator("input[type=checkbox]").check()
    panel.get_by_text("Link meeting", exact=True).click()
    panel.get_by_text("Unlink", exact=True).wait_for()
    panel.get_by_text("Sync now", exact=True).click()
    panel.get_by_label("Which session was this?").select_option(index=1)
    panel.get_by_text("Create debrief", exact=True).click()
    page.wait_for_selector("#approve-follow")
    assert "Teams" in page.locator(".debrief").inner_text()
    page.click("#approve-follow")
    page.wait_for_selector("[data-item=homework]")
