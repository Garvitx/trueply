"""Resume reading, the fact bank, the interview, and the whole trueply setup command."""

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from fake_llm import FakeLLM, answer, daily_limit

from trueply.config import Config
from trueply.facts import FactBank, build_facts
from trueply.llm import LLM, NoProviderWorked
from trueply.privacy import Redactor
from trueply.profile import QUESTIONS, Profile, ProfileError, clean_answer, load_profile, questions_for, save_profile
from trueply.resume import Resume, ResumeError, guess_answers, read_resume
from trueply.store import Store

PDF = Path(__file__).with_name("sample-resume.pdf")
LINES = ["Jane Doe | Pune, India | jane@example.com", "SUMMARY", "Engineer with 3 years of experience.", "EXPERIENCE", "Engineer, Acme  Jan 2022 - Present",
         "\u2022 Cut costs by 40% for 1,200 users with better", "caching.", "\u2022 Hired 2 people", "SKILLS",
         "Tools: Python, AWS (EC2, S3), SQL (basic)", "Won the city chess cup in 2019"]


def entry(**changes):
    return {"section": "job", "title": "Engineer", "organisation": "Acme", "place": None, "start": "Jan 2022", "end": "Present",
            "header_lines": [5], "points": [{"lines": [6, 7]}, {"lines": [8]}], **changes}


def resume_map(*entries, **changes):
    return {"entries": list(entries) or [entry()], "skills": ["Python", "SQL"], "summary_lines": [2, 3], **changes}


def sort(tmp_path, *replies):
    with FakeLLM([answer(reply) for reply in replies]) as server:
        config = Config(providers=[{"name": "p", "base_url": server.url, "model": "m"}])
        llm = LLM(config, Store(tmp_path / "a.db"), Redactor(name="Jane Doe"))
        bank = build_facts(llm, Resume(LINES))
        return bank, server.requests


# Fact bank

def test_facts_are_the_resumes_own_words(tmp_path):
    bank, _ = sort(tmp_path, resume_map())
    assert [(f.id, f.kind, f.parent, f.text) for f in bank.facts] == [
        ("F1", "summary", None, "Engineer with 3 years of experience."),
        ("F2", "job", None, "Engineer, Acme Jan 2022 - Present"),
        ("F3", "detail", "F2", "Cut costs by 40% for 1,200 users with better caching."),
        ("F4", "detail", "F2", "Hired 2 people"),
        ("F5", "skill", None, "Python"), ("F6", "skill", None, "AWS"), ("F7", "skill", None, "EC2"), ("F8", "skill", None, "S3"),
        ("F9", "skill", None, "SQL (basic)"),
        ("F10", "other", None, "Won the city chess cup in 2019")]  # the LLM forgot this line, the code kept it


def test_the_word_null_means_empty(tmp_path):
    bank, requests = sort(tmp_path, resume_map(entry(place="null", organisation="None")))
    assert len(requests) == 1 and bank.facts[1].place is None and bank.facts[1].organisation is None


def test_every_number_and_date_has_its_own_id(tmp_path):
    bank, _ = sort(tmp_path, resume_map())
    assert [(v.id, v.text) for f in bank.facts[:4] for v in f.values] == [
        ("F1.1", "3 years"), ("F2.1", "Jan 2022"), ("F2.2", "Present"), ("F3.1", "40%"), ("F3.2", "1,200 users"), ("F4.1", "2 people")]


def test_code_does_the_easy_parts_so_that_a_weak_model_cannot_spoil_them(tmp_path):
    good, requests = sort(tmp_path, resume_map())
    shown = requests[0]["body"]["messages"][1]["content"]
    assert "Jane" not in shown and "[[" not in shown and "Python" not in shown  # contact line and skills section
    lumped, _ = sort(tmp_path, resume_map(entry(header_lines=[5, 6, 7, 8], points=[]), summary_lines=[2, 3]))
    assert [f.text for f in lumped.facts] == [f.text for f in good.facts]


def test_glued_bullets_are_split_and_a_forgotten_wrapped_line_is_attached(tmp_path):
    lines = ["Engineer with long experience in many different fields of work, mostly with Python and", "Go.", "EXPERIENCE",
             "Engineer, Acme Jan 2022 - Present", "Built a tool.", "Hired 2 people."]
    glued = resume_map(entry(header_lines=[4], points=[{"lines": [5, 6]}]), summary_lines=[1], skills=[])
    with FakeLLM([answer(glued)]) as server:
        llm = LLM(Config(providers=[{"name": "p", "base_url": server.url, "model": "m"}]), Store(tmp_path / "a.db"), Redactor())
        texts = [f.text for f in build_facts(llm, Resume(lines)).facts]
    assert texts == [f"{lines[0]} Go.", lines[3], "Built a tool.", "Hired 2 people."]


def test_own_project_link_in_a_bullet_is_not_a_contact_line():
    from trueply.facts import _is_contact
    me = Redactor(name="Jane Doe", links=["github.com/jane"])
    assert _is_contact("github.com/jane | Jane Doe | Pune, India", me)
    assert _is_contact("https://www.github.com/jane/ (Other)", me)
    assert not _is_contact("Wrote a log parser that cut triage time (github.com/jane/tool)", me)
    assert not _is_contact("jane (Specialist, rating 1523), github.com/jane", me)
    assert not _is_contact("tool - https://github.com/jane/tool (640 stars)", me)


def test_leftover_lines_with_a_number_are_always_kept(tmp_path):
    lines = [*LINES[:8], "CGPA 8.9", "PATENTS AND TALKS"]
    with FakeLLM([answer(resume_map(skills=[]))]) as server:
        llm = LLM(Config(providers=[{"name": "p", "base_url": server.url, "model": "m"}]), Store(tmp_path / "a.db"), Redactor())
        assert [f.text for f in build_facts(llm, Resume(lines)).facts if f.kind == "other"] == ["CGPA 8.9"]


def test_unknown_headings_are_not_facts_but_their_lines_are(tmp_path):
    lines = [*LINES[:5], *LINES[5:8], "OPEN SOURCE", "Fixed 3 bugs in Kafka"]
    odd = {**entry(section="other", title="OPEN SOURCE", organisation=None, start=None, end=None), "header_lines": [9], "points": [{"lines": [10]}]}
    with FakeLLM([answer(resume_map(entry(), odd, skills=[]))]) as server:
        llm = LLM(Config(providers=[{"name": "p", "base_url": server.url, "model": "m"}]), Store(tmp_path / "a.db"), Redactor(name="Jane Doe"))
        facts = build_facts(llm, Resume(lines)).facts
    assert facts[-1].text == "Fixed 3 bugs in Kafka" and "OPEN SOURCE" not in str(facts)


@pytest.mark.parametrize("text, values", [
    ("handle time 9:40, 4.2k reputation, 3x faster", ["9:40", "4.2k", "3x"]), ("Call 512-555-0143", []),
    ("C++17, EC2, p99 of 85 ms", ["85 ms"]), ("$4,500 in deposits, 8.1/10, 250+ stations", ["$4,500", "8.1/10", "250+"]),
    ("June 2018 \u2013 March 2021, now 2 people", ["June 2018", "March 2021", "2 people"]),
])
def test_numbers_and_dates(text, values):
    assert [v.text for v in FactBank().add("other", text).values] == values


@pytest.mark.parametrize("wrong, words", [
    (resume_map(entry(title="Senior Engineer")), "'Senior Engineer' is not in the resume"),
    (resume_map(entry(start="Jan 2020")), "'Jan 2020' is not in the resume"),
    (resume_map(skills=["Kubernetes"]), "'Kubernetes' is not in the resume"),
    (resume_map(summary_lines=[99]), "no lines [99]"),
    (resume_map(entry(points=[])), "Lines [6, 7, 8, 11] are not used"),
    (resume_map(entry(header_lines=[])), "no header_lines"),
])
def test_invented_or_lost_things_are_sent_back(tmp_path, wrong, words):
    bank, requests = sort(tmp_path, wrong, resume_map())
    assert len(requests) == 2 and words in requests[1]["body"]["messages"][-1]["content"]
    assert "Senior" not in str(bank) and "Kubernetes" not in str(bank)


def test_a_split_bullet_is_joined_and_no_line_is_used_twice(tmp_path):
    split = entry(points=[{"lines": [6]}, {"lines": [7]}, {"lines": [8]}, {"lines": [6, 7]}])
    bank, _ = sort(tmp_path, resume_map(split, entry()))
    assert [f.text for f in bank.facts if f.kind == "detail"] == ["Cut costs by 40% for 1,200 users with better caching.", "Hired 2 people"]


def test_correcting_facts():
    bank = FactBank()
    job = bank.add("job", "Engineer, Acme Jan 2022 - Present", title="Engineer", organisation="Acme", start="Jan 2022")
    bank.add("detail", "Hired 2 people", parent="F1")
    bank.add("skill", "Python")
    bank.change("f1", start="Mar 2022")
    assert job.text == "Engineer, Acme Mar 2022 - Present" and job.values[0].text == "Mar 2022"
    assert bank.change("F2", "Hired 3 people").values[0].text == "3 people"
    bank.remove("F3")
    assert bank.add("detail", "Led a team", parent="F1").id == "F4"  # F3 is never used again
    assert [f.id for f in bank.facts] == ["F1", "F2", "F4"]
    bank.remove("F1")
    assert bank.facts == []
    with pytest.raises(ValueError):
        bank.change("F1", "x")
    with pytest.raises(ValueError):
        bank.add("skill", "  ")


# Reading the PDF

def test_sample_resume_is_read_with_contact_details():
    found = guess_answers(read_resume(PDF))
    assert found == {"full_name": "Aarav Mehta", "email": "aarav.mehta@example.com", "phone": "+91 98765 43210",
                     "linkedin": "linkedin.com/in/aarav-mehta-sample", "github": "github.com/aarav-mehta-sample"}


def test_github_guess_is_the_account_and_broken_links_are_not_guessed():
    found = guess_answers(Resume(["github.com/jane/tool", "linkedin.com/in/jane-", "doe-12"]))
    assert found == {"github": "github.com/jane"}


def test_unusable_files_are_explained(tmp_path):
    from pypdf import PdfWriter
    (tmp_path / "bad.pdf").write_text("hello")
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    writer.write(tmp_path / "scan.pdf")
    writer.encrypt("secret")
    writer.write(tmp_path / "locked.pdf")
    for name, words in (("none.pdf", "no file"), ("bad.pdf", "cannot be read as a PDF"), ("scan.pdf", "may be a scan"),
                        ("locked.pdf", "password")):
        with pytest.raises(ResumeError, match=words):
            read_resume(tmp_path / name)


# Questions

@pytest.mark.parametrize("key, raw, clean", [
    ("phone", "+91 98765 43210", "+91 98765 43210"), ("linkedin", "linkedin.com/in/x", "https://linkedin.com/in/x"),
    ("relocate", "Y", "yes"), ("notice_days", "2 months", "60"), ("notice_days", "None", "0"), ("notice_days", "45", "45"),
    ("current_salary", "12 LPA", "1200000"), ("current_salary", "12,00,000", "1200000"), ("current_salary", "$90k", "90000"),
    ("current_salary", "1.5 cr", "15000000"), ("current_salary", "", ""), ("currency", "inr", "INR"),
    ("start_date", "After notice", "after my notice period"), ("start_date", "2099-01-31", "2099-01-31"),
    ("locations", "Pune, , Delhi,Pune", "Pune, Delhi"),
])
def test_answers_are_put_in_one_form(key, raw, clean):
    assert Profile().set_answer(key, raw) == clean


@pytest.mark.parametrize("key, raw", [
    ("full_name", "Jane"), ("email", "jane@"), ("phone", "98765 43210"), ("linkedin", "my page"), ("relocate", "maybe"),
    ("notice_days", "soon"), ("current_salary", "12"), ("current_salary", "10 to 12 LPA"), ("start_date", "2020-01-01"),
    ("start_date", "tomorrow"), ("currency", "rupees"), ("city", " "),
])
def test_unclear_answers_are_refused(key, raw):
    with pytest.raises(ValueError):
        clean_answer(next(q for q in QUESTIONS if q.key == key), raw)


def test_personal_questions_are_only_asked_if_wanted():
    assert [q.key for q in questions_for({"demographics": "yes"}, "demographics")] == ["demographics"]
    asked = questions_for({"demographics": "no"}, "demographics")
    assert len(asked) == 6 and {q.default for q in asked[1:]} == {"Prefer not to say"}


def test_profile_is_private_and_survives_saving(tmp_path):
    folder = tmp_path / "profile"
    profile = Profile(writing_sample="Hello \u20b9 there")
    profile.set_answer("postcode", "011077")
    profile.set_stories(["One", "Two\nlines"])
    profile.facts.add("skill", "Python")
    save_profile(profile, folder)
    assert load_profile(folder) == profile
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert {stat.S_IMODE(p.stat().st_mode) for p in folder.iterdir()} == {0o600}
    (folder / "facts.yaml").write_text("facts: [")
    with pytest.raises(ProfileError, match="facts.yaml"):
        load_profile(folder)


# The whole command

CONTACT = ["", "", "", "14 Sector 21", "New Delhi", "Delhi", "110077", "India", "", "", ""]
WORK = ["", "no", "30 days", "", "", "12 LPA", "18 LPA", "Delhi, Pune", "", "yes", "", ""]
STORIES = [line for n in range(3) for line in (f"Story number {n} " + "about my work " * 5, ".")] + [""]
SAMPLE = ["I write plainly and say what I mean. " * 8, "."]


def sample_map(body):
    """Sorts tests/sample-resume.pdf the way a good model does."""
    lines = dict(re.findall(r"^(\d+)\| (.*)$", body["messages"][1]["content"], re.M))
    at = {text: int(n) for n, text in lines.items()}
    head = next(n for text, n in at.items() if text.startswith("Software Engineer, KiranaLoop"))
    rest = [n for n in at.values() if n > head]
    return answer({"entries": [{"section": "job", "title": "Software Engineer", "organisation": "KiranaLoop", "place": None,
                                "start": "Dec 2025", "end": "Present", "header_lines": [head],
                                "points": [{"lines": [n]} for n in rest]}],
                   "skills": ["Python"], "summary_lines": [n for n in at.values() if n < head]})


@pytest.fixture
def setup(tmp_path):
    def run(server, *typed):
        (tmp_path / "config.yaml").write_text(f"providers:\n  - {{name: p, base_url: '{server.url}', model: m}}\n")
        done = subprocess.run([Path(sys.executable).parent / "apply", "setup", PDF], input="\n".join([*typed, ""]), text=True,
                              env={**os.environ, "TRUEPLY_HOME": str(tmp_path)}, capture_output=True, timeout=60)
        assert "Traceback" not in done.stdout + done.stderr
        return done
    run.folder = tmp_path / "profile"
    return run


def test_setup_from_start_to_finish(setup):
    with FakeLLM(sample_map) as server:
        done = setup(server, *CONTACT, "", *WORK, "", *STORIES, *SAMPLE)
        assert done.returncode == 0 and "Done. Your profile has" in done.stdout, done.stdout
        sent = "".join(r["raw"] for r in server.requests)
    assert server.calls == 1
    assert not re.search(r"aarav|mehta|98765|110077|sector|1200000|LPA|sponsor", sent, re.I)
    profile = load_profile(setup.folder)
    assert profile.missing() == [] and profile.answers["current_salary"] == "1200000"
    assert profile.answers["work_countries"] == "India" and profile.answers["demographics"] == "yes"
    assert [s.id for s in profile.stories] == ["S1", "S2", "S3"]
    assert (setup.folder / "resume.pdf").read_bytes() == PDF.read_bytes()


def test_setup_can_be_stopped_and_continued_without_asking_twice(setup):
    with FakeLLM(sample_map) as server:
        assert setup(server, *CONTACT).returncode == 130
        assert setup(server, "-F4", "+F2", "Mentored an intern", "", "").returncode == 130
        done = setup(server, *WORK[1:], "", *STORIES, *SAMPLE)
        assert done.returncode == 0, done.stdout
        assert "Full name" not in done.stdout and "YOUR FACTS" not in done.stdout and server.calls == 1
        texts = [f.text for f in load_profile(setup.folder).facts.facts]
        assert "Mentored an intern" in texts
        again = setup(server, "")
        assert again.returncode == 0 and "already complete" in again.stdout


def test_setup_keeps_answers_when_no_llm_is_available(setup):
    with FakeLLM([daily_limit()]) as server:
        done = setup(server, *CONTACT)
    assert done.returncode == 1 and "Your answers are saved" in done.stdout
    assert yaml.safe_load((setup.folder / "answers.yaml").read_text())["city"] == "New Delhi"
