import re
import time

import pytest

from trueply.privacy import Redactor, UnknownPlaceholder

ME = dict(name="José María Núñez", emails=["jose.nunez@example.com"], phones=["+91 98765 43210"],
          addresses=["Flat 4, Sai Residency, 12 Lake View Road, Pune 411001"],
          links=["https://www.linkedin.com/in/jose-nunez-4b19/", "https://github.com/jnunez-dev/", "https://nunez.dev",
                 "https://play.google.com/store/apps/details?id=dev.nunez.bus", "https://x.com/jnz"])
NAME, FIRST, LAST = "José María Núñez", "José", "Núñez"
PHONE, EMAIL = "+91 98765 43210", "jose.nunez@example.com"
SAME = None

FORMS = [
    # name: comes back in the profile's spelling when it is written as a name
    (NAME, NAME), ("JOSÉ MARÍA NÚÑEZ", NAME), ("José Núñez", NAME), ("JOSE NUNEZ", NAME), ("J O S É   N Ú Ñ E Z", NAME),
    ("Núñez, José", f"{LAST}, {FIRST}"), ("José's work", f"{FIRST}'s work"), ("Jose\u0301 leads", f"{FIRST} leads"),
    ("Jo\u200bsé", FIRST), ("[[JOSE]]", FIRST), ("\U0001d5dd\U0001d5fc\U0001d600\U0001d5f2 \U0001d5e1\U0001d602\U0001d5fb\U0001d5f2\U0001d607", NAME),
    # name inside files, links and user names: comes back untouched
    ("jose_nunez_resume.pdf", SAME), ("JoseNunezResume.pdf", SAME), ("jose_nunez", SAME), ("josenunez42", SAME), ("cv_jose.pdf", SAME),
    # email
    (EMAIL, EMAIL), (EMAIL.upper(), EMAIL), ("j o s e . n u n e z @ e x a m p l e . c o m", EMAIL),
    ("jose.nunez@college.edu", SAME), ("hello@nunez.dev", SAME), ("hr@company.com", SAME),
    # phone
    *[(p, PHONE) for p in ("+91 98765 43210", "(+91) 98765-43210", "9876543210", "098765.43210", "00919876543210",
                           "91 98765 43210", "98765\u201343210", "98765\u201143210", "98765 \u2022 43210", "9*8*7*6*5*4*3*2*1*0")],
    ("(9876543210)", f"({PHONE})"), ("2018\n98765 43210", f"2018\n{PHONE}"), ("2019 | 98765 43210", f"2019 | {PHONE}"),
    # address
    ("Flat 4, Sai Residency, 12 Lake View Road, Pune 411001", SAME), ("flat no. 4 sai residency 12 lake view rd", SAME),
    ("12 Lake View Road, Pune, Maharashtra 411001", SAME), ("Sai Residency, Lake View Rd., Pune \u2013 411 001", SAME),
    # links
    ("linkedin.com/in/jose-nunez-4b19", SAME), ("https://in.linkedin.com/in/jose-nunez-4b19/", SAME),
    ("https://github.com/jnunez-dev/toolbox/issues", SAME), ("@jnunez-dev", SAME), ("GitHub: jnunez-dev", SAME), ("@jnz", SAME),
    ("https://nunez.dev/work?a=1", SAME), ("https://blog.nunez.dev", SAME), ("josenunez.vercel.app", SAME),
    ("https://play.google.com/store/apps/details?id=dev.nunez.bus&hl=en", SAME),
]


@pytest.mark.parametrize("written, comes_back_as", FORMS)
def test_every_spelling_is_hidden_and_comes_back_right(written, comes_back_as):
    session = Redactor(**ME).session()
    hidden = session.redact(f"Before {written} after 2,400 users.")
    left = re.sub(r"\[\[\w+\]\]", "", hidden)
    assert hidden.startswith("Before ") and hidden.endswith(" after 2,400 users.")
    assert not re.search(r"jos|n[uú][nñ]ez|jnz|\U0001d5dd|9876|43210|sai|lake|college|company", left, re.I)
    assert session.restore(hidden) == f"Before {comes_back_as or written} after 2,400 users."
    assert session.redact(hidden) == hidden


def test_two_column_header_with_details_between_address_lines():
    session = Redactor(name="Marcus Bell", emails=["marcus@example.com"], phones=["+1 512-555-0178"],
                       addresses=["4402 Duval Street, Unit 2, Hyde Park, Austin, TX 78751"],
                       links=["https://www.linkedin.com/in/marcus-bell-92b1a4/", "https://codeforces.com/profile/mb_codes",
                              "https://stackoverflow.com/users/812/marcodes"]).session()
    text = ("4402 Duval Street, Unit 2 | marcus@example.com\nHyde Park" + " " * 60 + "+1 512-555-0178\nAustin, TX 78751\n"
            "www.linkedin.com/in/marcus-\nbell-92b1a4 (LinkedIn)\nCodeforces: mb_codes, Stack Overflow: marcodes")
    hidden = session.redact(text)
    assert not re.search(r"duval|hyde|78751|bell|92b1|mb_codes|marcodes|5550178", hidden, re.I)
    assert "[[EMAIL]]" in hidden and "[[PHONE]]" in hidden and session.restore(hidden) == text


@pytest.mark.parametrize("name, written", [
    ("S. Karthikeyan", "S. Karthikeyan"), ("Karthik R", "Karthik R"), ("Karthik R", "Karthik"), ("Michael J. Carter", "Michael J. Carter"),
    ("Sean O'Brien", "Sean O'Brien"), ("Anne-Marie Smith-Jones", "Anne-Marie Smith-Jones"), ("Priyanka", "Priyanka"),
    ("Priyanka Nair", "Priyanka Nair, github.com/priyanka, user priyanka"), ("\u0141ukasz \u017b\u00f3\u0142kiewski", "\u0141ukasz \u017b\u00f3\u0142kiewski"),
])
def test_name_comes_back_exactly(name, written):
    session = Redactor(name=name, links=["https://github.com/priyanka"]).session()
    assert session.restore(session.redact(f"I am {written}.")) == f"I am {written}."


@pytest.mark.parametrize("name, written", [
    ("M.Karthikeyan", "M. Karthikeyan"), ("Sean O'Brien", "Sean O\u2019Brien"), ("Anne-Marie Smith-Jones", "Anne Marie Smith Jones"),
    ("Anne-Marie Smith-Jones", "Ms. Jones"), ("Amy Lee", "A M Y  L E E"), ("Priyanka", "P R I Y A N K A"), ("Priyanka", "PRIYANKA"),
    ("Michael J. Carter", "M I C H A E L  J .  C A R T E R"), ("Michael J. Carter", "MichaelJCarter_CV.pdf"),
    ("Jose Nunez", "José Núñez"), ("\u0141ukasz \u017b\u00f3\u0142kiewski", "Lukasz Zolkiewski"), ("Rahul Sharma", "RAHUL SHARMASenior Engineer"),
])
def test_name_shapes_are_hidden(name, written):
    hidden = re.sub(r"\[\[\w+\]\]", "", Redactor(name=name).session().redact(f"{written} led support"))
    assert not re.search(r"karthi|brien|anne|marie|smith|jones|amy|a m y|priya|p r i|mich|m i c|carter|jos|n.?.ez|kasz|kiew|rahul|sharma", hidden, re.I)


@pytest.mark.parametrize("person, text", [
    (dict(name="Erin Gold"), "engineering older systems"), (dict(name="Al Li"), "all in quality"), (dict(name="Ann"), "annual planning"),
    (dict(name="Mark Will"), "you will mark benchmarks at Goodwill. If you will."), (dict(name="Dev Patel"), "senior dev wanted, a dev."),
    (dict(name="An Nguyen"), "an apple a day"),
    (dict(addresses=["San Francisco, CA"]), "Location: San Francisco, CA"),
    (dict(addresses=["Bengaluru, Karnataka, India"]), "Bengaluru, Karnataka, India, 2 weeks ago"),
    (dict(addresses=["Flat 101, Tower B, Phase 2, Hinjewadi, Pune 411057"]), "Led Phase 2 of the migration in Pune"),
    *[(dict(addresses=["4402 Duval Street, Unit 2, Austin, TX 78751"]), job) for job in (
        "Indeed, Austin, TX\n2 years, May 2022", "We have 2 openings in Austin, TX.", "Austin, TX (Hybrid, 2 days in office)")],
    (dict(name="Asha Rao"), "\U0001f469\u200d\U0001f4bb The role"),
    (dict(links=["https://www.hackerrank.com/profile/rahul_codes"]), "PROFILE. Own the user profile service."),
    (dict(links=["https://youtube.com/channel/UCabc"]), "Grew the sales channel by 20%"),
    (dict(links=["https://play.google.com/store/apps/details?id=a.b"]), "https://play.google.com/store/apps/details?id=in.other.app"),
    (dict(phones=["(512) 555-0147"]), "Jan 2019 - Dec 2022, office 512-555-0199"),
    (ME, "0.87 mAP@0.5, react@18.2.0, Node.js, github.com/acme/repo, https://acme.com/careers"),
    (ME, "10⁵ users, 99.95% uptime, 2019-2023, order 98765432101, 411002"),
    ({}, "Call Sam on 12345678 or see sam.example.com"),
])
def test_ordinary_text_is_left_alone(person, text):
    assert Redactor(**person).session().redact(text) == text


def test_other_people_get_their_own_placeholder():
    session = Redactor(**ME).session()
    assert session.redact(f"a@x.com b@x.com a@x.com {EMAIL}") == "[[OTHER_EMAIL]] [[OTHER_EMAIL_2]] [[OTHER_EMAIL]] [[EMAIL]]"
    assert session.redact("a@x.com") == "[[OTHER_EMAIL]]"


def test_models_may_change_the_capitals_but_not_invent_placeholders():
    session = Redactor(**ME).session()
    session.redact(NAME)
    assert session.restore({"a": ["[[Name]] and [[ name ]]"]}) == {"a": [f"{NAME} and {NAME}"]}
    with pytest.raises(UnknownPlaceholder):
        session.restore("[[SALARY]]")
    assert session.redact("Dear [[COMPANY]] team") == "Dear COMPANY team"


@pytest.mark.parametrize("filler", ["a", "ab ", "9 ", "- ", "\n", "a.", "9-", "[[", "a_", "411 ", "sai lake ", "a@", "x.y"])
def test_long_pages_are_quick(filler):
    started = time.monotonic()
    Redactor(**ME).session().redact(filler * (20_000 // len(filler)))
    assert time.monotonic() - started < 1
