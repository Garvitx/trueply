# How it works

For people who want to understand or change the code.

## The idea

The LLM sorts, chooses and rewords. Code copies, checks and fills in. Each sentence that goes out is a claim with the
IDs of its sources, so that both code and a second LLM call can compare it with what is known.

## The steps of one job

Each step saves its result in `runs/<job-id>/`, so a job goes on where it stopped.

| Step | What happens | LLM |
|---|---|---|
| Intake | Read the job and the form, and skip jobs already applied to | |
| Understand | Find must-haves, skills and permit rules | yes |
| Fit | Compare with the profile. Stop only at a hard blocker | yes |
| Research | Collect 2 or 3 facts about the company, copied word for word with links | yes |
| Tailor | Choose and reword facts for the resume, and make the PDF. Skipped with `resume: original` | yes |
| Write | Write the letter and the open questions. Rules fill in everything else | yes |
| Check | Code checks numbers, names and skills. A separate call checks the meaning. Up to 2 rewrites | yes |
| Fill | Fill in the form and read every field back | |
| Submit | Take a screenshot, record "submitting", click, wait for the confirmation | |

## The code

All in `src/trueply/`.

| File | Job |
|---|---|
| `pipeline.py` | The steps above, for one job |
| `jobs.py` | The queue in SQLite, and every rule against applying twice |
| `worker.py` | The one worker. A file lock stops a second one |
| `sites.py` | What is special about Greenhouse, Lever and Ashby, and the general case |
| `form.py` | Reads, fills and reads back form fields. Matches options |
| `answers.py` | The rules that answer known questions from the profile |
| `think.py` | Every LLM task, with its prompt and its checks |
| `checks.py` | The honesty checks that need no LLM |
| `privacy.py` | Swaps personal details for placeholders and back |
| `llm.py`, `replies.py` | One client for all providers: limits, fallback, cache, retries |
| `resume.py`, `facts.py` | Turn a resume PDF into facts |
| `profile.py`, `setup.py` | The questions, and the setup in the terminal |
| `pdf.py` | The resume and letter as PDF |
| `cli.py`, `web/` | Thin layers for the terminal and the web app |

The web app is FastAPI with server-rendered pages and HTMX. All its files are included, so nothing comes from a CDN.

## How a double application is prevented

1. One queue, one worker, one key for all addresses of the same job.
2. The database changes a job to "submitting" before the click, and only if no other entry for that job was sent.
3. After the click, only new confirmation text counts as success.
4. An error counts as "not sent" only if no request with data got through to the site. Anything else is "unconfirmed".
5. After a crash during "submitting", the job is "unconfirmed" and waits for the person.

## Add a job site

Add a class to `sites.py` with only what differs from the general `Site`: how to open the posting, where the form is,
and any field that needs special care. Then add the class to `ADAPTERS`.

## Tests

```bash
uv sync
```

```bash
uv run playwright install chromium
```

```bash
uv run pytest -n 4
```

The tests use a mock company with difficult forms (`tests/mock_site.py`) and a fake LLM server
(`tests/fake_llm.py`). They contact no real company and need no key. `tests/test_traps.py` holds situations that once
fooled the app.
