"""Sending the person's own PDF instead of one made for each job, and computers without a screen."""

import pytest
from trueply import notify as notify_module
from trueply.worker import has_screen
from test_apply import runs, site, world  # noqa: F401  the same fixtures

OWN = b"%PDF-1.4 the person's own design"


def add_own(world, content=OWN):
    (world.folder / "profile").mkdir(exist_ok=True)
    (world.folder / "profile" / "resume.pdf").write_bytes(content)


def tasks(world):
    return [r["body"]["response_format"]["json_schema"]["name"] for server in world.servers for r in server.requests]


def test_own_resume_is_sent_unchanged_and_the_rest_is_still_written(world):
    add_own(world)
    job = world("simple", resume="original")
    assert job.status == "submitted" and "Tailored" not in tasks(world)
    [got] = world.site.received
    assert got["resume"] == "Aarav_Mehta_Resume.pdf" and got["cover_letter"].startswith("I am applying to Northwind Robotics")
    assert (world.folder / "runs/1/Aarav_Mehta_Resume.pdf").read_bytes() == OWN and not (world.folder / "runs/1/resume.json").exists()
    assert [f["source"] for f in runs(world, job, "sent")["fields"] if f["kind"] == "file"] == ["your own resume"]


def test_form_without_letter_or_open_questions(world):
    add_own(world)
    job = world("otp", resume="original")
    assert job.status == "submitted" and "Doubts" not in tasks(world)  # nothing was written, so there is nothing to check


def test_missing_own_resume_is_explained_and_can_be_fixed(world):
    job = world("simple", resume="original")
    assert job.status == "parked" and "Profile page" in job.reason and world.site.received == []
    add_own(world)
    world.jobs.resume(job.id)
    assert world.again(job).status == "submitted"


def test_switching_after_a_dry_run_uses_the_new_choice_and_checks_it(world):
    add_own(world)
    world("simple", dry_run=True, resume="original")
    path = world.folder / "config.yaml"
    path.write_text(path.read_text().replace("original", "tailored"))
    checks = tasks(world).count("Doubts")
    job = world("simple")
    assert job.status == "submitted" and "Tailored" in tasks(world) and tasks(world).count("Doubts") == checks + 1
    assert (world.folder / "runs/1/Aarav_Mehta_Resume.pdf").read_bytes() != OWN and (world.folder / "runs/1/resume.json").exists()


@pytest.mark.parametrize("change", ["file", "setting"])
def test_another_resume_after_the_review_is_shown_again(world, change):
    add_own(world)
    job = world("simple", resume="original", review_before_submitting=True)
    assert job.status == "review"
    if change == "file":
        add_own(world, OWN + b" version 2")
    else:
        path = world.folder / "config.yaml"
        path.write_text(path.read_text().replace("original", "tailored"))
    world.jobs.approve(job.id)
    assert world.again(job).status == "review" and world.site.received == []
    world.jobs.approve(job.id)
    assert world.again(job).status == "submitted" and len(world.site.received) == 1


# Computers without a screen

def test_without_a_screen_the_browser_works_unseen_and_a_captcha_is_explained(world, monkeypatch):
    for name in ("DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("sys.platform", "linux")
    assert not has_screen()
    world.help_me = lambda message: pytest.fail("nobody can see that window")
    job = world("captcha", show_browser=True)
    assert job.status == "parked" and "no screen" in job.reason
    assert world("simple", show_browser=True).status == "submitted"


@pytest.mark.parametrize("platform, env, seen", [("darwin", {}, True), ("linux", {"DISPLAY": ":0"}, True), ("linux", {"WAYLAND_DISPLAY": "wayland-0"}, True), ("linux", {}, False)])
def test_has_screen(monkeypatch, platform, env, seen):
    for name in ("DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("sys.platform", platform)
    assert has_screen() is seen


def test_linux_notification_treats_text_as_text(monkeypatch):
    calls = []
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr(notify_module.shutil, "which", lambda name: "/usr/bin/notify-send")
    monkeypatch.setattr(notify_module.subprocess, "run", lambda command, **options: calls.append(command))
    notify_module.notify("A job needs you", "<img src=x> --urgency=critical")
    assert calls == [["/usr/bin/notify-send", "--app-name=Trueply", "--", "A job needs you", "&lt;img src=x&gt; --urgency=critical"]]
    monkeypatch.setattr(notify_module.shutil, "which", lambda name: None)
    notify_module.notify("a", "b")
    assert len(calls) == 1
