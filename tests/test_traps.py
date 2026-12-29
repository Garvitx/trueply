"""Realistic traps found by an independent review (December 2026). Each one once made the app send something it should not."""

import json

import pytest
from fake_llm import FakeLLM, answer
from helpers import brain, claims
from trueply.form import pick_option, pick_place
from trueply.jobs import job_key
from trueply.pipeline import Run
from trueply.profile import load_profile, save_profile
from test_apply import runs, site, world  # noqa: F401  the same fixtures


def change(world, **answers):
    profile = load_profile(world.folder / "profile")
    for key, value in answers.items():
        profile.set_answer(key, value)
    save_profile(profile, world.folder / "profile")
    return profile


def answer_question(world, job, *texts):
    profile = load_profile(world.folder / "profile")
    for field, text in zip(job.question["fields"], texts, strict=True):
        profile.save_answer(field["label"], text, job.company)
    save_profile(profile, world.folder / "profile")
    world.jobs.resume(job.id)
    return world.again(job)


# Sent twice, or without permission

def test_error_after_the_site_took_the_application_is_not_a_reason_to_send_again(world):
    job = world("late-error")
    assert job.status == "unconfirmed" and len(world.site.received) == 1


@pytest.mark.parametrize("settings, dry_run, status", [({}, True, "dry_run"), ({"review_before_submitting": True}, False, "review"), ({"daily_limit": 0}, False, "queued")])
def test_a_lone_continue_button_gets_the_same_care_as_submit(world, settings, dry_run, status):
    assert world("continue", dry_run=dry_run, **settings).status == status and world.site.received == []


def test_a_lone_continue_button_can_send_once(world):
    assert world("continue").status == "submitted" and len(world.site.received) == 1


def test_reading_a_job_never_presses_a_button_of_a_form(world):
    job = world("short", dry_run=True)
    assert job.status == "parked" and world.site.received == []


def test_form_sent_by_hand_is_not_sent_again(world, monkeypatch):
    pages = []
    monkeypatch.setattr(Run, "go", lambda self, original=Run.go: (pages.append(self), original(self))[1])

    def person(message):
        pages[0].page.evaluate("document.getElementById('tok').value = 'ok'")
        pages[0].page.click("button[type=submit]")
        pages[0].page.wait_for_timeout(500)
        return True
    world.help_me = person
    job = world("by-hand")
    assert job.status == "unconfirmed" and len(world.site.received) == 1


def test_one_job_at_two_addresses_is_sent_once_but_two_cities_are_two_jobs(world):
    assert world("simple").status == "submitted"
    assert world("simple?place=Bengaluru").status == "skipped" and len(world.site.received) == 1
    assert world("simple?title=Other&place=Bengaluru").status == "submitted"
    assert world("simple?title=Other&place=Bangalore,+IN").status == "skipped"
    assert world("simple?title=Other&place=Pune").status == "submitted"


def test_resume_a_moment_too_late_cannot_queue_a_job_that_is_being_sent(world):
    world("nothing")
    jobs, seen = world.jobs, world.jobs.get
    job, _ = jobs.add("https://x.example/1")
    jobs.claim()
    jobs.update(job.id, status="parked")

    def late(job_id):  # the worker starts to submit right after the person's page was read
        found = seen(job_id)
        if found.status == "parked":
            jobs.update(job_id, status="running")
            assert jobs.begin_submit(job_id)
        return found
    jobs.get = late
    jobs.get(job.id)
    with pytest.raises(ValueError, match="being submitted"):
        jobs.resume(job.id)
    assert seen(job.id).status == "submitting"
    jobs.recover()
    assert seen(job.id).status == "unconfirmed"


def test_different_jobs_have_different_keys():
    assert job_key("https://x.com/j?reference=101") != job_key("https://x.com/j?reference=102")
    assert job_key("https://x.com/#/jobs/1") != job_key("https://x.com/#/jobs/2")
    assert job_key("https://x.com/j?ref=a&utm_source=b#apply") == job_key("http://www.x.com/j/apply")


def test_polite_words_that_were_there_before_do_not_mean_success(world):
    job = world("polite")
    assert job.status == "parked" and "valid company email" in job.reason and world.site.received == []


# Wrong answers

def test_legal_questions_are_asked_and_never_given_to_the_llm(world):
    job = world("legal")
    assert job.status == "parked" and len(job.question["fields"]) == 2
    asked = [r["raw"] for r in world.servers[0].requests if r["body"]["response_format"]["json_schema"]["name"] in ("Written", "Mappings")]
    assert not any("felony" in raw or "clearance" in raw for raw in asked)
    assert answer_question(world, job, "No", "No").status == "submitted"
    assert world.site.received[0]["q0"] == "No" and world.site.received[0]["q1"] == "No"


def test_answers_the_site_chose_by_itself_are_asked_or_taken_away(world):
    job = world("chosen")
    assert job.status == "parked" and job.question["fields"][0]["label"] == "Do you hold a security clearance?"
    assert answer_question(world, job, "No").status == "submitted"
    assert world.site.received[0]["clearance"] == "No" and "news" not in world.site.received[0]


def test_the_right_city_in_the_right_country_and_the_record_says_what_was_chosen(world):
    job = world("city")
    assert job.status == "submitted" and world.site.received[0]["city"] == "New Delhi, Delhi, IND"
    assert [f["value"] for f in runs(world, job, "sent")["fields"] if f["label"] == "Location"] == ["New Delhi, Delhi, IND"]


@pytest.mark.parametrize("options, wanted, index", [
    (["C", "C++", "C#", "Java"], "C++", 1), (["C", "C++"], "C", 0), (["< 30 days", "> 30 days"], "> 30 days", 1), (["5 years"], "5+ years", None),
    (["I am not a protected veteran"], "Protected veteran", None), (["Less than 30 days", "60 days"], "30 days", None), (["Python and Java", "Java"], "java", 1),
    (["United States +1", "United States Minor Outlying Islands +1"], "United States", 0), (["Within 15 days", "15 days"], "15 days", 1),
])
def test_marks_and_little_words_change_the_meaning_of_an_option(options, wanted, index):
    assert pick_option(options, wanted) == index


def test_places():
    assert pick_place(["Hyderabad, Sindh, Pakistan", "Hyderabad, Telangana, India"], "Hyderabad, India") == 1
    assert pick_place(["Hyderabad, Sindh, Pakistan"], "Hyderabad, India") is None and pick_place(["London, ON, Canada"], "London, United Kingdom") is None


def test_changes_to_the_profile_after_a_dry_run_or_a_review_are_used(world):
    job = world("custom", dry_run=True)
    change(world, current_salary="30 LPA", phone="+91 90000 11111")
    assert world("custom").status == "submitted"
    assert world.site.received[0]["ctc"].startswith("30 LPA") and world.site.received[0]["phone"] == "+91 90000 11111" and job.id == 1


def test_a_change_after_the_review_is_shown_again_before_it_is_sent(world):
    job = world("custom", review_before_submitting=True)
    change(world, current_salary="30 LPA")
    world.jobs.approve(job.id)
    assert world.again(job).status == "review" and world.site.received == []
    world.jobs.approve(job.id)
    assert world.again(job).status == "submitted" and world.site.received[0]["ctc"].startswith("30 LPA")


def test_changed_facts_mean_new_texts(world):
    world("simple", dry_run=True)
    calls = world.servers[0].calls
    profile = load_profile(world.folder / "profile")
    profile.facts.change("F3", "Built the order service in Python and PostgreSQL for 450 stores and 3 regions.")
    save_profile(profile, world.folder / "profile")
    assert world("simple").status == "submitted" and world.servers[0].calls > calls


def test_what_the_company_did_is_not_what_the_applicant_did(world):
    lie = "I ran robots in 200 warehouses in India for nine years."

    def llm(body):
        name = body["response_format"]["json_schema"]["name"]
        if name == "Findings":
            return answer({"findings": [{"page": 1, "quote": "Northwind Robotics makes parcel robots that fit into old city warehouses."}]})
        if name == "Written":
            step = json.loads(brain(body).body["choices"][0]["message"]["content"])
            step["letter"][2] = {"text": lie, "sources": ["R1", "F3"]}
            return answer(step)
        if name == "Fixed":
            return answer({"claims": claims([("I also cut search time from 820 ms to 190 ms with Redis.", ["F4"])])})
        return brain(body)
    job = world("simple", llm=llm)
    assert job.status == "submitted" and "200" not in world.site.received[0]["cover_letter"]
    problem = runs(world, job, "check")["rewritten"][0]["problem"]
    assert "200" in problem and "nine" in problem


def test_the_second_check_sees_which_question_an_answer_belongs_to(world):
    world("custom")
    [check] = [r["raw"] for r in world.servers[0].requests if "'Doubts'" in str(r["body"]) or "Doubts" in r["raw"]]
    assert "answers the question: Why do you want to work at Northwind Robotics?" in check


# Never stuck, never leaking

def test_required_file_is_asked_for_by_its_path(world, tmp_path):
    job = world("transcript")
    assert job.status == "parked" and "full path" in job.reason
    paper = tmp_path / "my transcript.pdf"
    paper.write_text("x")
    assert answer_question(world, job, str(paper)).status == "submitted" and world.site.received[0]["transcript"] == "my transcript.pdf"


def test_list_without_the_right_option_becomes_a_question(world):
    job = world("school")
    assert job.question["fields"][0]["options"] == ["MIT", "Other"]
    assert answer_question(world, job, "Other").status == "submitted" and world.site.received[0]["school"] == "Other"


def test_a_job_about_one_time_codes_is_not_a_login_page(world):
    assert world("otp").status == "submitted"


def test_after_a_failed_check_resume_writes_again(world):
    bad = {"on": True}

    def llm(body):
        name = body["response_format"]["json_schema"]["name"]
        if name == "Fixed" and bad["on"]:
            return answer({"claims": claims([("I led 40 people at Google.", ["F3"])])})
        if name == "Written" and bad["on"]:
            step = json.loads(brain(body).body["choices"][0]["message"]["content"])
            step["letter"][1] = {"text": "I led 40 people at Google.", "sources": ["F3"]}
            return answer(step)
        return brain(body)
    job = world("simple", llm=llm)
    assert job.reason_kind == "check"
    bad["on"] = False
    world.jobs.resume(job.id)
    assert world.again(job).status == "submitted" and "Google" not in str(world.site.received)


def test_salary_shown_on_the_page_does_not_reach_the_llm(world):
    assert world("summary").status == "submitted"
    sent = "".join(r["raw"] for r in world.servers[0].requests)
    assert "Why do you want to work with us?" in sent
    assert not any(secret in sent for secret in ("12 LPA", "12,00,000", "1200000", "98765"))


def test_useless_llm_answers_park_the_job_instead_of_waiting_for_ever(world):
    job = world("simple", llm=lambda body: answer("nonsense"))
    assert job.status == "parked" and job.reason_kind == "llm" and FakeLLM


@pytest.mark.parametrize("sentence, sources, fine", [
    ("Northwind Robotics uses Kubernetes in its robots\u2014in old city warehouses.", ["R1"], True),
    ("I would like to work on the Kubernetes robots at Northwind Robotics.", ["R1"], True),
    ("I ran Kubernetes for robots in old city warehouses.", ["R1"], False),
])
def test_the_company_may_do_what_the_applicant_cannot_claim(world, sentence, sources, fine):
    def llm(body):
        name = body["response_format"]["json_schema"]["name"]
        step = json.loads(brain(body).body["choices"][0]["message"]["content"]) if name in ("Written", "Understanding") else None
        if name == "Understanding":
            step["keywords"] = [*step.get("keywords", []), "Kubernetes"]
            return answer(step)
        if name == "Findings":
            return answer({"findings": [{"page": 1, "quote": "Northwind Robotics uses Kubernetes in its robots for old city warehouses."}]})
        if name == "Written":
            step["letter"][2] = {"text": sentence, "sources": sources}
            return answer(step)
        if name == "Fixed":
            return answer({"claims": claims([("I also cut search time from 820 ms to 190 ms with Redis.", ["F4"])])})
        return brain(body)
    job = world("simple", llm=llm)
    letter = world.site.received[0]["cover_letter"]
    assert job.status == "submitted" and "\u2014" not in letter and ("Kubernetes" in letter) == fine
