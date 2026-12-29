"""Questions as real forms word them (collected December 2026), answered by code from the profile."""

from datetime import date

import pytest
from helpers import make_profile
from trueply.answers import Answer, Blocked, JobInfo, Missing, by_code, years_of_work
from trueply.form import Field, Option, matches, pick_option

TODAY = date(2026, 12, 29)
INDIA, US = JobInfo("Northwind", "Engineer", "Bangalore, Karnataka"), JobInfo("Acme", "Engineer", "Austin, TX, United States")


@pytest.fixture
def profile(tmp_path):
    return make_profile(tmp_path)


def field(label, kind="text", options=(), required=True, **more):
    return Field(kind=kind, label=label, selector="x", required=required, options=[Option(text=o) for o in options], **more)


YES_NO = ["Yes", "No"]


@pytest.mark.parametrize("question, job, answer", [
    (field("First Name"), INDIA, "Aarav"), (field("Last Name"), INDIA, "Mehta"), (field("Full name"), INDIA, "Aarav Mehta"),
    (field("What is your LinkedIn URL?"), INDIA, "https://linkedin.com/in/aarav-sample"), (field("Github Profile"), INDIA, "https://github.com/aarav-sample"),
    (field("Current company"), INDIA, "KiranaLoop"), (field("Current location"), INDIA, "New Delhi, India"),
    (field("Which location are you applying for?", "select", ["Bangalore, Karnataka", "Noida, Uttar Pradesh"]), INDIA, "Bangalore, Karnataka"),
    (field("What is your location?", "select", ["Afghanistan", "India"]), INDIA, "India"),
    (field("Country", "combobox", ["United States +1", "British Indian Ocean Territory +246", "India +91"]), INDIA, "India +91"),
    (field("Current CTC"), INDIA, "12 LPA (INR 12,00,000 per year)"), (field("Expected CTC", "longtext"), INDIA, "18 LPA (INR 18,00,000 per year)"),
    (field("Expected salary (LPA)", "number"), INDIA, "18"), (field("Desired salary", "number"), INDIA, "1800000"),
    (field("Notice Period"), INDIA, "60 days"), (field("Notice period in days", "number"), INDIA, "60"),
    (field("Earliest start date", "date"), INDIA, "2027-02-27"), (field("Start date", hint="text DD/MM/YYYY"), INDIA, "27/02/2027"),
    (field("Total years of experience?"), INDIA, "1.1 years"), (field("Years of experience", "select", ["0-1 years", "1-3 years", "3-5 years"]), INDIA, "1-3 years"),
    (field("This is a 5 day work from office from HSR Layout, BLR. Would that be comfortable for you?", "longtext"), INDIA, "Yes, that works for me."),
    (field("Are you legally authorized to work in India?", "radio", YES_NO), INDIA, "Yes"),
    (field("Are you authorized to work in the US?", "radio", YES_NO), US, "No"),
    (field("Are you legally authorized to work in the country where this job is?", "radio", YES_NO), US, "No"),
    (field("Will you now or in the future require sponsorship to work in the US?", "buttons", YES_NO), INDIA, "Yes"),
    (field("Do you require visa sponsorship?", "radio", YES_NO), INDIA, "No"), (field("Do you require visa sponsorship?", "radio", YES_NO), US, "Yes"),
    (field("Can you work in the US without sponsorship?", "radio", YES_NO), US, "No"),
    (field("Gender", "radio", ["Male", "Female", "Decline to self-identify"]), INDIA, "Decline to self-identify"),
    (field("Are you Hispanic/Latino?", "combobox", ["Yes", "No", "Decline To Self Identify"]), INDIA, "Decline To Self Identify"),
    (field("Veteran Status", "combobox", ["I am not a protected veteran", "I don't wish to answer"]), INDIA, "I don't wish to answer"),
    (field("How did you hear about Contoso?", "checkboxes", ["LinkedIn", "Company Website"]), INDIA, ["Company Website"]),
    (field("I agree to the Privacy Policy", "checkbox"), INDIA, "yes"), (field("University"), INDIA, "IIIT Delhi"),
])
def test_real_questions(profile, question, job, answer):
    assert by_code(question, profile, job, TODAY).value == answer


@pytest.mark.parametrize("label, kind, options", [
    ("Date of birth", "text", ()), ("How many years of experience do you have with Python?", "text", ()), ("Nationality", "text", ()),
    ("Please specify the type of sponsorship you will require, alongside any deadlines", "text", ()),
    ("If yes, what type of visa do you hold?", "text", ()), ("CGPA", "text", ()), ("Notice period", "select", ("15 days", "30 days")),
])
def test_what_the_profile_does_not_say_is_asked_and_never_guessed(profile, label, kind, options):
    with pytest.raises(Missing):
        by_code(field(label, kind, options), profile, INDIA, TODAY)
    assert by_code(field(label, kind, options, required=False), profile, INDIA, TODAY).value == ""


def test_a_permit_that_is_a_must_blocks_the_job(profile):
    with pytest.raises(Blocked):
        by_code(field("You must be authorized to work in the US", "radio", YES_NO), profile, US, TODAY)


@pytest.mark.parametrize("label", ["Why do you want to work here?", "Tell us about a project", "Please let us know if any of your family members work at Northwind"])
def test_open_or_unknown_questions_are_left_to_the_next_step(profile, label):
    assert by_code(field(label, "longtext"), profile, INDIA, TODAY) is None


def test_saved_answers_come_first_and_stay_with_their_company(profile):
    profile.save_answer("Do you have family working at our company?", "No", "Northwind")
    profile.save_answer("Years with Kafka?", "0", "Northwind")
    ask = field("Do you have family working at our company?")
    assert by_code(ask, profile, INDIA).value == "No" and by_code(ask, profile, US) is None
    assert by_code(field("years with KAFKA"), profile, US).value == "0"
    profile.save_answer("Years with Kafka?", "1", "Acme")
    assert by_code(field("Years with Kafka?"), profile, INDIA).value == "1" and len(profile.saved) == 2


def test_other_countries_and_overlapping_jobs(profile):
    bank = profile.facts
    bank.add("job", "x", title="Engineer", start="Jan 2020", end="Jan 2022")
    bank.add("job", "x", title="Engineer", start="Jan 2021", end="Jan 2023")
    bank.add("job", "x", title="Engineering Intern", start="Jan 2015", end="Jan 2019")
    assert years_of_work(profile, TODAY) == pytest.approx(4.1, abs=0.05)
    bank.add("job", "x", title="Engineer", start="some time", end="2024")
    assert years_of_work(profile, TODAY) is None


@pytest.mark.parametrize("options, wanted, index", [
    (["Yes, I am", "No, I am not"], "no", 1), (["None", "Yes"], "no", None), (["Not sure", "Yes"], "no", None), (["Yes - now", "Yes - later", "No"], "yes", None),
    (["Indiana", "India"], "India", 1), (["Male", "Female"], "Prefer not to say", None), (["30 days", "60 days"], "45 days", None),
])
def test_options_are_matched_by_meaning_and_never_by_nearness(options, wanted, index):
    assert pick_option(options, wanted) == index


def test_read_back_allows_the_sites_own_formatting_only():
    country = field("Country", "combobox", ["United States +1", "Canada +1", "India +91"])
    assert matches(country, "India +91", "+91") and not matches(country, "Canada +1", "+1") and not matches(country, "India +91", "+1")
    phone = field("Phone")
    assert matches(phone, "+91 98765 43210", "(987) 654-3210") and not matches(phone, "+91 98765 43210", "987654321")
    assert matches(field("Current location"), "New Delhi, India", "New Delhi, Delhi, IND") and not matches(field("Current location"), "New Delhi, India", "Delhi, NY, USA")
    assert not matches(field("City"), "New Delhi", "New York") and isinstance(Answer("a", "b").value, str)
