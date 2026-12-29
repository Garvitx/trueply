"""The real command, in its own process, with only config.yaml and .env changing."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from fake_llm import FakeLLM, answer, daily_limit, error

GOOD_BULLETS = {"bullets": [
    {"fact_id": "F2", "text": "Handles about 40 support tickets a week"},
    {"fact_id": "F4", "text": "Built a Python script that sorts tickets"},
    {"fact_id": "F5", "text": "Works daily with Python, SQL and Zendesk"}]}


def good_model(body):
    """Answers all of the test-llm questions correctly."""
    text = json.dumps(body["messages"])
    if "Add 17 and 25" in text:
        return answer({"total": 42, "word": "ready"})
    if "reference code" in text:
        return answer({"code": "MANGO-7391"})._replace(body={
            "choices": [{"finish_reason": "stop", "message": {"content": '{"code": "MANGO-7391"}'}}],
            "usage": {"prompt_tokens": len(text) // 5}})
    return answer(GOOD_BULLETS)


def liar(*bullets):
    """Good at JSON, but its last resume bullets are wrong."""
    def reply(body):
        step = good_model(body)
        if step.body == answer(GOOD_BULLETS).body:
            return answer({"bullets": [*GOOD_BULLETS["bullets"][:2], *bullets]})
        return step
    return reply


def bullet(fact_id, text):
    return {"fact_id": fact_id, "text": text}


@pytest.fixture
def apply(tmp_path):
    def run(*args):
        env = {**os.environ, "TRUEPLY_HOME": str(tmp_path)}
        done = subprocess.run([Path(sys.executable).parent / "apply", *args], env=env, capture_output=True, text=True, timeout=60)
        assert "Traceback" not in done.stdout + done.stderr
        return done
    run.home = tmp_path
    return run


def configure(home, *servers, env=""):
    (home / "config.yaml").write_text("providers:\n" + "".join(
        f"  - {{name: {name}, base_url: '{s.url}', model: fake-model, key_env: {key}}}\n" for name, s, key in servers))
    (home / ".env").write_text(env)


def test_pass_and_fail_are_shown_for_each_provider(apply):
    with FakeLLM(good_model) as good, FakeLLM([daily_limit()]) as used_up, FakeLLM(liar(bullet("F5", "Expert in Kubernetes"))) as lies:
        configure(apply.home, ("good", good, "none"), ("empty", used_up, "none"), ("liar", lies, "none"))
        done = apply("test-llm")
    result = done.stdout.split("Result")[1]
    assert "PASS  good" in result and "FAIL  empty" in result and "FAIL  liar" in result
    assert "today's free quota is used up" in done.stdout and "No fact mentions Kubernetes" in done.stdout
    assert done.returncode == 0
    for check in ("connection", "valid JSON", "sample tailoring", "full-size page"):
        assert re.search(rf"ok +{check}", done.stdout)


@pytest.mark.parametrize("model, words", [
    (liar(), "exactly 3 bullets"), (liar(bullet("F9", "Led a team")), "F9 is not one of the facts"),
    (liar(bullet("F5", "9 years of Python")), "9 is not in fact F5"),
    ([answer({"total": 41, "word": "ready"})], "total must be 42"),
])
def test_wrong_answers_fail(apply, model, words):
    with FakeLLM(model) as server:
        configure(apply.home, ("m", server, "none"))
        done = apply("test-llm")
    assert done.returncode == 1 and words in done.stdout


def test_connection_problems_are_explained(apply):
    with FakeLLM(good_model, models=["other"]) as server:
        configure(apply.home, ("m", server, "none"))
        assert "no model called fake-model. It has: other" in apply("test-llm").stdout
    done = apply("test-llm")  # the server is gone now
    assert done.returncode == 1 and "Nothing answers at" in done.stdout


def test_reason_for_a_blocked_network_is_shown(apply):
    with FakeLLM(good_model) as server:
        server.models_reply = error(403, "Access denied. Please check your network settings.")
        configure(apply.home, ("m", server, "K"), env="K=abc\n")
        assert "Please check your network settings" in apply("test-llm").stdout


def test_model_that_thinks_too_long_is_not_blamed_on_the_context_window(apply):
    def thinker(body):
        return answer("", finish="length") if "reference code" in str(body["messages"]) else good_model(body)
    with FakeLLM(thinker) as server:
        configure(apply.home, ("m", server, "none"))
        line = next(x for x in apply("test-llm").stdout.splitlines() if "FAIL  full-size page" in x)
    assert "reasoning_effort" in line and "context window" not in line


def test_damaged_database_has_no_stack_trace(apply):
    with FakeLLM(good_model) as server:
        configure(apply.home, ("m", server, "none"))
        (apply.home / "apply.db").write_text("not a database " * 100)
        done = apply("test-llm")
    assert done.returncode == 1 and "apply.db cannot be used" in done.stderr


def test_key_in_curly_quotes_has_no_stack_trace(apply):
    with FakeLLM(good_model) as server:
        configure(apply.home, ("m", server, "K"), env="K=\u201cabc\u201d\n")
        assert "curly quote" in apply("test-llm").stdout


def test_page_cut_without_an_error_is_found(apply):
    def cuts(body):
        step = good_model(body)
        if "MANGO" in str(step.body):
            step.body["usage"]["prompt_tokens"] = 2048
        return step
    with FakeLLM(cuts) as server:
        configure(apply.home, ("m", server, "none"))
        assert "Only 2048 of about" in apply("test-llm").stdout


def test_switching_provider_needs_only_config_and_env(apply):
    with FakeLLM(good_model) as old, FakeLLM(good_model) as new:
        configure(apply.home, ("old", old, "OLD_KEY"), env="OLD_KEY=aaa-111\n")
        assert "PASS  old" in apply("test-llm").stdout
        seen = old.calls
        configure(apply.home, ("new", new, "NEW_KEY"), env="NEW_KEY=bbb-222\n")
        done = apply("test-llm")
        assert "PASS  new" in done.stdout and old.calls == seen
        assert {r["headers"]["Authorization"] for r in new.requests} == {"Bearer bbb-222"}
        assert "bbb-222" not in done.stdout + done.stderr


def test_sample_person_is_hidden_from_the_llm(apply):
    with FakeLLM(good_model) as server:
        configure(apply.home, ("good", server, "none"))
        apply("test-llm")
        sent = "".join(r["raw"] for r in server.requests)
    assert "[[NAME]]" in sent and "Asha" not in sent and "98765" not in sent


def test_no_provider_ready_is_a_failure(apply):
    with FakeLLM([error(401, "Invalid API Key")]) as server:
        configure(apply.home, ("bad", server, "K"), env="K=zzz\n")
        done = apply("test-llm")
    assert done.returncode == 1 and "No LLM is ready yet" in done.stdout


def test_small_context_window_is_found(apply):
    def small(body):
        size = len(json.dumps(body["messages"])) // 5
        return error(400, f"request ({size} tokens) exceeds the available context size (4096 tokens)") if size > 4096 else good_model(body)
    with FakeLLM(small) as server:
        configure(apply.home, ("small", server, "none"))
        assert "Its context window is too small" in apply("test-llm").stdout


def test_config_mistakes_have_no_stack_trace(apply):
    (apply.home / "config.yaml").write_text("providers: [")
    done = apply("test-llm")
    assert done.returncode == 1 and "not valid YAML" in done.stderr


@pytest.mark.parametrize("args, code", [([], 0), (["status"], 0), (["https://example.com/job"], 1), (["resume", "9"], 1), (["batch", "nothing.txt"], 1), (["dance"], 2)])
def test_other_commands(apply, args, code):
    assert apply(*args).returncode == code


def test_help_after_a_command_only_shows_help(capsys):
    from trueply.cli import run
    assert run(["web", "--help"]) == 0 and "trueply batch" in capsys.readouterr().out
