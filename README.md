# Trueply

**Give it a job link. It tailors your resume, or sends your own, writes the answers, fills in the form and submits it.
It says only what your profile can prove.**

Trueply runs on your own computer, macOS or Linux, with free LLMs. It has a web app and terminal commands. There is no account and no
subscription.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/home-dark.png">
  <img alt="The home page: a box for job links, and the latest jobs with their state" src="docs/images/home-light.png">
</picture>

## Why it is different

- **It does not make things up.** Every sentence it writes is tied to a fact from your resume, one of your stories, or
  a page about the company. Two checks look for anything more, and a sentence that fails is rewritten or held back.
- **It asks instead of guessing.** Work permits, salary, legal questions and years with a skill come from you. You
  answer each question once.
- **It is built never to apply twice.** If it is unsure whether an application went through, it stops and asks you.
- **It keeps your details private.** Name, contact details and links are replaced before an LLM sees the text. Salary,
  work permit and personal answers are never sent to an LLM.

## Start in 5 steps

You need macOS or Linux, Git and [uv](https://docs.astral.sh/uv/getting-started/installation/).

1. Download and install:

   ```bash
   git clone https://github.com/Garvitx/trueply.git ~/trueply
   ```

   ```bash
   bash ~/trueply/install.sh
   ```

2. Get a free key at [console.groq.com/keys](https://console.groq.com/keys). Put it in `~/trueply/.env`, after
   `GROQ_API_KEY=`.
3. Open a **new** terminal window and check that the LLM works. One PASS is enough:

   ```bash
   trueply test-llm
   ```

4. Open the web app and fill in the Profile page. This is needed only once:

   ```bash
   trueply web
   ```

5. In Settings, turn on **Review before submitting** for your first few jobs. Then paste a job link and press Apply.

Step by step, with pictures: [Getting started](docs/getting-started.md).

## Every day

| Command | What it does |
|---|---|
| `trueply web` | Everything in your browser: apply, answer questions, see what was sent |
| `trueply <url>` | Apply to one job. Put the link in quotes if it contains `?` or `&` |
| `trueply <url> --dry-run` | Do everything except the final submit |
| `trueply batch urls.txt` | Many jobs, one link on each line |
| `trueply resume 12` | Continue job 12, which needed you |
| `trueply status` | All applications |

## Guides

| Guide | Read it to |
|---|---|
| [Getting started](docs/getting-started.md) | Install it, build your profile, and send your first application |
| [Using Trueply](docs/using-trueply.md) | Learn each page, each state, and what to do when a job needs you |
| [LLMs and settings](docs/llms-and-settings.md) | Send your own resume, switch the LLM, use only local models, change limits |
| [Privacy and safety](docs/privacy-and-safety.md) | See exactly what leaves your computer, and what the app refuses to do |
| [Troubleshooting](docs/troubleshooting.md) | Fix a problem by its message |
| [How it works](docs/how-it-works.md) | Understand or change the code |

## Before you rely on it

- **You are responsible for what is sent in your name.** Read the forms before you trust the app to submit alone.
- **It is new.** The full flow, including submitting, is tested on mock forms. On real sites, dry runs filled every
  required field of six forms: two each on Greenhouse, Lever and Ashby. Those tests ran on Linux. It has not been
  tried on a real Mac yet.
- **Other forms may work, but expect more stops.** Forms that need an account, such as many Workday ones, wait for you
  to log in.
- **Some sites ban automated applications.** The app does not apply on the sites listed in `config.yaml`. The list may
  be incomplete, so check a site's terms yourself.

Found a problem? [Open an issue](https://github.com/Garvitx/trueply/issues), without personal details.
Want to help? See [CONTRIBUTING.md](CONTRIBUTING.md). Licence: [MIT](LICENSE).
