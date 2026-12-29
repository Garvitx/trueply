# Troubleshooting

Find the message you see.

## Installing and starting

| You see | Do this |
|---|---|
| `First install uv` | Run `brew install uv`, then the installer again |
| `command not found: trueply` | Open a new terminal window. If that does not help, run `bash ~/trueply/install.sh` again |
| `usage: apply [-a magic]` | That is the Mac's own `apply`. Use `trueply`, or open a new terminal window |
| `The browser could not be downloaded` | Check your internet connection or VPN, then run the installer again |
| `Another program uses port 8765` | Run `trueply web 8766` |
| `zsh: no matches found` | Put the job link in quotes |

## LLMs

| You see | Do this |
|---|---|
| `No LLM is ready yet` | Read the line marked FAIL above it. Most often the key in `.env` is missing or has a typing mistake |
| `today's free quota is used up` | Nothing. The next provider takes over, or the job goes on later |
| `context window is too small` | Lower `max_tokens_per_call`, or raise the context length in Ollama's settings |
| `A text was too long for the LLM` | Raise `max_tokens_per_call` in `config.yaml` |
| Ollama fails | Open the Ollama app, then run `bash ~/trueply/install.sh` again |

## Jobs

| You see | Do this |
|---|---|
| `No application form was found on this page` | Open the job page, press its Apply button, and give the app the link of the page with the form |
| `bans automated applications` | Find the job on the company's own careers page and use that link |
| `It may block automated visits` | Apply to this one by hand |
| `The browser window was closed` | Resume the job, and leave the window open |
| `sentences still say more than your facts do` | Add the missing fact if it is true, or resume to write it again |
| `The form does not accept an answer` | Read what the form said, correct your profile, then resume |
| `Something unexpected went wrong` | Resume once. If it happens again, open an issue |

## Your resume was read wrongly

Correct the list on the Profile page, under **Facts**. If the text of your PDF cannot be selected, export it again from
the program you wrote it in.

## Open an issue

[Open an issue](https://github.com/Garvitx/trueply/issues) with the exact message, your macOS version and the name of
the site. If there is an `error.log` in the job's folder in `runs/`, it helps too.

**Remove personal details first.** Never attach `profile/`, `.env`, `apply.db` or a whole folder from `runs/`.
