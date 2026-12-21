"""Capture README screenshots from the explicitly labelled synthetic replay demo.

Usage (from the repository root):
    python scripts/capture_screenshots.py

The script starts an isolated fixture server in a temporary SQLite directory,
runs the recorded walkthrough, then drives Chromium through the instructor
screens and writes PNG files to ``docs/images/``. No live AI provider is called.
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
OUT = ROOT / "docs" / "images"
sys.path.insert(0, str(ROOT / "scripts"))

from demo_walkthrough import walkthrough  # noqa: E402


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _start_server(port: int, temp: str):
    env = dict(
        os.environ,
        TEACHFLOW_DATA_DIR=temp,
        TEACHFLOW_REPLAY_RUN=uuid4().hex,
        TEACHFLOW_OUTLINE="0",
        DATABASE_URL="sqlite:///" + Path(temp, "demo.db").as_posix(),
        LLM_API_KEY="",
        COURSE_UPDATES_ENABLED="false",
        TRANSCRIPT_WATCH_DIR="",
        PYTHONPATH=os.pathsep.join([str(ROOT / "backend"), str(ROOT / "scripts")]),
    )
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT / "backend",
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "fixture_app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        env=env,
        cwd=ROOT / "backend",
    )
    url = f"http://127.0.0.1:{port}"
    with httpx.Client(base_url=url, trust_env=False, timeout=10) as api:
        for _ in range(150):
            if server.poll() is not None:
                raise RuntimeError("Screenshot fixture server exited.")
            try:
                if api.get("/health/ready").is_success:
                    break
            except httpx.ConnectError:
                pass
            time.sleep(0.1)
        else:
            raise RuntimeError("Screenshot fixture server did not become ready.")
        course = walkthrough(api)
    return server, url, course


def _chromium_executable() -> str | None:
    candidates = [os.environ.get("TEACHFLOW_CHROMIUM"), shutil.which("chromium")]
    cache = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
    if cache.is_dir():
        for folder in sorted(cache.glob("chromium-*"), reverse=True):
            candidates.extend(str(path) for path in folder.glob("chrome-win*/chrome.exe"))
    return next((str(path) for path in candidates if path and Path(path).exists()), None)


def _capture(url: str, course: str) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as pw:
        executable = _chromium_executable()
        browser = (
            pw.chromium.launch(executable_path=executable)
            if executable
            else pw.chromium.launch()
        )
        page = browser.new_page(viewport={"width": 1360, "height": 880})
        page.set_default_timeout(8000)
        action = lambda name: page.locator(f'[data-action="{name}"]').first

        def shot(name: str, settle_ms: int = 350) -> None:
            if settle_ms:
                page.wait_for_timeout(settle_ms)
            page.screenshot(path=str(OUT / name))
            print("saved", name, flush=True)

        page.goto(url)
        expect(page.locator("#fixture-mode")).to_be_visible()
        expect(page.locator("#course-select")).to_have_value(course)

        choose_group = page.get_by_role("button", name="Select group")
        choose_group.click()
        page.get_by_role("option", name="Monday group").click()
        page.wait_for_timeout(300)
        shot("01-dashboard.png")

        action("materials").click()
        expect(page.get_by_role("heading", name="functions.md")).to_be_visible()
        shot("02-materials.png")

        action("roadmap").click()
        page.locator('[data-action="select-node"][data-id="functions"]').first.click()
        expect(page.locator("#session-detail-panel")).to_contain_text(
            "Explain function arguments"
        )
        shot("03-roadmap.png")

        action("open-session-review").click()
        expect(
            page.get_by_role("heading", name="Automatic folder import")
        ).to_be_visible()
        page.locator("#transcript-file").set_input_files(
            str(EXAMPLES / "transcript.txt")
        )
        page.locator("#upload-transcript").click()
        expect(page.locator("blockquote")).to_contain_text(
            "A function accepts arguments"
        )
        shot("04-session-review.png")

        action("approvals").click()
        history = page.locator(".decision-history").filter(has_text="Approval history")
        expect(history.first).to_be_visible()
        page.wait_for_timeout(600)
        history.first.evaluate("node => { node.open = true }")
        shot("05-approvals.png", settle_ms=50)

        action("assistant").click()
        page.locator("#assistant-scope").select_option(course + "/", force=True)
        expect(page.get_by_role("button", name="Chat scope")).to_contain_text(
            "Python Development"
        )
        page.get_by_label("Question", exact=True).fill("What is a loop?")
        page.get_by_role("button", name="Ask", exact=True).click()
        expect(page.locator('[role="log"]')).to_contain_text("loops.txt")
        sources = page.get_by_text("Sources (1)", exact=True)
        if sources.count():
            sources.click()
            page.wait_for_timeout(300)
        shot("06-assistant.png")

        action("suggestions").click()
        interests = page.get_by_label("Technology, topic or blog", exact=True)
        interests.fill("Studio lighting")
        page.get_by_role("button", name="Add interest").click()
        action("generate-suggestions").click()
        expect(page.locator("[data-finding]").first).to_be_visible()
        expect(page.locator("[data-finding]").filter(has_text="Trace one worked example")).to_have_count(1)
        shot("07-suggestions.png")

        page.goto(url + "/evaluation")
        expect(page.get_by_role("heading", name="AI Evaluation Dashboard")).to_be_visible()
        expect(page.locator("#offline-evaluation")).to_be_visible()
        shot("08-evaluation-dashboard.png", settle_ms=500)
        browser.close()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    port = _port()
    with tempfile.TemporaryDirectory() as temp:
        server, url, course = _start_server(port, temp)
        try:
            _capture(url, course)
        finally:
            server.terminate()
            server.wait(timeout=10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
