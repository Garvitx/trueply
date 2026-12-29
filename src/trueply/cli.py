"""The trueply command. Only reads arguments and prints; the work happens in the core library."""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from pathlib import Path

from .config import ConfigError, home, load_config
from .profile import ProfileError, load_profile, save_profile
from .resume import ResumeError
from .store import Store
from .worker import NotReady, Worker, check_ready, open_jobs
from .testllm import Check, Report, test_providers

HELP = """\
trueply setup resume.pdf   create your profile, one time only
trueply test-llm           check that each LLM in config.yaml works
trueply web                everything in your browser
trueply <url>              apply to this job
trueply <url> --dry-run    do everything except the final submit
trueply batch urls.txt     many jobs, one link on each line (also takes --dry-run)
trueply resume <job-id>    continue a job that needs you
trueply status             all applications
"""


def main() -> None:
    try:
        sys.exit(run(sys.argv[1:]))
    except (ConfigError, ProfileError, ResumeError, NotReady) as error:
        sys.exit(f"{error}")
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.")
        sys.exit(130)
    except BrokenPipeError:  # the output was piped into something like head, which closed early
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except sqlite3.Error as error:
        sys.exit(f"The database {home() / 'apply.db'} cannot be used: {error}.")
    except OSError as error:
        sys.exit(f"{error.filename or 'A file'} cannot be used: {error.strerror or error}.")


def run(args: list[str]) -> int:
    if not args or args[0] == "help" or {"-h", "--help"} & set(args):
        print(HELP, end="")
        return 0
    command = args[0]
    if command == "test-llm" and len(args) == 1:
        return test_llm()
    if command == "setup" and len(args) == 2:
        from .setup import run_setup  # only setup needs the PDF reader
        return run_setup(args[1])
    if command == "setup":
        print("Tell me which file is your resume: trueply setup resume.pdf")
        return 2
    dry_run = "--dry-run" in args
    args = [arg for arg in args if arg != "--dry-run"]
    if command == "web" and len(args) <= 2:
        from .web.server import serve
        return serve(int(args[1]) if len(args) == 2 and args[1].isdigit() else 8765)
    if command == "status" and len(args) == 1:
        return status()
    if command == "resume" and len(args) == 2 and args[1].isdigit():
        return resume(int(args[1]))
    if command == "batch" and len(args) == 2:
        try:
            lines = Path(args[1]).expanduser().read_text(encoding="utf-8").splitlines()
        except (FileNotFoundError, UnicodeDecodeError):
            print(f"There is no text file at {args[1]}.")
            return 1
        return apply_to([line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")], dry_run)
    if command.startswith(("http://", "https://")) and len(args) == 1:
        return apply_to([command], dry_run)
    print(f"I do not know 'trueply {' '.join(args)}'.\n\n{HELP}", end="")
    return 2


def apply_to(urls: list[str], dry_run: bool) -> int:
    check_ready(home())
    jobs, wanted = open_jobs(), []
    for url in urls:
        try:
            job, queued = jobs.add(url, dry_run)
        except ValueError as error:
            print(error)
            continue
        if not queued and job.status not in ("queued", "running"):
            print(f"Job {job.id} is already {job.label.lower()}: {job.name}. I will not apply to it again.")
        elif not queued and dry_run and not job.dry_run:
            print(f"Job {job.id} is already in the queue as a real application, not a dry run.")
        else:
            wanted.append(job.id)
    return _work(jobs, wanted) if wanted else 1


def resume(job_id: int) -> int:
    jobs = open_jobs()
    try:
        job = jobs.get(job_id)
        if job.status == "unconfirmed":
            print(f"{job.name}\n{job.reason}")
            sent = _choose("Was it submitted?")
            jobs.settle(job_id, sent)
            if sent:
                print("Good. It is marked as submitted.")
                return 0
        elif job.status == "review":
            print(f"{job.name} is filled in. The form is in {home() / 'runs' / str(job_id)}.")
            if not _choose("Submit it?"):
                return 0
            jobs.approve(job_id)
        else:
            if job.question:
                answer_questions(jobs, job)
            jobs.resume(job_id, wish="open" if job.reason_kind in ("captcha", "login", "code") else "resume")
    except (KeyError, ValueError) as error:
        print(str(error).strip("'"))
        return 1
    return _work(jobs, [job_id], help_me=_ask_for_help)


def answer_questions(jobs, job) -> None:
    folder = home() / "profile"
    profile = load_profile(folder)
    print(f"{job.name} asks:")
    for field in job.question["fields"]:
        print(f"\n  {field['label']}")
        if options := field["options"]:
            print("\n".join(f"    {i}. {option}" for i, option in enumerate(options, 1)))
        while True:
            text = input("  Your answer" + (" (number)" if options else "") + ": ").strip()
            if options and text.isdigit() and 1 <= int(text) <= len(options):
                text = options[int(text) - 1]
            if text and (not options or text in options):
                break
        profile.save_answer(field["label"], text, job.company or "")
    save_profile(profile, folder)
    print("  Saved. I will not ask this again.\n")


def _choose(question: str) -> bool:
    while (answer := input(f"{question} [y/n]: ").strip().lower()[:1]) not in ("y", "n"):
        pass
    return answer == "y"


def _ask_for_help(message: str) -> bool:
    print(f"\n  {message}")
    return input("  Press Enter when you are done in the browser window, or type s to stop: ").strip().lower() != "s"


def _work(jobs, wanted: list[int], help_me=None) -> int:
    worker = Worker(help_me=help_me, say=lambda text: print(text, flush=True))
    if not worker.run(until=wanted):
        print("Another window of the app is already working, so it does this one too. You can close this with Ctrl-C.")
        _follow(jobs, wanted)
    results = [jobs.get(i) for i in wanted]
    print("\nResult")
    for job in results:
        print(f"  {job.id:>4}  {job.label:<20} {job.name}" + (f"\n        {job.reason}" if job.reason else ""))
        if job.status in ("parked", "unconfirmed", "review"):
            print(f"        Continue with: trueply resume {job.id}")
    return 0 if all(job.status in ("submitted", "dry_run", "review") for job in results) else 1


def _follow(jobs, wanted: list[int]) -> None:
    """Another process is the worker. Show what it does with these jobs."""
    shown = {i: 0 for i in wanted}
    while True:
        for job_id in wanted:
            for event in jobs.events(job_id)[shown[job_id]:]:
                print(f"  Job {job_id}: {event['text']}", flush=True)
                shown[job_id] += 1
        if all(jobs.get(i).status not in ("queued", "running", "submitting") or jobs.get(i).retry_at for i in wanted):
            return
        time.sleep(0.5)


def status() -> int:
    jobs = open_jobs()
    everything = jobs.list()
    if not everything:
        print("No applications yet. Start with: trueply <url>")
        return 0
    config = load_config()
    print(f"{'ID':>4}  {'State':<20} {'LLM calls':>9}  {'Time':>6}  Job")
    for job in reversed(everything):
        print(f"{job.id:>4}  {job.label:<20} {jobs.store.calls_for_job(str(job.id)):>9}  {_time(job.seconds):>6}  {job.name}")
        if job.reason:
            print(f"      {job.reason}")
    used = ", ".join(f"{name} {count}" for name, count in jobs.store.calls_today().items()) or "none"
    print(f"\nSent today: {jobs.sent_today()} of {config.apply.daily_limit}. LLM calls today: {used}.")
    return 0


def _time(seconds: float) -> str:
    return f"{int(seconds // 60)}m{int(seconds % 60):02}s" if seconds >= 60 else f"{int(seconds)}s"


def test_llm() -> int:
    config = load_config()

    def show(report: Report, check: Check | None) -> None:
        if check is None:
            print(f"\n{_bold(report.provider.name)}  {report.provider.model}", flush=True)
            return
        mark = _green("ok  ") if check.passed else _red("FAIL")
        print(f"  {mark}  {check.name:<17}{check.seconds:5.1f}s  {check.detail}", flush=True)

    reports = test_providers(config, Store(home() / "apply.db"), on_check=show,
                             say=lambda message: print(f"        {message}", flush=True))
    print("\nResult")
    for report in reports:
        print(f"  {_green('PASS') if report.passed else _red('FAIL')}  {report.provider.name}")
    ready = [r.provider.name for r in reports if r.passed]
    if not ready:
        print("\nNo LLM is ready yet. Fix one of the problems above and run this again.")
        return 1
    print(f"\n{ready[0]} will be used first." + (f" Then {', '.join(ready[1:])} if it runs out." if ready[1:] else ""))
    return 0


def _paint(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if sys.stdout.isatty() and not os.environ.get("NO_COLOR") else text


def _bold(text: str) -> str:
    return _paint("1", text)


def _green(text: str) -> str:
    return _paint("32", text)


def _red(text: str) -> str:
    return _paint("31", text)
