"""Optional Chromium acceptance checks against the explicitly labelled replay server."""

import os
import shutil
from io import BytesIO
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from pypdf import PdfWriter

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def verify(url, course):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=os.environ.get("TEACHFLOW_CHROMIUM")
            or shutil.which("chromium")
        )
        page = browser.new_page(viewport={"width": 1440, "height": 920})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(7000)
        action = lambda name: page.locator(f'[data-action="{name}"]').first
        page.goto(url)
        expect(page.locator("#fixture-mode")).to_be_visible()
        expect(page.locator("#course-select")).to_have_value(course)
        action("suggestions").click()
        interests = page.get_by_label("Technology, topic or blog", exact=True)
        github = page.get_by_role("switch", name="GitHub Trending")
        brave = page.get_by_role("switch", name="Brave Search")
        keenable = page.get_by_role("switch", name="Keenable Search")
        keenable.check()
        github.check()
        brave.check()
        action("dashboard").click()
        action("suggestions").click()
        expect(github).to_be_checked()
        expect(brave).to_be_checked()
        expect(keenable).to_be_checked()
        keenable.uncheck()
        github.uncheck()
        brave.uncheck()
        expect(github).to_be_enabled()
        interests.fill("Studio lighting")
        page.get_by_role("button", name="Add interest").click()
        toggle = page.get_by_role("button", name="Show all interests")
        expect(page.get_by_role("list", name="Saved interests")).to_be_hidden()
        toggle.click()
        interests.fill("Temporary topic")
        page.get_by_role("button", name="Add interest").click()
        chip = page.get_by_role("listitem").filter(has_text="Temporary topic")
        chip.hover()
        chip.get_by_role("button", name="Remove Temporary topic").click()
        expect(chip).to_have_count(0)
        action("dashboard").click()
        action("suggestions").click()
        toggle.click()
        expect(page.get_by_role("list", name="Saved interests")).to_contain_text("Studio lighting")
        expect(chip).to_have_count(0)
        page.get_by_role("button", name="Hide interests").click()
        page.evaluate("""() => {
            const original = window.fetch;
            window.fetch = async (...args) => {
                if (String(args[0]).endsWith('/suggestions/generate')) {
                    window.fetch = original;
                    await new Promise(resolve => { window.releaseSuggestions = resolve; });
                }
                return original(...args);
            };
        }""")
        action("generate-suggestions").click()
        expect(action("generate-suggestions")).to_be_disabled()
        expect(action("generate-suggestions").locator(".book-loader")).to_be_visible()
        with page.expect_response(lambda response: response.url.endswith("/suggestions/generate")) as generated:
            page.evaluate("window.releaseSuggestions()")
        assert generated.value.ok, generated.value.text()
        card = page.locator('[data-finding]').filter(has_text="Trace one worked example")
        expect(card.get_by_role("button", name="Approve")).to_be_hidden()
        card.get_by_text("More details", exact=True).click()
        expect(card.get_by_text("Add content to", exact=False)).to_be_visible()
        card.get_by_role("button",name="Approve",exact=True).click()
        expect(page.locator(".decision-history [data-finding]").filter(has_text="Trace one worked example")).to_have_count(1)
        page.get_by_text("Decision history", exact=True).click()
        card.get_by_text("More details", exact=True).click()
        expect(card).to_contain_text("approved")
        action("dashboard").click()
        expect(page.locator("section").filter(has=page.get_by_role("heading", name="Latest approved suggestions")).last).to_contain_text("Trace one worked example")
        choose_group = page.get_by_role("button", name="Select group")
        choose_group.click()
        page.get_by_role("option", name="Saturday group").click()
        expect(page.get_by_role("button", name="Open Functions")).to_have_count(0)
        choose_group.click()
        page.get_by_role("option", name="Monday group").click()
        page.get_by_role("button", name="Open Functions").first.click()
        expect(page.locator("#session-detail-panel")).to_contain_text("Explain function arguments")
        page.route(
            "**/api/v1/courses",
            lambda route: route.fulfill(status=503, json={"error": {"message": "Local retry check"}}),
            times=1,
        )
        action("materials").click()
        expect(page.get_by_role("alert")).to_contain_text("Local retry check")
        page.get_by_role("button", name="Retry", exact=True).click()
        expect(page.get_by_role("heading", name="functions.md")).to_be_visible()
        expect(page.get_by_text("Functions, lines", exact=False).first).to_be_visible()
        action("roadmap").click()
        expect(page.locator('[data-action="roadmap-list"], [data-action="roadmap-progress"]')).to_have_count(0)
        page.locator('[data-action="select-node"][data-id="functions"]').press("Enter")
        expect(page.locator("#session-detail-panel")).to_contain_text("Explain function arguments")
        action("approvals").click()
        history = page.locator(".decision-history")
        expect(history.locator("ul")).to_be_hidden()
        history.get_by_text("Approval history", exact=True).click()
        expect(history.locator("ul")).to_be_visible()
        expect(page.get_by_text("No records to show.")).to_be_visible()
        page.route("**/assistant/models", lambda route: route.fulfill(json=[
            {"id":"default","label":"Automatic"}, {"id":"primary","label":"Demo model"}
        ]))
        action("assistant").click()
        page.wait_for_load_state("networkidle")
        field = page.get_by_label("Question", exact=True)
        expect(page.get_by_role("button", name="Chat scope")).to_have_text("General chat")
        expect(page.locator("#assistant-model option")).to_have_count(2)
        page.get_by_role("button", name="Assistant model").click()
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        expect(page.get_by_role("button", name="Assistant model")).to_have_text("Demo model")
        page.get_by_role("button", name="Assistant model").click()
        page.keyboard.press("ArrowUp")
        page.keyboard.press("Enter")
        field.fill("How should I test the exercise?")
        page.get_by_role("button", name="Ask", exact=True).click()
        expect(page.locator('[role="log"]')).to_contain_text("two positive integers")
        page.get_by_role("button", name="Chat scope").click()
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        expect(page.get_by_role("button", name="Chat scope")).to_contain_text("Python Development")
        field.fill("What is a loop?")
        # One local transport failure checks that retry preserves the question.
        page.route(
            "**/assistant",
            lambda route: route.fulfill(
                status=503, json={"error": {"message": "Demo retry"}}
            ),
            times=1,
        )
        page.get_by_role("button", name="Ask", exact=True).click()
        expect(
            page.get_by_text("Demo retry. Press Ask to retry.", exact=False).or_(
                page.get_by_text("Demo retry Press Ask to retry.", exact=False)
            )
        ).to_be_visible()
        page.get_by_role("button", name="Ask", exact=True).click()
        expect(page.locator('[role="log"]')).to_contain_text("loops.txt")
        rename = page.get_by_role("button", name="Rename chat")
        title = page.get_by_role("textbox", name="Conversation name")
        rename.click()
        title.fill("Loops revision")
        title.press("Enter")
        expect(page.get_by_role("heading", name="Loops revision")).to_be_visible()
        rename.click()
        title.fill("Cancelled edit")
        title.press("Escape")
        expect(page.get_by_role("heading", name="Loops revision")).to_be_visible()
        page.evaluate("""() => {
            sessionStorage.removeItem('teachflow.mic');
            window.SpeechRecognition = class {
                start() { window.testSpeech=this; this.onstart(); }
                stop() { this.onend(); }
            };
        }""")
        mic = page.get_by_role("button", name="Start dictation")
        expect(mic.locator("svg")).to_be_visible()
        mic.click()
        page.get_by_role("button", name="Cancel", exact=True).last.click()
        mic.click()
        page.get_by_role("button", name="Start listening").click()
        expect(page.locator(".sound-wave")).to_be_visible()
        page.evaluate("window.firstSpeech=window.testSpeech; window.testSpeech.onend()")
        page.wait_for_function("window.testSpeech !== window.firstSpeech && window.testSpeech.continuous")
        page.get_by_role("button", name="Stop dictation").click()
        expect(page.locator(".sound-wave")).to_be_hidden()
        action("roadmap").click()
        page.locator("[data-action=select-node][data-id=functions]").click()
        action("open-session-review").click()
        expect(page.get_by_role("heading", name="Automatic folder import")).to_be_visible()
        expect(page.get_by_role("region", name="Folder setup instructions")).to_contain_text("TRANSCRIPT_WATCH_DIR")
        expect(page.get_by_role("button", name="Review transcript", exact=True)).to_be_hidden()
        page.get_by_role("button", name="Refresh reviews").click()
        page.locator("#transcript-file").set_input_files(
            str(EXAMPLES / "transcript.txt")
        )
        page.locator("#upload-transcript").click()
        expect(page.locator("blockquote")).to_contain_text(
            "A function accepts arguments"
        )
        # Navigate from the pending queue to an existing review and package.
        action("approvals").click()
        pending_review = page.locator('[data-action="review-pending"][data-kind="review"]')
        expect(page.get_by_role("heading", name="Transcript: transcript.txt")).to_be_visible()
        expect(page.locator(".nav-count")).to_have_text("1")
        pending_review.click()
        expect(page.locator("blockquote")).to_contain_text("A function accepts arguments")
        for checkbox in page.locator('[name=confirmed]').all():
            checkbox.check()
        page.locator("#approve-review").click()
        page.locator("#package").click()
        expect(page.locator("[data-item=summary]")).to_be_visible()
        action("approvals").click()
        page.locator('[data-action="review-pending"][data-kind="package"]').click()
        for key in ("summary", "recap", "homework", "group_message"):
            section = page.locator(f'[data-item="{key}"]')
            section.locator("textarea").fill("Edited demo " + key)
            section.get_by_role("button", name="Approve item").click()
            expect(section.get_by_role("button", name="Copy")).to_be_visible()
        action("approvals").click()
        expect(page.locator(".nav-count")).to_have_text("0")
        expect(page.locator('[data-action="review-pending"]')).to_have_count(0)
        page.reload()
        expect(page.locator("#course-select")).to_have_value(course)
        action("roadmap").click()
        page.locator('[data-action="select-node"][data-id="loops"]').click()
        expect(page.locator("#session-detail-panel")).to_contain_text("loops.txt")
        expect(page.locator("#session-detail-panel")).to_contain_text("Chars 0")
        action("edit-roadmap").click()
        expect(action("save-draft")).to_be_visible()
        page.locator('[data-action="select-node"][data-id="loops"]').click()
        expect(page.locator("#topic-memberships option:checked")).to_have_count(2)
        expect(page.locator("#session-citations option:checked")).to_contain_text("loops.txt")
        action("save-draft").click()
        expect(page.locator(".toast").last).to_contain_text("Roadmap draft saved")
        action("approvals").click()
        page.locator('[data-action="review-pending"][data-kind="roadmap"]').click()
        expect(page.locator("#edit-title")).to_be_visible()
        action("approve").click()
        expect(action("edit-roadmap")).to_be_visible()
        action("new-course").click()
        page.locator("#name").fill("Browser setup")
        action("continue").click()
        page.locator("#calendar-file").set_input_files(
            str(EXAMPLES / "schedules/monday.csv")
        )
        expect(action("confirm-calendar")).to_be_enabled()
        page.locator("[data-gfield=name]").last.fill("Edited Monday")
        action("confirm-calendar").click()
        action("add-group").click()
        page.locator("[data-gfield=name]").last.fill("Manual group")
        action("continue").click()
        page.locator("#file-input").set_input_files(
            {
                "name": "slides.pptx",
                "mimeType": "application/octet-stream",
                "buffer": b"synthetic unsupported file",
            }
        )
        expect(page.locator(".toast").last).to_contain_text("Export DOCX or PPTX")
        expect(page.locator(".file-info")).to_have_count(0)
        pdf = PdfWriter()
        pdf.add_blank_page(width=72, height=72)
        blank_page = BytesIO()
        pdf.write(blank_page)
        page.locator("#file-input").set_input_files({
            "name": "no-text.pdf", "mimeType": "application/pdf", "buffer": blank_page.getvalue()
        })
        expect(page.locator(".file-info", has_text="no-text.pdf")).to_contain_text("supply a text export")
        page.locator("#file-input").set_input_files(
            str(EXAMPLES / "materials/loops.txt")
        )
        expect(page.locator(".file-info", has_text="loops.txt")).to_contain_text("processed")
        generated = []
        page.on(
            "request",
            lambda req: (
                generated.append(req.headers.get("idempotency-key"))
                if req.url.endswith("/planning-jobs")
                else None
            ),
        )
        pending = []
        page.route("**/planning-jobs", lambda route: pending.append(route), times=1)
        action("continue").click()
        expect(page.locator(".generation-status .book-loader")).to_be_visible()
        for _ in range(250):
            if pending:
                break
            page.wait_for_timeout(20)
        assert pending, "Generation request did not reach the provider boundary"
        pending[0].fulfill(status=502, json={"error":{"message":"AI provider returned HTTP 400: the model failed to produce valid JSON."}})
        expect(page.get_by_role("alert")).to_contain_text("failed to produce valid JSON")
        expect(page.locator(".generation-status .book-loader")).to_have_count(0)
        page.route("**/planning-jobs", lambda route: route.fulfill(
            status=202, json={"status": "running", "message": "Outline 1 of 3"}
        ), times=1)
        action("retry-gen").click()
        expect(page.locator(".generation-status")).to_contain_text("Outline 1 of 3")
        page.reload()
        page.locator("#edit-title").wait_for()
        page.get_by_role("button", name="Back to edit").click()
        action("continue").click()
        expect(page.locator("#edit-title")).to_be_visible()
        assert len(generated) == 4 and generated[0] and generated[0] == generated[1] == generated[2] and generated[2] != generated[3], (
            generated
        )
        page.locator("[data-action=select-node][data-id=practice]").click()
        goals = page.locator(".goal-line-input")
        action("add-goal").click()
        goals.first.fill("Remove this edited goal")
        goals.last.fill("Keep this edited goal")
        action("remove-goal").click()
        expect(goals).to_have_count(1)
        expect(goals.first).to_have_value("Keep this edited goal")
        page.locator("#edit-title").fill("Unsaved session title")
        action("delete-topic").click()
        expect(page.locator(".toast").first).to_be_visible()
        expect(page.locator("#edit-title")).to_have_value("Unsaved session title")
        expect(page.locator(".toast")).to_have_count(0, timeout=5500)
        expect(page.locator("#edit-title")).to_have_value("Unsaved session title")
        action("approve").click()
        expect(action("edit-roadmap")).to_be_visible()
        page.set_viewport_size({"width": 390, "height": 844})
        mobile_session = page.locator('[data-action="select-node"]').filter(has_text="Unsaved session title")
        mobile_session.scroll_into_view_if_needed()
        mobile_session.press("Enter")
        expect(page.locator("#session-detail-panel")).to_contain_text("Unsaved session title")
        assert not errors, errors
        from navigation_browser import verify_navigation

        verify_navigation(browser, url)
        page.set_viewport_size({"width": 1440, "height": 920})
        target = page.locator("#course-select").input_value()
        base = f"{url}/api/v1/courses/{target}"
        for row in page.request.get(base + "/groups").json():
            assert page.request.delete(base + "/groups/" + row["id"]).ok
        page.reload()
        action("roadmap").click()
        page.locator("[data-action=select-node][data-id=practice]").first.click()
        goal = page.locator('[data-action="toggle-goal"]').first
        expect(goal).to_have_attribute("aria-pressed", "false")
        with page.expect_response(lambda r: r.request.method=="PUT" and r.url.endswith("/progress")) as saved:
            goal.click()
        assert saved.value.ok
        expect(goal).to_have_attribute("aria-pressed", "true")
        page.reload()
        action("roadmap").click()
        page.locator("[data-action=select-node][data-id=practice]").first.click()
        expect(goal).to_have_attribute("aria-pressed", "true")
        goal.click()
        expect(goal).to_have_attribute("aria-pressed", "false")
        assert len(page.request.get(base + "/groups").json()) == 1
        page.goto(url + "/timing")
        rows = page.locator("tbody tr")
        expect(rows).to_have_count(6)
        for row in rows.all():
            assert int(row.locator("td").nth(1).inner_text()) > 0, row.inner_text()
            row.get_by_role("spinbutton").fill("120")
            assert abs(float(row.locator("td").nth(4).inner_text())
                       - (120 - float(row.locator("td").nth(2).inner_text()))) < 0.11
        browser.close()
        print(
            "PASS · Chromium setup, regeneration, toast typing, keyboard and mobile roadmap, reviews, approvals, assistant retry and citations"
        )
