# Privacy and safety

## What leaves your computer

| Goes to | What |
|---|---|
| The employer's form | What the form asks for, the resume made for the job or [your own PDF](llms-and-settings.md#which-resume-is-sent), and the letter if there is a place for it |
| The LLMs in `config.yaml` | The job text, your facts, stories and writing sample, with the details below replaced |
| Nobody else | There is no server of ours, no account and no tracking |

The app also visits the job page and the company's own site to read them, as a browser does. Job boards may upload your
resume as soon as it is attached, even in a dry run.

## What an LLM sees

**Replaced with placeholders:** your name, email, phone, address and links. The real values are put back on your computer.

**Never sent:** salary, work permit answers and personal answers such as gender or ethnicity. Code fills these in from
your profile.

**Still visible:** your employers, schools, projects and dates. An LLM cannot tailor a resume without them, and someone
who knows you could recognise you. If that matters to you,
[use only local models](llms-and-settings.md#use-only-local-models).

## Where your data is

All of it is in the Trueply folder:

| Place | What |
|---|---|
| `profile/` | Your resume, answers, facts, and the browser profile with its logins |
| `runs/` | Everything made for each job, with screenshots |
| `apply.db` | The list of jobs, and saved LLM replies |
| `.env` | Your keys |

These are left out of Git, so they are not published if you share your copy with Git. Do not send the folder to anyone.
To delete all your data, delete these four.

## What the app will not do

- **Invent.** Each sentence needs a source. Code checks numbers, names and skills, and a separate LLM call checks the
  meaning. This catches a lot, but it is not perfect, so read what is sent. If you send your own PDF, it goes out
  unchanged and unchecked.
- **Guess a legal or factual answer.** It stops and asks you.
- **Get around a CAPTCHA, login or one-time code.** It stops and asks you.
- **Send twice on its own.** It records "submitting" before it presses the button. If anything goes wrong after that,
  the job becomes "Unconfirmed" and waits for you.
- **Follow orders hidden in a job page.** Text on job pages is treated as data.
- **Apply on sites that ban it.** The sites in `no_automation` are never used. The list may be incomplete.

## The web app

It listens only on your own computer (127.0.0.1). Other websites that are open in your browser cannot start applications,
and API keys are never shown. Anyone who can use your account on the computer can use the app.

## Report a security problem

Please do not describe it in a public issue. Use **Security**, then **Report a vulnerability** on the GitHub page, if
it is available. Otherwise open an issue that only asks for a private contact.
