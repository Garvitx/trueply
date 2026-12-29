"""The one-time setup in the terminal. The questions, checks and files live in profile.py and facts.py."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .config import home, load_config
from .facts import FIELDS, Fact, FactBank, build_facts
from .llm import LLM, NoProviderWorked, PromptTooLong
from .profile import (MAX_STORIES, MIN_STORIES, STORY_IDEAS, Profile, Question, clean_answer, keep_resume, load_profile,
                      questions_for, save_profile)
from .resume import guess_answers, read_resume
from .store import Store

try:
    import readline  # noqa: F401  gives input() arrow keys, and room for long pasted lines on macOS
except ImportError:
    pass

HEADINGS = {"summary": "SUMMARY", "job": "JOBS", "project": "PROJECTS", "education": "EDUCATION", "other": "OTHER",
            "skill": "SKILLS"}


def run_setup(resume_path: str) -> int:
    path, folder = Path(resume_path).expanduser(), home() / "profile"
    config = load_config()
    resume = read_resume(path)
    profile = load_profile(folder)
    again = False
    if profile.answers and not profile.missing():
        print("Your profile is already complete.")
        if not _yes("Go through it again, with your answers already filled in?", default=False):
            return 0
        again = True
    elif profile.answers:
        print("Continuing where you stopped. Everything you already answered is kept.")
    else:
        print("This takes about 15 minutes, once. It is saved as you go, so you can stop with Ctrl-C and\n"
              "run the same command later. Everything stays on this computer, in profile/.")

    def save() -> None:
        save_profile(profile, folder)

    # Contact details come first: they have to be known before they can be hidden from the LLM.
    guesses = guess_answers(resume)
    _ask_group("Contact details", "contact", profile, guesses, again, save)
    keep_resume(path, folder)

    if not profile.facts.confirmed or again:
        if not profile.facts.facts or (again and _yes("Read the resume again? Your corrections to the facts would be lost.", default=False)):
            print("\nSorting your resume into facts ...", flush=True)
            llm = LLM(config, Store(home() / "apply.db"), profile.redactor(), say=lambda message: print(f"  {message}", flush=True))
            try:
                profile.facts = build_facts(llm, resume)
            except NoProviderWorked as error:
                print(f"\n{error}\nYour answers are saved. Run the same command again"
                      + (f" after {datetime.fromtimestamp(error.retry_at):%H:%M}." if error.retry_at else " when that is fixed."))
                return 1
            except PromptTooLong:
                print("\nYour resume is too long for one LLM call. Raise max_tokens_per_call in config.yaml, or use a shorter one.")
                return 1
            finally:
                llm.close()
            save()
        _review(profile.facts, save)
        profile.facts.confirmed = True
        save()

    _ask_group("Work and salary", "work", profile, {}, again, save,
               "Salary and work permit answers are never sent to an LLM. Code fills them in.")
    _ask_group("Personal questions on forms", "demographics", profile, {}, again, save)
    _ask_stories(profile, again, save)
    if not profile.writing_sample or (again and _yes("\nReplace your writing sample?", default=False)):
        print("\nWRITING SAMPLE\nPaste something you wrote yourself, such as an email or a post, 50 words or more. It shows the LLM\n"
              "how you sound. Put a single dot on the last line when you are done.")
        profile.writing_sample = _long_text(50)
        save()

    skills = sum(fact.kind == "skill" for fact in profile.facts.facts)
    print(f"\nDone. Your profile has {len(profile.facts.facts)} facts, {skills} of them skills, and {len(profile.stories)} stories."
          f"\nIt is in {folder}, and only your user account can read it.")
    return 0


def _ask_group(title: str, group: str, profile: Profile, guesses: dict[str, str], again: bool, save, note: str = "") -> None:
    shown = False
    asked: set[str] = set()
    while question := next((q for q in questions_for(profile.answers, group) if q.key not in asked
                            and (again or q.key not in profile.answers)), None):
        if not shown:
            print(f"\n{title.upper()}" + (f"\n{note}" if note else "") + "\nPress Enter to accept what is in [brackets].")
            shown = True
        asked.add(question.key)
        if question.key == "currency" and "country" in profile.answers and profile.answers["country"].lower() == "india":
            guesses = {**guesses, "currency": "INR"}
        if question.key == "work_countries":
            guesses = {**guesses, "work_countries": profile.answers.get("country", "")}
        profile.answers[question.key] = _ask(question, profile.answers.get(question.key) or guesses.get(question.key) or question.default)
        save()


def _ask(question: Question, default: str) -> str:
    if question.help:
        print(f"  ({question.help})")
    while True:
        optional = "" if question.required or default else " (optional)"
        raw = input(f"  {question.ask}{optional}{f' [{default}]' if default else ''}: ").strip()
        try:
            # A single dash empties an optional answer that has a default.
            return clean_answer(question, "" if raw == "-" and not question.required else raw or default)
        except ValueError as error:
            print(f"    {error}")


def _review(bank: FactBank, save) -> None:
    print("\nYOUR FACTS\nThe app may only say what is in this list, so please read it once.")
    _show(bank)
    print("\nTo change a fact, type its ID, such as F3. To remove it, type -F3. To add a detail to a job or project, type +F2.\n"
          "To add a skill, type +skill. To see the list again, type list.")
    while command := input("\nPress Enter when everything is right: ").strip():
        try:
            if command.lower() == "list":
                _show(bank)
            elif command.lower() == "+skill":
                print(f"  Added {_line(bank.add('skill', input('  Skill: ')))}")
            elif command.startswith("+"):
                parent = bank.get(command[1:].strip())
                if parent is None or parent.kind not in ("job", "project", "education", "other"):
                    raise ValueError("Details can only be added to a job, project or degree, such as +F2.")
                print(f"  Added {_line(bank.add('detail', input('  Detail: '), parent=parent.id))}")
            elif command.startswith("-"):
                bank.remove(command[1:].strip())
                print("  Removed.")
            else:
                fact = bank.get(command)
                if fact is None:
                    raise ValueError(f"There is no fact {command}.")
                print(f"  Now: {fact.text}")
                if fact.title:
                    new = {name: input(f"  {name.capitalize()} [{getattr(fact, name) or 'none'}]: ").strip() for name in FIELDS}
                    bank.change(fact.id, **{name: "" if value == "-" else value for name, value in new.items() if value})
                elif text := input("  New text: ").strip():
                    bank.change(fact.id, text)
                print(f"  {_line(bank.get(command))}")
        except ValueError as error:
            print(f"  {error}")
        save()


def _show(bank: FactBank) -> None:
    for kind, heading in HEADINGS.items():
        facts = [fact for fact in bank.facts if fact.kind == kind]
        if not facts:
            continue
        print(f"\n{heading}")
        if kind == "skill":
            print("  " + ", ".join(_line(fact) for fact in facts))
            continue
        for fact in facts:
            print(f"  {_line(fact)}")
            for child in bank.children(fact.id):
                print(f"      {_line(child)}")


def _line(fact: Fact) -> str:
    return f"{fact.id} {fact.text}"


def _ask_stories(profile: Profile, again: bool, save) -> None:
    texts = [story.text for story in profile.stories]
    if len(texts) >= MIN_STORIES and not (again and _yes("\nWrite new stories?", default=False)):
        return
    if again and len(texts) >= MIN_STORIES:
        texts = []
    print(f"\nSTORIES\nTell {MIN_STORIES} to {MAX_STORIES} short true stories about your work, 3 or 4 sentences each, the way you would tell a\n"
          "friend. They are used for questions such as 'Tell us about a challenge'. Put a single dot on the last line of each.")
    while len(texts) < MAX_STORIES:
        if len(texts) >= MIN_STORIES and not _yes(f"\nYou have {len(texts)}. Add another?", default=False):
            break
        print(f"\nStory {len(texts) + 1}. Idea: {STORY_IDEAS[len(texts)]}")
        texts.append(_long_text(15))
        profile.set_stories(texts)
        save()


def _long_text(least: int) -> str:
    while True:
        lines: list[str] = []
        while (line := input("  > ")).strip() != ".":
            lines.append(line.rstrip())
        text = "\n".join(lines).strip()
        if len(text.split()) >= least:
            return text
        print(f"    That is {len(text.split())} words. Please write at least {least}. Start again:")


def _yes(question: str, default: bool) -> bool:
    answer = input(f"{question} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return answer.startswith("y") if answer else default
