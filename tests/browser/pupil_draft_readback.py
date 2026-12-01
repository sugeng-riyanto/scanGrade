"""Run with Playwright and the project venv: PYTHONPATH=. python tests/browser/pupil_draft_readback.py."""
import os
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from deploy import fixture_app


def check(server, browser):
    exam = server.db.tables["exams"][0]
    exam.update(total_questions=1, question_types={"0": "essay_text"},
                answer_key={}, question_weights={"0": 100}, fullscreen_required=False,
                anti_cheat_enabled=False)
    base = server.base_url
    ctx = browser.new_context()
    ctx.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/") else route.abort())
    page = ctx.new_page()
    page.clock.install()
    page.goto(base + "/auth/login-user")
    page.locator("input[name=email]").fill(fixture_app.PUPIL_EMAIL)
    page.locator("input[name=password]").fill(fixture_app.PASSWORD)
    page.locator("button[type=submit]:visible").first.click()
    page.wait_for_url("**/student/**")
    page.goto(base + "/student/exams/" + exam["id"])
    page.get_by_text("I agree & start the exam", exact=True).click()
    editor = page.locator(".sg-essay-para:visible").first
    answer = "Energi الطاقة 能量 x² = 25"

    def sync(response):
        return response.url.endswith("/api/student/sync-draft") and answer in (response.request.post_data or "")

    with patch.object(fixture_app._Query, "update", side_effect=RuntimeError("fixture write failure")):
        with page.expect_response(sync) as failed:
            editor.fill(answer)
            page.clock.fast_forward(61000)
        assert failed.value.status == 503 and failed.value.json()["saved"] is False
    with page.expect_response(sync) as retried:
        page.clock.fast_forward(61000)
    assert retried.value.ok and retried.value.json()["saved"] is True
    status = page.request.get(base + "/student/attempt-status/" + exam["id"] + "?answers=1")
    assert status.ok and status.json()["answers"]["0"]["text"] == answer
    page.reload()
    expect(editor).to_have_text(answer)
    page.evaluate("localStorage.clear(); sessionStorage.clear()")
    page.reload()
    expect(editor).to_have_text(answer)
    ctx.close()


if __name__ == "__main__":
    server = fixture_app.serve()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ.get("SG_CHROME"))
            check(server, browser)
            browser.close()
        print("PASS: failed write, retry, server readback, reload and cache-free recovery")
    finally:
        server.stop()
