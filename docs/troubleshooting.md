# Troubleshooting

Find the message you see.

## Installing and starting

| You see | Do this |
|---|---|
| `First install uv` | Install uv with the command it shows, open a new terminal window, then run the installer again |
| `command not found: trueply` | Open a new terminal window. If that does not help, run `bash ~/trueply/install.sh` again |
| `usage: apply [-a magic]` | That is another program that macOS ships. Use `trueply`, or open a new terminal window |
| `The browser could not be downloaded` | Check your internet connection or VPN, then run the installer again |
| `The browser does not start yet` | On Linux, run the command it shows, which adds the missing system packages. Then run the installer again |
| `There is no config.yaml` | Run `bash ~/trueply/install.sh`, which makes one |
| `Your local changes to the following files would be overwritten` | See [Update Trueply](using-trueply.md#update-trueply) |
| `Another program uses port 8765` | Run `trueply web 8766` |
| `zsh: no matches found` | Put the job link in quotes |

## LLMs

| You see | Do this |
|---|---|
| `No LLM is ready yet` | Read the line marked FAIL above it. Most often the key in `.env` is missing or has a typing mistake |
| `today's free quota is used up` | Nothing. The next provider takes over, or the job goes on later |
| `context window is too small` | Lower `max_tokens_per_call`, or raise the context length in Ollama's settings |
| `A text was too long for the LLM` | Raise `max_tokens_per_call` in `config.yaml` |
| Ollama fails | Start Ollama (the app on macOS, `ollama serve` on Linux), then run `bash ~/trueply/install.sh` again |

## Jobs

| You see | Do this |
|---|---|
| `No application form was found on this page` | Open the job page, press its Apply button, and give the app the link of the page with the form |
| `bans automated applications` | Find the job on the company's own careers page and use that link |
| `It may block automated visits` | Apply to this one by hand |
| `This computer has no screen` | See [Linux servers](#linux-servers) |
| `Settings say to send your own resume` | Upload the PDF on the Profile page, or choose the other option in Settings |
| `The browser window was closed` | Resume the job, and leave the window open |
| `sentences still say more than your facts do` | Add the missing fact if it is true, or resume to write it again |
| `The form does not accept an answer` | Read what the form said, correct your profile, then resume |
| `Something unexpected went wrong` | Resume once. If it happens again, open an issue |

## Linux servers

Trueply also works on a Linux computer without a screen. The browser then fills in forms unseen. Jobs that stop for a
CAPTCHA, login or one-time code have to be done by hand, because there is no window to show you.

To open the web app from your own computer, keep `trueply web` running on the server and connect with:

```bash
ssh -L 8765:127.0.0.1:8765 you@your-server
```

Then open `http://127.0.0.1:8765` in your browser. Do not open the port to the internet.

## Your resume was read wrongly

Correct the list on the Profile page, under **Facts**. If the text of your PDF cannot be selected, export it again from
the program you wrote it in.

## Open an issue

[Open an issue](https://github.com/Garvitx/trueply/issues) with the exact message, your system and its version and the name of
the site. If there is an `error.log` in the job's folder in `runs/`, it helps too.

**Remove personal details first.** Never attach `profile/`, `.env`, `apply.db` or a whole folder from `runs/`.
