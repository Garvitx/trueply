"""The local web app: a thin layer over the core library. It listens on 127.0.0.1 only."""

from __future__ import annotations

import asyncio
import csv
import hmac
import io
import json
import re
import secrets
import shutil
import socket
import threading
import time
import traceback
import webbrowser
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..config import ConfigError, home, load_config, load_keys
from ..facts import FIELDS, build_facts
from ..jobs import LABELS, NEEDS_PERSON, Job
from ..llm import LLM, NoProviderWorked, PromptTooLong
from ..pipeline import STAGE_NAMES, STAGES
from ..profile import MAX_STORIES, MIN_STORIES, STORY_IDEAS, ProfileError, clean_answer, keep_resume, load_profile, questions_for, save_profile
from ..resume import ResumeError, guess_answers, read_resume
from ..settings import edit_apply, edit_provider, move_provider
from ..testllm import test_providers
from ..worker import NotReady, Worker, check_ready, has_screen, open_jobs
from .diff import side_by_side

HERE = Path(__file__).parent
BODY_LIMIT = 15_000_000
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; form-action 'self'; "
       "base-uri 'none'; frame-ancestors 'none'")


def create_app(folder: Path | None = None, port: int = 8765, *, work: bool = True, keys=None) -> FastAPI:
    folder = folder or home()
    jobs = open_jobs(folder)
    token = secrets.token_urlsafe(32)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    messages: list[tuple[str, str]] = []  # shown once on the next page: kind, text
    llm_test: dict[str, Any] = {"running": False, "reports": [], "error": ""}
    stop = threading.Event()
    read_keys = keys or (lambda: load_keys(folder))

    @asynccontextmanager
    async def life(app):
        thread = threading.Thread(target=_work_forever, args=(folder, stop, keys), daemon=True)
        if work:
            thread.start()
        yield
        stop.set()
        if work:
            await asyncio.to_thread(thread.join, 10)

    app = FastAPI(lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    pages = Jinja2Templates(directory=HERE / "templates")
    pages.env.filters.update(ago=_ago, clock=_clock, duration=_duration, label=lambda s: LABELS.get(s, s))
    pages.env.globals.update(STAGES=STAGES, STAGE_NAMES=STAGE_NAMES, LABELS=LABELS, now=time.time)

    def show(request: Request, template: str, status: int = 200, **values: Any) -> HTMLResponse:
        shown, messages[:] = list(messages), []
        return pages.TemplateResponse(request, template, {"csrf": token, "needs": jobs.needs_person(), "messages": shown, **values}, status_code=status)

    def part(request: Request, template: str, **values: Any) -> HTMLResponse:
        return pages.TemplateResponse(request, template, {"csrf": token, "needs": jobs.needs_person(), **values})

    def back(path: str, text: str = "", kind: str = "good") -> RedirectResponse:
        if text:
            messages.append((kind, text))
        return RedirectResponse(path, status_code=303)

    # Security. Other websites open in the same browser must not be able to do anything here.

    @app.middleware("http")
    async def guard(request: Request, call_next):
        def refuse(text: str, status: int = 403) -> Response:
            return pages.TemplateResponse(request, "error.html", {"title": "Request refused", "text": text, "needs": 0, "messages": [], "csrf": ""}, status_code=status)

        if request.headers.get("host", "") not in hosts:
            return refuse("This address is not allowed.")
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if origin is None or origin not in {f"http://{host}" for host in hosts} or urlsplit(origin).netloc != request.headers["host"]:
                return refuse("This request came from another website, so it was refused.")
            if request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
                return refuse("This request came from another website, so it was refused.")
            size = request.headers.get("content-length", "")
            if not size.isdigit() or int(size) > BODY_LIMIT:
                return refuse("That file is too large.", 413)
            await request.body()  # keeps the body, so that the page can read it again
            form = await request.form()
            given = request.headers.get("x-csrf-token") or form.get("csrf") or ""
            if not hmac.compare_digest(str(given).encode(), token.encode()):
                return refuse("This page is from before the app was restarted. Go back, reload the page and try again.")
        try:
            response = await call_next(request)
        except (ConfigError, ProfileError) as error:
            response = pages.TemplateResponse(request, "error.html", {"title": "A file needs fixing", "text": str(error), "needs": 0, "messages": [], "csrf": token}, status_code=500)
        except Exception:
            (folder / "web-error.log").write_text(traceback.format_exc(), encoding="utf-8")
            response = pages.TemplateResponse(request, "error.html", {"title": "Something went wrong", "text": "The app could not show this page. Try again. If it stays, restart it with: trueply web",
                                                                     "needs": 0, "messages": [], "csrf": token}, status_code=500)
        response.headers.update({"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin", "X-Frame-Options": "DENY"})
        if not request.url.path.startswith("/static"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(404)
    async def not_found(request: Request, error):
        return show(request, "error.html", 404, title="Not found", text="There is nothing at this address.")

    def job_or_none(job_id: int) -> Job | None:
        try:
            return jobs.get(job_id)
        except KeyError:
            return None

    # Live updates

    @app.get("/events")
    async def events(request: Request):
        async def stream():
            seen, beat = None, 0.0
            while not stop.is_set() and not await request.is_disconnected():
                version = await asyncio.to_thread(jobs.version)
                if version != seen:
                    yield f"event: changed\ndata: {version}\n\n"
                    seen = version
                elif time.monotonic() - beat > 15:
                    yield ": still here\n\n"
                    beat = time.monotonic()
                await asyncio.sleep(0.4)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    # 1. Home

    def recent() -> dict[str, Any]:
        order = {"submitting": 0, "running": 0, "queued": 1}  # what is happening now comes first, then what is next
        shown = sorted(jobs.list(limit=60), key=lambda job: (order.get(job.status, 2), job.id if job.status == "queued" else -job.updated_at))[:30]
        return {"jobs": shown, "sent_today": jobs.sent_today(), "limit": load_config(folder).apply.daily_limit}

    @app.get("/")
    def index(request: Request):
        todo = load_profile(folder / "profile").missing()
        return show(request, "home.html", todo=todo, page="home", urls="", dry_run=False, **recent())

    @app.get("/part/jobs")
    def part_jobs(request: Request):
        return part(request, "_jobs.html", **recent())

    @app.get("/part/badge")
    def part_badge(request: Request):
        return part(request, "_badge.html")

    @app.post("/apply")
    async def apply(request: Request):
        form = await request.form()
        urls = [line.strip() for line in re.split(r"[\s,]+", str(form.get("urls", ""))) if line.strip()]
        dry_run = form.get("dry_run") == "on"
        try:
            check_ready(folder)
        except NotReady:
            return back("/", "Finish your profile first. Then you can apply.", "bad")
        if not urls:
            return back("/", "Paste at least one job link.", "bad")
        added, notes = 0, []
        for url in urls[:200]:
            try:
                job, queued = jobs.add(url, dry_run)
            except ValueError as error:
                notes.append(str(error))
                continue
            if queued:
                added += 1
            else:
                notes.append(f"{job.name} is already {job.label.lower()}, so I did not add it again.")
        if added:
            messages.append(("good", f"{added} job{'s' if added > 1 else ''} added" + (" as a dry run." if dry_run else ".")))
        messages.extend(("bad", note) for note in notes[:5])
        return back("/")

    # 2. Needs you

    def waiting() -> list[dict[str, Any]]:
        return [{"job": job, "picture": _last_picture(folder, job)} for job in jobs.list(statuses=NEEDS_PERSON)]

    @app.get("/needs-you")
    def needs_you(request: Request):
        return show(request, "needs.html", items=waiting(), page="needs")

    @app.post("/jobs/{job_id}/answer")
    async def answer(request: Request, job_id: int):
        job, form = job_or_none(job_id), await request.form()
        if job is None or not job.question:
            return back("/needs-you", "This job no longer has a question.", "bad")
        profile = load_profile(folder / "profile")
        try:
            for i, field in enumerate(job.question["fields"]):
                value = str(form.get(f"answer_{i}", ""))
                if field["options"] and value not in field["options"]:
                    raise ValueError(f"Choose an answer for: {field['label']}")
                profile.save_answer(field["label"], value, job.company or "")
            jobs.resume(job_id)
        except ValueError as error:
            return back("/needs-you", str(error), "bad")
        save_profile(profile, folder / "profile")
        return back("/needs-you", f"Saved. {job.name} goes on now, and I will not ask this again.")

    ACTIONS = {"resume": (lambda i: jobs.resume(i), "It goes on now."), "open": (lambda i: jobs.resume(i, wish="open"), "The browser window opens in a moment. Do what the site asks, then press Resume."),
               "approve": (lambda i: jobs.approve(i), "It is being submitted now."), "sent": (lambda i: jobs.settle(i, True), "Marked as submitted."),
               "not-sent": (lambda i: jobs.settle(i, False), "It will be tried again now.")}

    @app.post("/jobs/{job_id}/{action}")
    def act(request: Request, job_id: int, action: str):
        job = job_or_none(job_id)
        if job is None or action not in ACTIONS:
            return show(request, "error.html", 404, title="Not found", text="There is no such job.")
        try:
            ACTIONS[action][0](job_id)
        except ValueError as error:
            return back("/needs-you", str(error), "bad")
        return back("/needs-you", f"{job.name}: {ACTIONS[action][1]}")

    # 3. One job

    @app.get("/jobs/{job_id}")
    def one_job(request: Request, job_id: int):
        job = job_or_none(job_id)
        if job is None:
            return show(request, "error.html", 404, title="Not found", text=f"There is no job {job_id}.")
        return show(request, "job.html", page="history", **_details(folder, jobs, job))

    @app.get("/part/jobs/{job_id}")
    def part_job(request: Request, job_id: int):
        job = job_or_none(job_id)
        return part(request, "_timeline.html", **_details(folder, jobs, job)) if job else Response(status_code=404)

    @app.get("/jobs/{job_id}/files/{name}")
    def file(request: Request, job_id: int, name: str):
        path = folder / "runs" / str(job_id) / name
        if not re.fullmatch(r"[\w\-]+\.(?:png|pdf)", name) or not path.is_file():
            return show(request, "error.html", 404, title="Not found", text="This file does not exist.")
        return FileResponse(path)

    # 4. History

    def filtered(request: Request) -> tuple[list[Job], dict[str, str]]:
        q = {key: request.query_params.get(key, "")[:200] for key in ("search", "status", "company", "from", "to")}
        def day(text: str, add: int = 0) -> float | None:
            try:
                return (datetime.strptime(text, "%Y-%m-%d") + timedelta(days=add)).timestamp()
            except ValueError:
                return None
        found = jobs.list(statuses=(q["status"],) if q["status"] in LABELS else (), company=q["company"], since=day(q["from"]), until=day(q["to"], 1), search=q["search"])
        return found, q

    @app.get("/history")
    def history(request: Request):
        found, q = filtered(request)
        page = "_history.html" if request.headers.get("hx-request") else "history.html"
        companies = sorted({job.company for job in jobs.list() if job.company})
        values = {"jobs": found, "q": q, "companies": companies, "any": bool(found) or bool(jobs.list(limit=1)), "calls": {j.id: jobs.store.calls_for_job(str(j.id)) for j in found},
                  "query": request.url.query}
        return part(request, page, **values) if page.startswith("_") else show(request, page, page="history", **values)

    @app.get("/history.csv")
    def history_csv(request: Request):
        out = io.StringIO()
        table = csv.writer(out)
        table.writerow(["id", "status", "company", "title", "location", "added", "submitted", "llm_calls", "url", "reason"])
        for job in filtered(request)[0]:
            table.writerow([_cell(v) for v in (job.id, job.label, job.company, job.title, job.location, _iso(job.created_at), _iso(job.submitted_at) if job.status == "submitted" else "",
                                              jobs.store.calls_for_job(str(job.id)), job.url, job.reason)])
        return Response(out.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="applications.csv"'})

    # 5. Profile

    def profile_page(request: Request, status: int = 200, errors: dict[str, str] | None = None, typed: dict[str, str] | None = None, **values: Any):
        profile = load_profile(folder / "profile")
        kept = folder / "profile" / "resume.pdf"
        guesses = {}
        if kept.exists() and not profile.answers.get("email"):
            try:
                guesses = guess_answers(read_resume(kept))
            except ResumeError:
                pass
        if profile.answers.get("country", "").lower() == "india":
            guesses["currency"] = "INR"
        guesses["work_countries"] = profile.answers.get("country", "")
        groups = [(key, title, note, [(q, (typed or {}).get(q.key, profile.answers.get(q.key, guesses.get(q.key) or q.default))) for q in questions_for(typed or profile.answers, key)],
                   all(q.key in profile.answers for q in questions_for(profile.answers, key)))
                  for key, title, note in (("contact", "Contact details", "These are hidden from the LLM and filled in by code."),
                                           ("work", "Work and salary", "Never sent to an LLM. Code fills these in."), ("demographics", "Personal questions", "Never sent to an LLM."))]
        return show(request, "profile.html", status, page="profile", profile=profile, todo=profile.missing(), groups=groups, errors=errors or {}, has_resume=kept.exists(),
                    ideas=STORY_IDEAS, least=MIN_STORIES, most=MAX_STORIES, FIELDS=FIELDS, **values)

    @app.get("/profile")
    def profile_get(request: Request):
        return profile_page(request)

    @app.post("/profile/resume")
    async def upload(request: Request):
        given = (await request.form()).get("resume")
        if not getattr(given, "filename", ""):
            return back("/profile#resume", "Choose a PDF file first.", "bad")
        waiting_file = folder / "profile" / "upload.pdf"
        waiting_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(waiting_file, "wb") as out:
            shutil.copyfileobj(given.file, out)
        try:
            await asyncio.to_thread(read_resume, waiting_file)
            keep_resume(waiting_file, folder / "profile")
        except ResumeError as error:
            return back("/profile#resume", str(error).replace("upload.pdf", given.filename[:80]), "bad")
        finally:
            waiting_file.unlink(missing_ok=True)
        return back("/profile#contact", "Your resume is saved. Now check your contact details.")

    @app.post("/profile/answers/{group}")
    async def save_answers(request: Request, group: str):
        form, profile = dict(await request.form()), load_profile(folder / "profile")
        typed = {**profile.answers, **{k: str(v) for k, v in form.items() if k != "csrf"}}
        errors = {}
        for question in questions_for(typed, group):
            try:
                profile.answers[question.key] = clean_answer(question, str(form.get(question.key, "") or (question.default if question.key not in form else "")))
            except ValueError as error:
                errors[question.key] = str(error)
        if errors:
            return profile_page(request, 400, errors, typed, open_group=group)
        save_profile(profile, folder / "profile")
        return back({"contact": "/profile#facts", "work": "/profile#demographics"}.get(group, "/profile#stories"), "Saved.")

    @app.post("/profile/facts/read")
    def read_facts(request: Request):
        profile, kept = load_profile(folder / "profile"), folder / "profile" / "resume.pdf"
        if not kept.exists():
            return back("/profile#resume", "Upload your resume first.", "bad")
        if not profile.answers.get("full_name"):
            return back("/profile#contact", "Save your contact details first, so that they can be hidden from the LLM.", "bad")
        llm = LLM(load_config(folder), jobs.store, profile.redactor(), keys=read_keys)
        try:
            profile.facts = build_facts(llm, read_resume(kept))
        except (NoProviderWorked, ResumeError) as error:
            return back("/profile#facts", str(error), "bad")
        except PromptTooLong:
            return back("/profile#facts", "Your resume is too long for one LLM call. Use a shorter one, or raise max_tokens_per_call in config.yaml.", "bad")
        finally:
            llm.close()
        save_profile(profile, folder / "profile")
        return back("/profile#facts", f"Your resume has {len(profile.facts.facts)} facts. Please read them once.")

    @app.post("/profile/facts/confirm")
    def confirm(request: Request):
        profile = load_profile(folder / "profile")
        if not profile.facts.facts:
            return back("/profile#facts", "There are no facts yet. Read your resume first.", "bad")
        profile.facts.confirmed = True
        save_profile(profile, folder / "profile")
        return back("/profile#work", "Your facts are confirmed.")

    @app.post("/profile/facts/change")
    async def change_fact(request: Request):
        form, profile = await request.form(), load_profile(folder / "profile")
        bank, fact_id = profile.facts, str(form.get("id", ""))
        try:
            if form.get("do") == "remove":
                bank.remove(fact_id)
                note = f"{fact_id} is removed."
            elif form.get("do") == "add":
                new = bank.add(str(form.get("kind", "detail")) if form.get("kind") in ("skill", "other", "job", "project", "education") else "detail",
                               str(form.get("text", "")), parent=str(form.get("parent")) if form.get("parent") else None)
                note = f"{new.id} is added."
            else:
                fields = {name: str(form[name]) for name in FIELDS if name in form}
                bank.change(fact_id, str(form["text"]) if "text" in form else None, **fields)
                note = f"{fact_id} is changed."
        except ValueError as error:
            return back("/profile#facts", str(error), "bad")
        save_profile(profile, folder / "profile")
        return back("/profile#facts", note)

    @app.post("/profile/stories")
    async def stories(request: Request):
        form, profile = await request.form(), load_profile(folder / "profile")
        texts = [str(form.get(f"story_{i}", "")).strip() for i in range(MAX_STORIES)]
        texts = [text for text in texts if text]
        short = [i for i, text in enumerate(texts, 1) if len(text.split()) < 15]
        profile.set_stories(texts)
        save_profile(profile, folder / "profile")  # keep what was typed, even if it is not enough yet
        if short or len(texts) < MIN_STORIES:
            return back("/profile#stories", f"Saved, but story {short[0]} needs at least 15 words." if short else f"Saved. {MIN_STORIES - len(texts)} more to go.", "bad")
        return back("/profile#sample", "Your stories are saved.")

    @app.post("/profile/sample")
    async def sample(request: Request):
        text, profile = str((await request.form()).get("sample", "")).strip(), load_profile(folder / "profile")
        if len(text.split()) < 50:
            return back("/profile#sample", f"That is {len(text.split())} words. Please paste at least 50.", "bad")
        profile.writing_sample = text
        save_profile(profile, folder / "profile")
        return back("/profile", "Your writing sample is saved." + (" Your profile is finished." if not profile.missing() else ""))

    @app.post("/profile/saved")
    async def saved(request: Request):
        form, profile = await request.form(), load_profile(folder / "profile")
        try:
            item = profile.saved[int(str(form.get("index")))]
        except (ValueError, IndexError):
            return back("/profile#saved", "That answer no longer exists.", "bad")
        if form.get("do") == "remove":
            profile.saved.remove(item)
        elif str(form.get("answer", "")).strip():
            item.answer = str(form["answer"]).strip()
        save_profile(profile, folder / "profile")
        return back("/profile#saved", "Saved.")

    # 6. Settings

    @app.get("/settings")
    def settings(request: Request):
        config, known = load_config(folder), read_keys()
        keys_set = {p.name: "not needed" if p.key_env is None else "set" if known.get(p.key_env) else "missing" for p in config.providers}
        return show(request, "settings.html", page="settings", config=config, keys_set=keys_set, calls=jobs.store.calls_today(), sent_today=jobs.sent_today(), test=llm_test)

    @app.post("/settings/provider")
    async def provider(request: Request):
        form = await request.form()
        name, do = str(form.get("name", "")), form.get("do")
        try:
            if do in ("up", "down"):
                move_provider(folder, name, -1 if do == "up" else 1)
            else:
                edit_provider(folder, name, str(form.get("base_url", "")), str(form.get("model", "")))
        except StopIteration:
            return back("/settings", "That provider no longer exists.", "bad")
        except ConfigError as error:
            return back("/settings", str(error).replace("config.yaml has a problem:", "That does not work:"), "bad")
        return back("/settings", "Saved.")

    @app.post("/settings/apply")
    async def apply_settings(request: Request):
        form = await request.form()
        try:
            limit = int(str(form.get("daily_limit", "")))
            if not 0 <= limit <= 500:
                raise ValueError
        except ValueError:
            return back("/settings", "The daily limit must be a number from 0 to 500.", "bad")
        try:
            edit_apply(folder, limit, form.get("review") == "on", str(form.get("resume", "tailored")))
        except ConfigError:
            return back("/settings", "Choose which resume to send.", "bad")
        return back("/settings", "Saved.")

    @app.post("/settings/test")
    def start_test(request: Request):
        if not llm_test["running"]:
            llm_test.update(running=True, reports=[], error="")

            def run():
                try:
                    test_providers(load_config(folder), jobs.store, keys=read_keys, on_check=lambda report, check: llm_test["reports"].append(report) if check is None else None)
                except Exception:
                    llm_test["error"] = "The test stopped early. Check config.yaml and try again."
                finally:
                    llm_test["running"] = False
            threading.Thread(target=run, daemon=True).start()
        return part(request, "_test.html", test=llm_test)

    @app.get("/part/test")
    def part_test(request: Request):
        return part(request, "_test.html", test=llm_test)

    return app


def _work_forever(folder: Path, stop: threading.Event, keys) -> None:
    """Be the worker whenever no other process is. A command in the terminal may be it for a while."""
    while not stop.is_set():
        try:
            Worker(folder, say=lambda text: None, keys=keys).run(stop=stop)
        except Exception:  # the web app must stay up
            pass
        stop.wait(1)


def _details(folder: Path, jobs, job: Job) -> dict[str, Any]:
    run = folder / "runs" / str(job.id)

    def load(name: str) -> Any:
        try:
            return json.loads((run / f"{name}.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return None

    profile = load_profile(folder / "profile")
    research = load("research") or []
    texts = {**{f.id: f.text for f in profile.facts.facts}, **{s.id: s.text for s in profile.stories}, **{r["id"]: r["text"] for r in research}}
    pictures = [(name, title) for name, title in [("job.png", "The job page"), *((f"form-{i}.png", f"The form, page {i}") for i in range(1, 13)),
                                                  ("after-submit.png", "After submitting")] if (run / name).exists()]
    events = jobs.events(job.id)
    return {"job": job, "events": events, "resume": side_by_side(load("resume"), texts), "written": load("write"), "sent": load("sent"), "check": load("check"), "research": research,
            "texts": texts, "pictures": pictures, "own_resume": (load("choice") or "").startswith("original"), "files": sorted(p.name for p in run.glob("*.pdf")), "calls": jobs.store.calls_for_job(str(job.id)),
            "done_stages": {e["stage"] for e in events}}


def _last_picture(folder: Path, job: Job) -> str | None:
    pictures = sorted((folder / "runs" / str(job.id)).glob("*.png"), key=lambda p: p.stat().st_mtime)
    return pictures[-1].name if pictures and job.status in ("unconfirmed", "review") else None


def _cell(value: Any) -> str:
    """Text from a job page must not turn into a formula when the file is opened in a spreadsheet."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t") else text


def _iso(at: float | None) -> str:
    return datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M") if at else ""


def _ago(at: float) -> str:
    seconds = time.time() - at
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = int(seconds // size)
            return f"{count} {name}{'s' if count > 1 else ''} ago"
    return "just now"


def _clock(at: float) -> str:
    return datetime.fromtimestamp(at).strftime("%d %b, %H:%M:%S")


def _duration(seconds: float) -> str:
    return f"{int(seconds // 60)} min {int(seconds % 60)} s" if seconds >= 60 else f"{int(seconds)} s"


def serve(port: int) -> int:
    address = f"http://127.0.0.1:{port}"
    with socket.socket() as probe:
        busy = probe.connect_ex(("127.0.0.1", port)) == 0
    if busy:
        try:
            ours = "apply-web-app" in httpx.get(address, timeout=3, trust_env=False).text
        except httpx.HTTPError:
            ours = False
        if not ours:
            print(f"Another program uses port {port}. Choose another one, for example: trueply web {port + 1}")
            return 1
        print(f"The web app is already running at {address}")
        if has_screen():
            webbrowser.open(address)
        return 0
    load_config()  # a mistake in config.yaml should show here, not in the browser
    print(f"The web app runs at {address}\nKeep this window open. Press Ctrl-C to stop it.")
    if has_screen():
        threading.Timer(1.0, webbrowser.open, (address,)).start()
    else:
        print(f"This computer has no screen. From your own computer, run: ssh -L {port}:127.0.0.1:{port} you@this-computer\nThen open the address above there.")
    uvicorn.run(create_app(port=port), host="127.0.0.1", port=port, log_level="warning", timeout_graceful_shutdown=3)
    return 0
