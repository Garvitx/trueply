"""The web app in a real browser, and attacks on it from outside."""

import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from fake_llm import FakeLLM, answer
from helpers import brain, set_up
from trueply.pipeline import Run
from trueply.web.server import create_app
from mock_site import MockSite
from playwright.sync_api import expect, sync_playwright
from test_setup import sample_map

APPLY = Path(sys.executable).parent / "apply"
PDF = Path(__file__).with_name("sample-resume.pdf")


@pytest.fixture
def site():
    with MockSite() as site:
        yield site


@pytest.fixture
def app(tmp_path, monkeypatch):
    """start(...) runs the web app in this process and returns its address."""
    monkeypatch.setattr(Run, "confirm_seconds", 3)
    running = []

    def start(llm=brain, ready=True, work=True, **settings):
        fake = FakeLLM(llm)
        set_up(tmp_path, fake, **settings)
        if not ready:
            for file in (tmp_path / "profile").iterdir():
                file.unlink()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(create_app(tmp_path, port, work=work), host="127.0.0.1", port=port, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        while not server.started:
            time.sleep(0.02)
        running.append((server, thread, fake))
        start.folder, start.fake = tmp_path, fake
        return f"http://127.0.0.1:{port}"

    yield start
    for server, thread, fake in running:
        server.should_exit = True
        thread.join(10)
        fake.close()


@pytest.fixture
def page():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.problems = []
        page.on("pageerror", lambda e: page.problems.append(str(e)))
        page.on("console", lambda m: page.problems.append(m.text) if m.type == "error" else None)
        page.set_default_timeout(15000)
        yield page
        assert page.problems == []
        browser.close()


def add(page, address, *urls, dry_run=False):
    page.goto(address)
    page.get_by_label("Job links").fill("\n".join(urls))
    if dry_run:
        page.get_by_role("switch").check()
    page.get_by_role("button", name="Apply", exact=True).click()


def test_everything_from_the_web_app_alone(app, page, site):
    """Set up the profile, apply, fix a parked job, and see exactly what was sent."""
    def llm(body):
        name = body["response_format"]["json_schema"]["name"]
        if name == "ResumeMap":
            return sample_map(body)
        if name == "Fit":
            return answer({"matches": [{"requirement": i, "met": "no", "fact_ids": []} for i in (1, 2, 3)]})
        if name == "Tailored":
            return answer({"summary": {"text": "Software Engineer at KiranaLoop.", "sources": ["F2"]}, "bullets": [], "skill_ids": []})
        return brain(body)
    address = app(llm, ready=False)
    page.goto(address)
    expect(page.get_by_text("First, finish your profile")).to_be_visible()
    page.get_by_role("link", name="Open profile").click()
    page.get_by_label("Resume PDF").set_input_files(PDF)
    page.get_by_role("button", name="Upload").click()

    contact = page.locator("#contact")
    expect(contact.get_by_label("Full name")).to_have_value("Aarav Mehta")
    contact.get_by_label("City").fill("New Delhi")
    contact.get_by_label("Country", exact=True).fill("India")
    contact.get_by_label("Phone, with country code").fill("98765")
    contact.get_by_role("button", name="Save").click()
    expect(contact.get_by_text("Write it with the country code first")).to_be_visible()
    page.problems.clear()  # the browser logs the refused form
    contact.get_by_label("Phone, with country code").fill("+91 98765 43210")
    contact.get_by_role("button", name="Save").click()

    page.get_by_role("button", name="Read my resume").click()
    facts = page.locator("#facts")
    detail = facts.locator("li.child").first
    detail.get_by_text("Edit").click()
    detail.get_by_label("Text of").fill("Built the order service in FastAPI, PostgreSQL and Redis.")
    detail.get_by_role("button", name="Save").click()
    expect(facts.locator("li.child").first).to_contain_text("Built the order service in FastAPI, PostgreSQL and Redis.")
    facts.get_by_label("New skill").fill("Docker Compose")
    facts.get_by_role("button", name="Add skill").click()
    page.get_by_role("button", name="Everything is right").click()

    work = page.locator("#work")
    work.get_by_label("Do you need visa sponsorship").select_option("no")
    work.get_by_label("Notice period").fill("1 month")
    work.get_by_label("Places you want to work").fill("Bengaluru")
    work.get_by_label("Would you move").select_option("yes")
    work.get_by_role("button", name="Save").click()
    page.locator("#demographics").get_by_role("button", name="Save").click()
    for i in range(3):
        page.locator(f"#story_{i}").fill(f"Story {i}. " + "I fixed a slow search by adding an index and telling the team about it. " * 2)
    page.locator("#stories").get_by_role("button", name="Save").click()
    page.locator("#sample-text").fill("I write short and plain messages to my team. " * 8)
    page.locator("#sample").get_by_role("button", name="Save").click()
    expect(page.get_by_text("Your profile is finished.").first).to_be_visible()

    add(page, address, f"{site.url}/ask")
    badge = page.locator("#badge")
    expect(badge).to_contain_text("1", timeout=30000)
    page.get_by_role("link", name="Needs you").click()
    page.get_by_label("How many years of experience do you have with Kafka?").fill("0")
    page.get_by_role("button", name="Save and continue").click()
    page.goto(address)
    expect(page.locator(".state.submitted")).to_be_visible(timeout=30000)
    [got] = site.received
    assert got["kafka"] == "0" and got["name"] == "Aarav Mehta"

    page.get_by_role("link", name="Backend Engineer").click()
    sent = page.locator("#sent")
    expect(sent.get_by_role("heading")).to_have_text("Exactly what was sent")
    for key, value in got.items():
        if key != "form":
            expect(sent.get_by_text(value, exact=False).first).to_be_visible()
    page.locator("#resume summary.source").first.click()
    expect(page.locator("#resume details[open] p").first).to_be_visible()


def test_cards_update_live_and_dry_run_sends_nothing(app, page, site):
    add(page, app(), f"{site.url}/simple", dry_run=True)
    expect(page.locator(".job progress")).to_be_visible()
    expect(page.get_by_text("Dry run done")).to_be_visible(timeout=30000)
    assert site.received == []
    page.get_by_role("link", name="Backend Engineer").click()
    expect(page.get_by_text("Nothing has been sent.")).to_be_visible()


def test_unconfirmed_job_shows_the_last_picture_and_waits_for_a_decision(app, page, site):
    address = app()
    add(page, address, f"{site.url}/silent")
    expect(page.locator("#badge")).to_contain_text("1", timeout=40000)
    page.goto(address + "/needs-you")
    assert page.get_by_alt_text("The last thing the site showed").evaluate("e => e.naturalWidth") > 100
    page.get_by_role("button", name="It was submitted").click()
    expect(page.get_by_text("Nothing needs you")).to_be_visible()
    assert len(site.received) == 1


def test_review_before_submitting(app, page, site):
    address = app()
    page.goto(address + "/settings")
    page.get_by_label("Review before submitting").check()
    page.get_by_role("button", name="Save").last.click()
    add(page, address, f"{site.url}/simple")
    expect(page.locator("#badge")).to_contain_text("1", timeout=30000)
    assert site.received == []
    page.goto(address + "/needs-you")
    page.get_by_role("button", name="Submit it").click()
    page.goto(address)
    expect(page.locator(".state.submitted")).to_be_visible(timeout=30000)
    assert len(site.received) == 1


def test_open_browser_leaves_the_window_for_the_person_and_resume_uses_it(app, page, site, monkeypatch):
    """No real window here, so the test plays the person inside the app's own tab."""
    from trueply.worker import Worker
    monkeypatch.setattr(Worker, "_browser", lambda self, visible, original=Worker._browser: (original(self, False), setattr(self, "_visible", True))[0])
    solved = []
    monkeypatch.setattr(Run, "finish_in_window", lambda self, original=Run.finish_in_window: (solved.append(self.page.click("#solve")), original(self))[1])
    address = app()
    add(page, address, f"{site.url}/captcha")
    expect(page.locator("#badge")).to_contain_text("1", timeout=30000)
    page.goto(address + "/needs-you")
    page.get_by_role("button", name="Open browser").click()
    page.wait_for_timeout(1500)
    page.goto(address + "/needs-you")
    page.get_by_role("button", name="Resume").click()
    page.goto(address)
    expect(page.locator(".state.submitted")).to_be_visible(timeout=30000)
    assert site.received[0]["captcha-response"] == "ok"


def test_web_and_terminal_at_the_same_time_send_once(app, page, site):
    address = app()
    page.goto(address)
    page.get_by_label("Job links").fill(f"{site.url}/simple")
    terminal = subprocess.Popen([APPLY, f"{site.url}/simple"], env={**os.environ, "TRUEPLY_HOME": str(app.folder)}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    page.get_by_role("button", name="Apply", exact=True).click()
    out = terminal.communicate(timeout=60)[0]
    expect(page.locator(".state.submitted")).to_be_visible(timeout=30000)
    assert "Traceback" not in out and "Submitted" in out, out
    assert len(site.received) == 1


def test_jobs_go_on_when_the_tab_is_closed_and_after_a_restart(app, page, site):
    address = app(work=False)  # the app stops before it gets to the job
    add(page, address, f"{site.url}/simple")
    page.goto("about:blank")
    assert site.received == []
    second = app()
    for _ in range(100):
        if site.received:
            break
        time.sleep(0.2)
    assert len(site.received) == 1 and second != address


def test_history_filters_and_csv(app, page, site):
    from trueply.worker import open_jobs
    address = app(work=False)
    jobs = open_jobs(app.folder)
    for i, (company, title, status) in enumerate([("Acme", "=HYPERLINK(1)", "submitted"), ("Beta", "Designer", "parked")]):
        job, _ = jobs.add(f"https://x.com/{i}")
        jobs.update(job.id, company=company, title=title, status=status)
    page.goto(address + "/history")
    page.get_by_label("Company").select_option("Beta")
    expect(page.get_by_text("1 job", exact=True)).to_be_visible()
    page.get_by_label("Search").fill("zzz")
    expect(page.get_by_text("Nothing matches")).to_be_visible()
    text = httpx.get(address + "/history.csv?status=submitted").text
    assert "Acme" in text and "Beta" not in text and "'=HYPERLINK" in text  # no formula


def test_settings_reorder_edit_and_test_llm_without_showing_keys(app, page):
    address = app(work=False)
    config = app.folder / "config.yaml"
    config.write_text("# my note\n" + config.read_text().replace("apply:", "  - {name: other, base_url: 'https://x.example/v1', model: b, key_env: OTHER_KEY}\napply:"))
    (app.folder / ".env").write_text("OTHER_KEY=sk-very-secret\n")
    page.goto(address + "/settings")
    expect(page.get_by_text("Key: set")).to_be_visible()
    assert "sk-very-secret" not in page.content()
    page.get_by_role("button", name="Move other up").click()
    expect(page.get_by_role("heading", name="1. other")).to_be_visible()
    page.get_by_label("Model").first.fill("new-model")
    page.get_by_label("Address").first.fill("not an address")
    page.get_by_role("button", name="Save").first.click()
    expect(page.get_by_role("alert")).to_contain_text("full address")
    page.get_by_label("Model").first.fill("new-model")
    page.get_by_role("button", name="Save").first.click()
    expect(page.get_by_label("Model").first).to_have_value("new-model")
    assert config.read_text().startswith("# my note") and "new-model" in config.read_text()
    page.get_by_role("button", name="Run test").click()
    expect(page.get_by_role("button", name="Test again")).to_be_visible(timeout=60000)
    expect(page.get_by_text("Fail", exact=True).first).to_be_visible()


@pytest.mark.parametrize("width", [360, 1280])
def test_pages_fit_and_work_with_the_keyboard(app, page, site, width):
    address = app(work=False)
    from trueply.worker import open_jobs
    open_jobs(app.folder).add("https://x.example/a-very-long-address-" + "x" * 150)
    page.set_viewport_size({"width": width, "height": 800})
    for path in ("/", "/needs-you", "/history", "/profile", "/settings", "/jobs/1", "/nothing"):
        page.goto(address + path)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), path
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement.textContent") == "Skip to content"
    page.problems.clear()  # /nothing is a 404 on purpose
    page.goto(address)
    page.get_by_label("Job links").focus()
    page.keyboard.type(f"{site.url}/simple")
    for key in ("Tab", "Space", "Tab", "Enter"):
        page.keyboard.press(key)
    expect(page.get_by_text("1 job added as a dry run.")).to_be_visible()


def test_choosing_the_own_resume_in_settings(app, page, site):
    address = app()
    (app.folder / "profile" / "resume.pdf").write_bytes(b"%PDF-1.4 my own design")
    page.goto(address + "/settings")
    page.get_by_label("Resume to send").select_option("My own PDF, unchanged")
    page.get_by_role("button", name="Save").last.click()
    expect(page.get_by_label("Resume to send")).to_have_value("original")
    assert "resume: original" in (app.folder / "config.yaml").read_text()
    page.goto(address)
    page.get_by_label("Job links").fill(f"{site.url}/simple")
    page.get_by_role("button", name="Apply", exact=True).click()
    expect(page.locator(".state.submitted")).to_be_visible(timeout=60000)
    page.goto(address + "/jobs/1")
    expect(page.get_by_role("heading", name="Your own resume")).to_be_visible()
    expect(page.get_by_text("(your own resume)")).to_be_visible()
    assert page.request.get(address + "/jobs/1/files/Aarav_Mehta_Resume.pdf").body() == b"%PDF-1.4 my own design"


def test_colours_are_readable(app, page):
    address = app(work=False)
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme)
        page.goto(address)
        ratios = page.evaluate("""() => { const v = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
            const rgb = c => { const e = document.createElement('i'); document.body.append(e); e.style.color = c; const m = getComputedStyle(e).color.match(/[\\d.]+/g).map(Number); e.remove(); return m; };
            const lum = c => { const [r, g, b] = rgb(c).map(x => (x /= 255) <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4); return .2126 * r + .7152 * g + .0722 * b; };
            const ratio = (a, b) => { const [x, y] = [lum(v(a)), lum(v(b))].sort((p, q) => q - p); return (x + .05) / (y + .05); };
            return [['--text', '--bg'], ['--text', '--card'], ['--soft', '--card'], ['--soft', '--bg'], ['--soft', '--side'], ['--accent', '--card'], ['--accent', '--accent-soft'], ['--on-accent', '--accent'], ['--bad', '--bad-soft'],
              ['--good', '--good-soft'], ['--text', '--mark'], ['--text', '--cut']].map(p => [p.join(' on '), ratio(...p)]); }""")
        assert [r for r in ratios if r[1] < 4.5] == [], scheme


# Attacks

def token(address):
    return re.search(r'name="csrf" value="([^"]+)"', httpx.get(address).text)[1]


def test_other_websites_cannot_start_applications(app, site):
    address = app(work=False)
    good = {"origin": address}
    data = {"csrf": token(address), "urls": f"{site.url}/simple"}
    refused = [httpx.post(address + "/apply", data=data, headers=headers) for headers in (
        {}, {"origin": "https://evil.example"}, {"origin": "null"}, {**good, "host": "evil.example"}, {**good, "sec-fetch-site": "cross-site"},
        {"origin": address.replace("127.0.0.1", "localhost")})]
    refused += [httpx.post(address + "/apply", data={**data, "csrf": wrong}, headers=good) for wrong in ("", "x", "\u00e9")]
    assert {r.status_code for r in refused} == {403}
    assert httpx.get(address, headers={"host": "evil.example"}).status_code == 403
    assert httpx.get(address + "/history.csv").text.count("\n") == 1  # nothing was added
    assert httpx.post(address + "/apply", data=data, headers=good).status_code == 303
    assert httpx.get(address + "/history.csv").text.count("\n") == 2


def test_a_real_page_on_another_site_is_refused_by_the_browser_and_the_app(app, site, page):
    address = app(work=False)
    secret = token(address)
    page.route("https://evil.example/", lambda route: route.fulfill(content_type="text/html", body=f"""<form method=post action="{address}/apply"><input name=csrf value="{secret}">
        <input name=urls value="{site.url}/simple"></form><script>document.forms[0].submit()</script>"""))
    page.goto("https://evil.example/")
    page.wait_for_load_state()
    page.problems.clear()
    assert httpx.get(address + "/history.csv").text.count("\n") == 1


def test_only_this_mac_can_reach_it_and_files_are_guarded(app):
    from trueply.web import server
    assert 'host="127.0.0.1"' in Path(server.__file__).read_text()
    address = app(work=False)
    (app.folder / "runs" / "1").mkdir(parents=True)
    (app.folder / "runs" / "1" / "error.log").write_text("secret")
    for path in ("/jobs/1/files/error.log", "/jobs/1/files/..%2f..%2f.env", "/jobs/1/files/%2e%2e%2fapply.db", "/static/../../config.yaml"):
        assert httpx.get(address + path).status_code == 404
    policy = httpx.get(address).headers
    assert "script-src 'self'" in policy["content-security-policy"] and policy["x-frame-options"] == "DENY"


def test_text_from_job_pages_is_escaped(app, page):
    from trueply.worker import open_jobs
    address = app(work=False)
    evil = "<img src=x onerror=alert(1)><script>alert(2)</script>"
    jobs = open_jobs(app.folder)
    job, _ = jobs.add("https://x.example/1")
    jobs.update(job.id, title=evil, company=evil, location=evil, status="parked", reason=evil, reason_kind="question",
                question={"fields": [{"label": evil, "kind": "text", "options": [evil], "limit": None}]})
    jobs.event(job.id, evil)
    page.on("dialog", lambda d: page.problems.append("a script ran"))
    for path in ("/", "/needs-you", "/history", f"/jobs/{job.id}"):
        page.goto(address + path)
        assert page.locator("img[src=x]").count() == 0 and page.get_by_text("<img src=x").first.count() + page.locator("option").count()
    text = "".join(httpx.get(address + path).text for path in ("/", "/needs-you", "/history", f"/jobs/{job.id}"))
    assert "<img src=x" not in text and "&lt;img" in text
