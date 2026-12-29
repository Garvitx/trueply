"""The one worker. The CLI and the web app both use it, and a lock lets only one of them work at a time."""

from __future__ import annotations

import fcntl
import os
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

from playwright.sync_api import BrowserContext, Page, sync_playwright
from playwright.sync_api import Error as BrowserError

from .config import home, load_config, load_keys
from .jobs import Job, Jobs
from .llm import LLM, NoProviderWorked
from .notify import notify
from .pipeline import PERSON, Run, explain, save_error
from .profile import load_profile
from .sites import Stop
from .store import Store


class NotReady(Exception):
    """The profile is not finished. The message says what is missing."""


def open_jobs(folder: Path | None = None) -> Jobs:
    return Jobs(Store((folder or home()) / "apply.db"))


def has_screen() -> bool:
    return sys.platform == "darwin" or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def check_ready(folder: Path) -> None:
    if todo := load_profile(folder / "profile").missing():
        raise NotReady("Your profile is not finished. Still to do: " + "; ".join(todo[:4]) + (" and more" if len(todo) > 4 else "")
                       + ". Run: trueply setup resume.pdf")


class Worker:
    def __init__(self, folder: Path | None = None, *, say: Callable[[str], None] = print, help_me: Callable[[str], bool] | None = None,
                 keys: Callable[[], dict[str, str]] | None = None):
        """help_me is called when a person is needed right now, and returns True once they are done. Only the terminal has it."""
        self.folder = folder or home()
        self.jobs = open_jobs(self.folder)
        self._say, self._help_me = say, help_me
        self._keys = keys or (lambda: load_keys(self.folder))
        self._playwright = None
        self._context: BrowserContext | None = None
        self._visible = False
        self._windows: dict[int, Page] = {}  # tabs left open for the person, by job

    @contextmanager
    def lock(self) -> Iterator[bool]:
        """True if this process is now the worker. The system frees the lock even after a crash."""
        with open(self.folder / "worker.lock", "w") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            yield True

    def run(self, until: list[int] | None = None, stop: threading.Event | None = None) -> bool:
        """Work through the queue. until: stop when these jobs are settled. stop: keep waiting for jobs until it is set.
        Returns False if another process is the worker."""
        with self.lock() as mine:
            if not mine:
                return False
            self.jobs.recover()
            idle_since = time.monotonic()
            try:
                while not (stop and stop.is_set()):
                    if until is not None and all(self.jobs.get(i).status not in ("queued", "running", "submitting") or self.jobs.get(i).retry_at for i in until):
                        break
                    job = self.jobs.claim()
                    if job is None:
                        if stop is None:
                            break
                        if not self._windows and time.monotonic() - idle_since > 20:
                            self._close_browser()
                        self._forget_closed_windows()
                        stop.wait(0.5)
                        continue
                    self.work(job)
                    idle_since = time.monotonic()
            finally:
                self._close_browser()
            return True

    def work(self, job: Job) -> None:
        started = time.monotonic()
        folder = self.folder / "runs" / str(job.id)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._say(f"\nJob {job.id}: {job.name}")
        self.jobs.update(job.id, wish=None)
        page = self._windows.pop(job.id, None)
        llm = run = None
        no_window = False
        try:
            if page and page.is_closed():
                page = None
            if page and job.wish == "open":  # it is already on the screen, so only bring it to the front
                page.bring_to_front()
                raise Stop("captcha", "The browser window is in front now. Do what the site asks, then resume.")
            check_ready(self.folder)
            config, profile = load_config(self.folder), load_profile(self.folder / "profile")
            visible = config.apply.show_browser or job.wish == "open"
            no_window = visible and not has_screen()  # for example a Linux server
            context = self._browser(visible=visible and not no_window)
            llm = LLM(config, self.jobs.store, profile.redactor(), keys=self._keys, say=lambda text: self._say(f"    {text}"))
            run = Run(job, self.jobs, config, profile, llm, self._playwright, context, folder, self._say, page)
            status = run.finish_in_window() if page else run.go()
            self._finish(job, status)
        except NotReady as error:
            self._park(job, Stop("profile", str(error)))
        except NoProviderWorked as error:
            if error.retry_at is None:  # nothing here gets better by waiting
                self._park(job, Stop("llm", f"{error} Fix this in Settings or config.yaml, or resume to try once more."))
                return
            retry_at = error.retry_at or self.jobs.now() + 1800
            self.jobs.update(job.id, status="queued", retry_at=retry_at, reason_kind="llm", reason=f"{error} It goes on by itself later.")
            self._say(f"    {error}")
        except Exception as error:  # nothing that goes wrong with one job may stop the others
            stop = explain(error)
            if stop.kind in ("error", "browser"):
                save_error(folder)
            if self.jobs.get(job.id).status == "submitting" and stop.kind != "unconfirmed":
                stop = Stop("unconfirmed", "The app was interrupted while it was submitting. Check your email or the site.")
            if stop.kind in PERSON and no_window:
                stop = Stop(stop.kind, f"{stop} This computer has no screen to show the browser on, so do this one by hand, or use Trueply on a computer with a screen.")
            if stop.kind in PERSON and not no_window and run and run.page and self._help_me and self._help_me(str(stop)):
                self._after_help(job, run)
            else:
                window = run.page if run else page
                self._park(job, stop, window if stop.kind in PERSON and self._visible else None)
        finally:
            if llm:
                llm.close()
            if run and run.page and job.id not in self._windows:
                try:
                    run.page.close()
                except BrowserError:
                    pass
            self.jobs.update(job.id, seconds=self.jobs.get(job.id).seconds + time.monotonic() - started)

    def _after_help(self, job: Job, run: Run) -> None:
        """The person in the terminal says that they are done in the window."""
        try:
            self._finish(job, run.finish_in_window())
        except Exception as error:
            stop = explain(error)
            if self.jobs.get(job.id).status == "submitting" and stop.kind != "unconfirmed":
                stop = Stop("unconfirmed", "The app was interrupted while it was submitting. Check your email or the site.")
            self._park(job, stop)

    def _finish(self, job: Job, status: str) -> None:
        if status == "queued":  # the daily limit, already explained
            self._say(f"    {self.jobs.get(job.id).reason}")
            return
        self.jobs.update(job.id, status=status, reason=None, reason_kind=None, question=None)
        text = {"submitted": "Submitted, and the site confirmed it.", "dry_run": "Dry run done. Nothing was sent.",
                "review": "Ready for your review."}[status]
        self.jobs.event(job.id, text, "submit")
        self._say(f"  {text}")
        if status != "dry_run":
            notify("Application " + ("submitted" if status == "submitted" else "ready for review"), self.jobs.get(job.id).name)

    def _park(self, job: Job, stop: Stop, window: Page | None = None) -> None:
        status = {"unconfirmed": "unconfirmed", "closed": "skipped", "applied": "skipped"}.get(stop.kind, "parked")
        self.jobs.update(job.id, status=status, reason_kind=stop.kind, reason=str(stop), question=stop.question)
        self.jobs.event(job.id, str(stop), self.jobs.get(job.id).stage)
        self._say(f"  {'Skipped' if status == 'skipped' else 'Unconfirmed' if status == 'unconfirmed' else 'Needs you'}: {stop}")
        if window and not window.is_closed():
            self._windows[job.id] = window
        if status != "skipped":
            notify("A job needs you", f"{self.jobs.get(job.id).name}: {stop}")

    # The browser

    def _browser(self, visible: bool) -> BrowserContext:
        if self._context and visible and not self._visible:
            self._close_browser()
        if self._context:
            try:
                self._context.new_page().close()  # it may have been closed by hand
                return self._context
            except BrowserError:
                self._close_browser()
        self._playwright = self._playwright or sync_playwright().start()
        profile = self.folder / "profile" / "browser"
        profile.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._context = self._playwright.chromium.launch_persistent_context(
            str(profile), headless=not visible, viewport={"width": 1280, "height": 1000})
        self._context.set_default_timeout(20000)
        self._visible = visible
        return self._context

    def _forget_closed_windows(self) -> None:
        self._windows = {i: page for i, page in self._windows.items() if not page.is_closed()}

    def _close_browser(self) -> None:
        self._windows = {}
        try:
            if self._context:
                self._context.close()
        except BrowserError:
            pass
        self._context = None
        if self._playwright:
            self._playwright.stop()
        self._playwright = None
