"""The job queue in SQLite. Every rule against applying twice is enforced here, in the database."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from .store import Store

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, url TEXT NOT NULL, key TEXT NOT NULL UNIQUE, dry_run INTEGER NOT NULL,
  status TEXT NOT NULL, stage TEXT, reason_kind TEXT, reason TEXT, question TEXT,
  platform TEXT, company TEXT, title TEXT, location TEXT, same_job TEXT,
  approved INTEGER NOT NULL DEFAULT 0, wish TEXT, retry_at REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  submitted_at REAL, started_at REAL, seconds REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs (status);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL, at REAL NOT NULL, stage TEXT, text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_job ON events (job_id);
"""

# queued: waiting for the worker. running: being worked on. submitting: the button is about to be pressed.
# submitted: done. dry_run: filled but not sent. review: filled, waits for a yes. parked: needs the person.
# unconfirmed: may or may not have been sent. skipped: closed, or already applied.
SENT = ("submitted", "submitting", "unconfirmed")
LABELS = {"queued": "Waiting", "running": "Working", "submitting": "Submitting", "submitted": "Submitted",
          "dry_run": "Dry run done", "review": "Ready for your review", "parked": "Needs you",
          "unconfirmed": "Unconfirmed", "skipped": "Skipped"}
NEEDS_PERSON = ("parked", "unconfirmed", "review")


@dataclass
class Job:
    id: int
    url: str
    dry_run: bool
    status: str
    stage: str | None = None
    reason_kind: str | None = None
    reason: str | None = None
    question: dict[str, Any] | None = None
    platform: str | None = None
    company: str | None = None
    title: str | None = None
    location: str | None = None
    approved: bool = False
    wish: str | None = None  # "open": show me the browser. "resume": carry on in the window I used.
    retry_at: float | None = None
    created_at: float = 0
    updated_at: float = 0
    submitted_at: float | None = None
    started_at: float | None = None
    seconds: float = 0
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def label(self) -> str:
        return LABELS[self.status]

    @property
    def name(self) -> str:
        return " at ".join(filter(None, (self.title, self.company))) or self.url


def _job(row: sqlite3.Row) -> Job:
    values = {k: row[k] for k in row.keys() if k in Job.__dataclass_fields__}
    values.update(dry_run=bool(row["dry_run"]), approved=bool(row["approved"]),
                  question=json.loads(row["question"]) if row["question"] else None)
    return Job(**values)


def job_key(url: str) -> str:
    """One key for all the addresses of one job, so tracking codes and /apply pages do not matter."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower().removeprefix("www.")
    if host.endswith("greenhouse.io"):
        host = "greenhouse.io"
    if parts.port:
        host += f":{parts.port}"
    path = re.sub(r"/(?:apply|application|apply-now)/?$", "", parts.path.rstrip("/"), flags=re.I).lower()
    ignore = re.compile(r"^(?:utm_.*|gh_src|gclid|fbclid|ref|source|src|lever-.*|trk|_.*)$", re.I)
    query = sorted((k.lower(), v) for k, v in parse_qsl(parts.query) if not ignore.match(k))
    page = parts.fragment if parts.fragment.startswith(("/", "!/")) else ""  # some sites keep the job after the #
    return host + path + ("?" + "&".join(f"{k}={v}" for k, v in query) if query else "") + (f"#{page}" if page else "")


def same_place(one: str, other: str) -> bool:
    """Two pages may write one place differently, or leave it out."""
    first, second = (set(re.findall(r"[^\W\d_]{3,}", text.casefold().replace("bangalore", "bengaluru").replace("gurgaon", "gurugram"))) for text in (one or "", other or ""))
    return not first or not second or bool(first & second)


def clean_url(text: str) -> str:
    url = text.strip()
    if not re.match(r"https?://[^\s/]+\.?[^\s]*$", url, re.I) or not urlsplit(url).hostname:
        raise ValueError(f"'{text.strip()[:80]}' is not a web address. It must start with https://")
    return url


class Jobs:
    def __init__(self, store: Store):
        self.store, self.now = store, store.now
        with self._db() as db:
            db.executescript(SCHEMA)

    def _db(self):
        return self.store._db()

    # Adding and finding

    def add(self, url: str, dry_run: bool = False) -> tuple[Job, bool]:
        """Queue a job. Returns the existing one, and False, if this job is already known and need not run."""
        url, now = clean_url(url), self.now()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM jobs WHERE key = ?", (job_key(url),)).fetchone()
            if row is None:
                row_id = db.execute("INSERT INTO jobs (url, key, dry_run, status, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                                    (url, job_key(url), int(dry_run), "queued", now, now)).lastrowid
                queued = True
            else:
                row_id, status = row["id"], row["status"]
                queued = status in ("dry_run", "review", "parked", "skipped") and not (dry_run and status == "review")
                if queued:
                    db.execute("UPDATE jobs SET status='queued', dry_run=?, reason=NULL, reason_kind=NULL, retry_at=NULL,"
                               " updated_at=? WHERE id=?", (int(dry_run), now, row_id))
                if status == "queued" and row["reason_kind"] == "llm":  # asked for again, so do not wait any longer
                    db.execute("UPDATE jobs SET retry_at=NULL WHERE id=?", (row_id,))
                if status in ("queued", "running") and row["dry_run"] and not dry_run:
                    db.execute("UPDATE jobs SET dry_run=0, updated_at=? WHERE id=?", (now, row_id))  # now it is for real
        return self.get(row_id), queued

    def get(self, job_id: int) -> Job:
        with self._db() as db:
            row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(f"There is no job {job_id}.")
        return _job(row)

    def list(self, *, statuses: tuple[str, ...] = (), company: str = "", since: float | None = None, until: float | None = None,
             search: str = "", limit: int = 500) -> list[Job]:
        where, values = ["1"], []
        if statuses:
            where.append(f"status IN ({','.join('?' * len(statuses))})")
            values += statuses
        if company:
            where.append("company = ?")
            values.append(company)
        if since is not None:
            where.append("created_at >= ?")
            values.append(since)
        if until is not None:
            where.append("created_at < ?")
            values.append(until)
        if search:
            where.append("(instr(lower(coalesce(company,'')||' '||coalesce(title,'')||' '||url), ?) > 0)")
            values.append(search.lower())
        with self._db() as db:
            rows = db.execute(f"SELECT * FROM jobs WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?", (*values, limit)).fetchall()
        return [_job(row) for row in rows]

    def needs_person(self) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('parked','unconfirmed','review')").fetchone()[0]

    # Working on them. Only the one process that holds the worker lock calls these.

    def recover(self) -> None:
        """After a crash: carry on with half-done jobs, but never with one that may have been sent."""
        with self._db() as db:
            stuck = db.execute("SELECT id FROM jobs WHERE status = 'submitting'").fetchall()
            db.execute("UPDATE jobs SET status='unconfirmed', reason_kind='unconfirmed', updated_at=?, reason="
                       "'The app stopped while it was submitting. Check your email or the site to see whether it was sent.'"
                       " WHERE status='submitting'", (self.now(),))
            db.execute("UPDATE jobs SET status='queued' WHERE status='running'")
        for row in stuck:
            self.event(row["id"], "The app stopped while submitting, so this is unconfirmed.", "submit")

    def claim(self) -> Job | None:
        now = self.now()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id FROM jobs WHERE status='queued' AND (retry_at IS NULL OR retry_at <= ?) ORDER BY id LIMIT 1",
                             (now,)).fetchone()
            if row is None:
                return None
            db.execute("UPDATE jobs SET status='running', reason=NULL, reason_kind=NULL, question=NULL, retry_at=NULL, updated_at=?,"
                       " started_at=? WHERE id=?", (now, now, row["id"]))
        return self.get(row["id"])

    def update(self, job_id: int, **values: Any) -> None:
        if "question" in values and values["question"] is not None:
            values["question"] = json.dumps(values["question"])
        values["updated_at"] = self.now()
        with self._db() as db:
            db.execute(f"UPDATE jobs SET {', '.join(f'{k}=?' for k in values)} WHERE id=?", (*values.values(), job_id))

    def identify(self, job_id: int, *, platform: str, company: str, title: str, location: str, final_url: str) -> Job | None:
        """Save what the job is. Returns an earlier application for the same job, if there is one."""
        same = "|".join(re.sub(r"[\W_]+", "", text).casefold() for text in (company, title))
        self.update(job_id, platform=platform, company=company, title=title, location=location, same_job=same)
        with self._db() as db:
            return self._sent_before(db, job_id, job_key(final_url))

    def _sent_before(self, db: sqlite3.Connection, job_id: int, key: str = "") -> Job | None:
        me = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        rows = db.execute(f"SELECT * FROM jobs WHERE id<>? AND status IN {SENT} AND (key=? OR (same_job=? AND ?<>''))",
                          (job_id, key, me["same_job"], me["company"] or "")).fetchall()
        return next((_job(row) for row in rows if row["key"] == key or same_place(row["location"], me["location"])), None)

    def sent_today(self) -> int:
        midnight = datetime.fromtimestamp(self.now()).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self._db() as db:
            return db.execute(f"SELECT COUNT(*) FROM jobs WHERE status IN {SENT} AND coalesce(submitted_at, updated_at) >= ?",
                              (midnight,)).fetchone()[0]

    def begin_submit(self, job_id: int) -> bool:
        """Record 'submitting' before the click. False means that it must not be clicked."""
        with self._db() as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            if self._sent_before(db, job_id):
                return False
            done = db.execute("UPDATE jobs SET status='submitting', stage='submit', submitted_at=?, updated_at=? WHERE id=? AND status='running'"
                              " AND dry_run=0", (self.now(), self.now(), job_id)).rowcount
        return done == 1

    def not_sent(self, job_id: int) -> None:
        """The form refused the click with an error message, so nothing was sent."""
        self.update(job_id, status="running", submitted_at=None)

    # What the person can do. Each step only counts if the job is still in the state the person saw,
    # because the worker may have started to submit it a moment ago.

    def _change(self, job_id: int, only_from: tuple[str, ...], **values: Any) -> bool:
        values["updated_at"] = self.now()
        with self._db() as db:
            return db.execute(f"UPDATE jobs SET {', '.join(f'{k}=?' for k in values)} WHERE id=? AND status IN ({','.join('?' * len(only_from))})",
                              (*values.values(), job_id, *only_from)).rowcount == 1

    def resume(self, job_id: int, wish: str = "resume") -> Job:
        if not self._change(job_id, ("parked", "review", "queued", "skipped"), status="queued", retry_at=None, reason=None, reason_kind=None, wish=wish):
            raise ValueError(_why_not(self.get(job_id)))
        return self.get(job_id)

    def approve(self, job_id: int) -> Job:
        if not self._change(job_id, ("review",), status="queued", approved=1, reason=None, reason_kind=None):
            raise ValueError("This job is not waiting for your review.")
        return self.get(job_id)

    def settle(self, job_id: int, was_submitted: bool) -> Job:
        """The person looked, and says whether an unconfirmed application was sent."""
        now = {"status": "submitted"} if was_submitted else {"status": "queued", "submitted_at": None}
        if not self._change(job_id, ("unconfirmed",), reason=None, reason_kind=None, **now):
            raise ValueError("This job is not unconfirmed.")
        if was_submitted:
            self.event(job_id, "You confirmed that it was submitted.", "submit")
        else:
            self.event(job_id, "You said that it was not submitted, so it will be tried again.", "submit")
        return self.get(job_id)

    # Timeline

    def event(self, job_id: int, text: str, stage: str | None = None) -> None:
        with self._db() as db:
            db.execute("INSERT INTO events (job_id, at, stage, text) VALUES (?,?,?,?)", (job_id, self.now(), stage, text))

    def events(self, job_id: int) -> list[dict[str, Any]]:
        with self._db() as db:
            return [dict(row) for row in db.execute("SELECT * FROM events WHERE job_id=? ORDER BY id", (job_id,))]

    def version(self) -> str:
        """Changes whenever anything about any job changes. Live pages watch this."""
        with self._db() as db:
            row = db.execute("SELECT (SELECT coalesce(max(updated_at),0) FROM jobs) || '-' || (SELECT coalesce(max(id),0) FROM events)").fetchone()
        return row[0]


def _why_not(job: Job) -> str:
    return {"submitted": "This application was already submitted.", "running": "This job is being worked on right now.",
            "submitting": "This job is being submitted right now.", "dry_run": "The dry run is finished. Apply without --dry-run to send it.",
            "unconfirmed": "This may already have been sent, so it is never retried on its own. Check your email first."}[job.status]


def tomorrow(now: float) -> float:
    day = datetime.fromtimestamp(now).replace(hour=0, minute=1, second=0, microsecond=0) + timedelta(days=1)
    return day.timestamp()
