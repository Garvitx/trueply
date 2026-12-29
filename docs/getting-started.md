# Getting started

Plan about half an hour. Most of it is writing your stories, and you do that only once.

## 1. Install

You need:

- macOS or Linux
- [uv](https://docs.astral.sh/uv/getting-started/installation/), which brings the right Python

| System | Install uv |
|---|---|
| macOS, with [Homebrew](https://brew.sh) | `brew install uv` |
| Linux | `curl -LsSf https://astral.sh/uv/install.sh \| sh`, then open a new terminal window |

Open a terminal and run these two commands:

```bash
git clone https://github.com/Garvitx/trueply.git ~/trueply
```

```bash
bash ~/trueply/install.sh
```

No Git? On the GitHub page, choose **Code**, then **Download ZIP**. Unzip it where it can stay, and run
`bash install.sh` in that folder.

The installer:

- installs the `trueply` command and its own copy of the Chromium browser
- adds one line to the startup file of your shell, such as `~/.zshrc` or `~/.bashrc`, so that the terminal finds the command
- creates `config.yaml` for your settings and `.env` for your keys
- picks a local model that fits your computer's memory, if you use Ollama

It is safe to run again. If you move the folder later, run it again there.

**On Linux**, the browser may need system packages. If so, the installer shows the command that adds them. It needs your
administrator password. For notifications, install `notify-send` (package `libnotify-bin` on Debian and Ubuntu). Without
it, everything still shows in the terminal and the web app. No screen? See
[Linux servers](troubleshooting.md#linux-servers).

## 2. Add a free LLM

1. Create a key at [console.groq.com/keys](https://console.groq.com/keys). The free plan needs no payment.
2. Open the file `~/trueply/.env` in a text editor: `open -e ~/trueply/.env` on macOS, `nano ~/trueply/.env` on Linux. Paste the key after `GROQ_API_KEY=` and save.
3. Open a **new** terminal window and run `trueply test-llm`.

You need at least one `PASS`. A `FAIL` for `ollama` is normal if you did not install it.

Prefer to keep everything on your computer? See [Use only local models](llms-and-settings.md#use-only-local-models).

## 3. Build your profile

Run `trueply web` and open **Profile**. The app may only say what is in here.

![The Profile page](images/profile-light.png)

| Part | What to do |
|---|---|
| Resume | Upload a PDF whose text you can select. A scan does not work |
| Contact details | Used to fill in forms. They are hidden from LLMs |
| Facts | Everything the app read in your resume. **Read this list with care and fix mistakes.** Add true things that your resume leaves out |
| Work and salary | Where you may work, notice period, salary. Never sent to an LLM |
| Personal questions | Gender, ethnicity and so on. The default is "prefer not to say" |
| Stories | 3 to 5 short true stories, the way you would tell a friend. They make answers sound like you |
| Writing sample | 50 words or more that you wrote yourself |

You can do the same in the terminal with `trueply setup resume.pdf`.

By default the app makes a new resume for each job. To send your own PDF instead, see
[Which resume is sent](llms-and-settings.md#which-resume-is-sent).

## 4. Try it without sending anything

1. On **Home**, paste a link to a job.
2. Turn on **Dry run**, then press **Apply**.
3. A browser window opens and fills in the form. Let it work.
4. Open the job from the list. Check the resume, the answers and the screenshot of the form.

A dry run never presses the final submit button. It does attach your resume, and some sites upload a file as soon as it
is attached.

## 5. Send your first application

1. In **Settings**, turn on **Review before submitting** and save.
2. Paste the link again without Dry run, and press **Apply**.
3. When the form is ready, the job appears under **Needs you**. Look it over, then send it.

When you trust it, turn the review off. The app then submits by itself, up to 15 applications a day. You can change
that number in Settings.

Next: [Using Trueply](using-trueply.md)
