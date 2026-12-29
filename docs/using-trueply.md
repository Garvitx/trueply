# Using Trueply

The web app and the terminal share one queue, so you can use both at once. Only one job runs at a time.

## Apply

**Web app:** run `trueply web`, paste one or more links, and press **Apply**. You can close the browser tab while it
works. Keep the terminal window open, because closing it stops the app. Waiting jobs go on the next time you start it.

**Terminal:**

```bash
trueply "https://jobs.example.com/backend-engineer"
```

Put the link in quotes, because the terminal gives `?` and `&` a special meaning. For many jobs, put one link on each line
of a text file. Lines that start with `#` are ignored:

```bash
trueply batch urls.txt
```

Add `--dry-run` to either command to stop before the final submit. To send a job after its dry run, apply to it again
without `--dry-run`.

## What each state means

| State | Meaning | What you do |
|---|---|---|
| Waiting | In the queue. It may be waiting for an LLM or for tomorrow's limit | Nothing |
| Working | Being prepared or filled in now | Nothing |
| Submitting | The button is being pressed | Nothing |
| Submitted | The site confirmed it, or you did | Nothing |
| Dry run done | Filled in, not sent | Look at it. Apply again to send it |
| Ready for your review | Filled in, waiting for your yes | Check it and send it |
| Needs you | Something only you can do | See below |
| Unconfirmed | Submit was pressed, but no confirmation appeared | Check, then tell the app |
| Skipped | The job is closed, or you already applied | Nothing |

## When a job needs you

You get a notification on your desktop. Open **Needs you** in the web app, or run `trueply resume 12` with the job's number.

![The Needs you page](images/needs-light.png)

- **A question.** Type or choose your answer. It is saved, so the same question is not asked again. If a form wants a
  file such as a transcript, give its full path, for example `/home/me/transcript.pdf`.
- **A CAPTCHA, login or one-time code.** Press **Open browser**, do what the site asks, then press **Resume**. The app
  never tries to get around these. Logins are remembered.
- **A sentence that says too much.** The app could not write something your facts support. Add the missing fact to your
  profile if it is true, or resume to let it write again.
- **The form does not accept an answer.** The message shows what the form said. Correct your profile, then resume.

## Unconfirmed applications

The app pressed submit, but cannot tell whether it worked. It never retries these by itself, because that could send
your application twice.

1. Check your email and the site.
2. Press **It was submitted**, or **It was not submitted, retry**.

## See what was sent

Open any job to see its timeline, the resume with its changes, the letter, every answer and screenshots of the form.
Press an ID such as `F3` to see the fact behind a sentence.

![A job page](images/job-light.png)

| ID | Source |
|---|---|
| F | A fact from your profile |
| S | One of your stories |
| R | Something found about the company, with a link |

**History** lists every job. You can search and filter it, and export it as CSV.

![The History page](images/history-light.png)

## Start over with one job

Each job keeps its files in `runs/`, in a folder with its number. If you change your facts or stories, the next run of a
job writes its texts again.

## Update Trueply

Your profile, keys, settings and jobs are kept.

```bash
git -C ~/trueply pull
```

```bash
bash ~/trueply/install.sh
```

**From version 1.0 to 1.1 only:** `config.yaml` is no longer part of the download, so that updates stop touching your
settings. If `git pull` complains about it, move your settings aside, update, and put them back:

```bash
cd ~/trueply && mv config.yaml my-config.yaml && git restore config.yaml && git pull && mv my-config.yaml config.yaml
```

Then run the installer as above.
