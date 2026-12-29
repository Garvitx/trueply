"""A finished profile, and a fake LLM that does every task of an application properly."""

from __future__ import annotations

import json
import re
from pathlib import Path

from fake_llm import FakeLLM, Step, answer
from trueply.profile import Profile, save_profile


def make_profile(folder: Path) -> Profile:
    profile = Profile(writing_sample="Hi all, quick update. " * 15)
    for key, value in {"full_name": "Aarav Mehta", "email": "aarav.mehta@example.com", "phone": "+91 98765 43210", "street": "14 Sector 21",
                       "city": "New Delhi", "state": "Delhi", "postcode": "110077", "country": "India", "linkedin": "linkedin.com/in/aarav-sample",
                       "github": "github.com/aarav-sample", "website": "", "work_countries": "India", "sponsorship": "yes", "notice_days": "60",
                       "start_date": "after my notice period", "currency": "INR", "current_salary": "12 LPA", "expected_salary": "18 LPA",
                       "locations": "Bengaluru, Gurugram", "remote": "yes", "relocate": "yes", "heard_from": "Company website", "consent": "yes",
                       "demographics": "yes"}.items():
        profile.set_answer(key, value)
    bank = profile.facts
    bank.add("summary", "Backend engineer with 1 year of experience.")
    job = bank.add("job", "Software Engineer, KiranaLoop Dec 2025 - Present", title="Software Engineer", organisation="KiranaLoop", start="Dec 2025", end="Present")
    bank.add("detail", "Built the order service in Python and PostgreSQL for 450 stores.", parent=job.id)
    bank.add("detail", "Cut search time from 820 ms to 190 ms with Redis.", parent=job.id)
    bank.add("project", "MetroMate: route planner", title="MetroMate")
    bank.add("education", "B.Tech in Computer Science, IIIT Delhi 2021 - 2025", title="B.Tech in Computer Science", organisation="IIIT Delhi", start="2021", end="2025")
    for skill in ("Python", "PostgreSQL", "Redis"):
        bank.add("skill", skill)
    bank.confirmed = True
    profile.set_stories(["Search was slow, so I logged the queries and added an index.", "I built a route planner for my parents.",
                         "I once locked a table by mistake and wrote a checklist after it."])
    save_profile(profile, folder / "profile")
    return profile


LETTER = [("I am applying to Northwind Robotics as a backend engineer because parcel robots need planning software that answers quickly.", ["R1"]),
          ("I built the order service at KiranaLoop in Python and PostgreSQL for 450 stores.", ["F3"]),
          ("I also cut search time from 820 ms to 190 ms with Redis.", ["F4"]),
          ("I would like to work on the planning service at Northwind Robotics.", [])]
WHY = [("Northwind Robotics puts robots into warehouses that were built for people, and I like that kind of practical problem.", ["R1"]),
       ("At KiranaLoop I built the order service in Python and PostgreSQL for 450 stores, so I know how much people rely on such software.", ["F3"])]


def claims(pairs) -> list[dict]:
    return [{"text": text, "sources": sources} for text, sources in pairs]


def brain(body: dict) -> Step:
    """Plays the LLM. Looks at which schema is wanted, and answers from the prompt like a careful model."""
    task, prompt = body["response_format"]["json_schema"]["name"], body["messages"][1]["content"]
    if task == "Understanding":
        return answer({"must_haves": ["Experience with Python", "Experience with PostgreSQL"], "nice_to_haves": ["Kubernetes"],
                       "keywords": ["Python", "PostgreSQL", "Kubernetes", "Redis"], "permit_quote": None, "permit_country": None, "sponsorship_offered": None})
    if task == "Fit":
        count = len(re.findall(r"^\d+\. ", prompt.split("Facts:")[0], re.M))
        return answer({"matches": [{"requirement": i, "met": "yes" if i < 3 else "no", "fact_ids": ["F3"] if i < 3 else []} for i in range(1, count + 1)]})
    if task == "Findings":
        return answer({"findings": [{"page": 1, "quote": "Northwind Robotics makes parcel robots that fit into old city warehouses."}]})
    if task == "Tailored":
        return answer({"summary": {"text": "Backend engineer with 1 year of experience.", "sources": ["F1"]},
                       "bullets": claims([("Built the order service for 450 stores in Python and PostgreSQL.", ["F3"]), ("Cut search time from 820 ms to 190 ms with Redis.", ["F4"])]),
                       "skill_ids": ["F8", "F7"]})
    if task == "Written":
        asked = re.findall(r"^(\d+)\. (.+)$", prompt.split("Questions.")[1], re.M) if "Questions." in prompt else []
        return answer({"letter": claims(LETTER) if "Write a cover letter" in prompt else [],
                       "answers": [{"question": int(n), "only_the_person_knows": not re.search(r"why|tell us|proud", text, re.I),
                                    "sentences": claims(WHY) if re.search(r"why|tell us|proud", text, re.I) else []} for n, text in asked]})
    if task == "Step":
        return answer({"name": None})
    if task == "Doubts":
        return answer({"doubts": []})
    if task == "Mappings":
        labels = re.findall(r"^(\d+)\. (.+?) \[", prompt.split("<page>")[1], re.M)
        return answer({"fields": [{"field": int(n), "profile_key": "full_name" if "call you" in label else "email" if "write to" in label else None} for n, label in labels]})
    raise AssertionError(f"unexpected task {task}: {json.dumps(body)[:300]}")


def set_up(folder: Path, llm: FakeLLM, **settings) -> None:
    lines = "".join(f"  {k}: {json.dumps(v)}\n" for k, v in {"show_browser": False, **settings}.items())
    (folder / "config.yaml").write_text(f"providers:\n  - {{name: fake, base_url: '{llm.url}', model: m}}\napply:\n{lines}")
    make_profile(folder)
