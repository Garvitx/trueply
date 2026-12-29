# LLMs and settings

Everything is in `config.yaml`. You can change the most common settings on the **Settings** page.

![The Settings page](images/settings-light.png)

## How providers are used

Providers are tried from top to bottom. When one is out of quota or not reachable, the next one takes over. If none
works, the job waits and goes on later.

| Provider | Model | Needs |
|---|---|---|
| `groq` | `openai/gpt-oss-120b` | A free key |
| `groq-small` | `openai/gpt-oss-20b` | The same key. It has its own daily quota |
| `ollama` | Chosen to fit your Mac | Ollama, installed and open |

An application needs about 6 to 20 LLM calls. In December 2026, Groq's free plan allowed 100 requests a day for each
model. Expect roughly 10 to 20 applications a day before the app moves on to Ollama. Free plans change, so check the
[current limits](https://console.groq.com/docs/rate-limits).

## Add or switch a provider

Any OpenAI-compatible server works. Add it to the list, above the ones it should replace:

```yaml
  - name: any-name
    base_url: https://api.example.com/v1
    model: model-name
    key_env: EXAMPLE_API_KEY      # the name of the key in .env, or none
    params: {temperature: 0.2}    # optional, sent to the server as it is
```

Put `EXAMPLE_API_KEY=your-key` in `.env`, then run `trueply test-llm`. It checks the connection, valid JSON and one
sample task.

Before you use a provider, read what it does with your data. Some free plans may train on it.

## Use only local models

1. Install [Ollama](https://ollama.com/download) and open it.
2. Run `bash ~/trueply/install.sh` again. It downloads a model that fits your memory:

   | Memory | Model |
   |---|---|
   | Under 16 GB | `qwen3.5:2b` |
   | 16 GB | `qwen3.5:4b` |
   | 24 to 48 GB | `qwen3.5:9b` |
   | 64 GB or more | `qwen3.5:27b` |

3. In `config.yaml`, delete the `groq` and `groq-small` entries.

Local models are slower, and small ones write less well. Expect more rewrites.

## All settings

| Setting | Default | Meaning |
|---|---|---|
| `llm.max_tokens_per_call` | 6000 | Prompt and reply together |
| `llm.retries_on_bad_output` | 2 | New tries when an LLM answers in the wrong form |
| `llm.timeout_seconds` | 300 | How long to wait for one reply |
| `llm.max_wait_seconds` | 300 | If a provider asks for a longer pause, the next one is used |
| `apply.daily_limit` | 15 | Applications sent per day, at most |
| `apply.review_before_submitting` | false | Wait for your yes before each submit |
| `apply.show_browser` | true | Show the browser window while it works |
| `apply.no_automation` | a list | Sites the app never applies on. It looks for the same job on the company's own careers page |

The web app uses port 8765. For another one, run for example `trueply web 9000`.
