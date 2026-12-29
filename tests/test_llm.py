"""The LLM layer against a fake server that rate limits, breaks and lies."""

import json
import re
import sqlite3
from pathlib import Path

import pytest
from fake_llm import FakeLLM, Step, answer, daily_limit, error, rate_limit
from pydantic import BaseModel, Field

from trueply.config import Config
from trueply.llm import LLM, NoProviderWorked, PromptTooLong, estimate_tokens, strict_schema
from trueply.privacy import Redactor
from trueply.store import Store

KEY = "sk-secret-123456"
ME = Redactor(name="Asha Rao", emails=["asha.rao@example.com"], phones=["+91 98765 43210"],
              addresses=["12 Lake View Road"], links=["https://www.linkedin.com/in/asharao42/"])


class Word(BaseModel):
    word: str


class Clock:
    """Time that only moves when the code sleeps."""

    def __init__(self):
        self.time, self.sleeps = 1_800_000_000.0, []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.time += seconds


@pytest.fixture
def world(tmp_path):
    """make(server, ...) builds an LLM whose providers are those servers, in that order."""
    clock, said, servers = Clock(), [], []

    def make(*steps_or_servers, redactor=ME, keys=None, llm=None, second={}, **provider):
        for item in steps_or_servers:
            servers.append(item if isinstance(item, (FakeLLM, str)) else FakeLLM(item))
        now = servers[-len(steps_or_servers):]
        providers = [{"name": f"p{i}", "base_url": s if isinstance(s, str) else s.url, "model": "fake-model",
                      "key_env": "KEY", **provider, **(second if i == 2 else {})} for i, s in enumerate(now, 1)]
        client = LLM(Config(providers=providers, llm=llm or {}), Store(tmp_path / "apply.db", now=lambda: clock.time),
                     redactor, keys=lambda: {"KEY": KEY} if keys is None else keys, say=said.append,
                     sleep=clock.sleep, now=lambda: clock.time)
        client.servers, client.clock, client.said, client.db = now, clock, said, tmp_path / "apply.db"
        return client

    yield make
    for server in servers:
        if isinstance(server, FakeLLM):
            server.close()


def ask(llm, text="Say hi.", **options):
    return llm.ask("task", "Be brief.", text, options.pop("schema", Word), **options)


# Good replies, cache and counting

def test_answer_is_validated_and_cached(world):
    llm = world([answer({"word": "hi"})])
    first, second = ask(llm, job_id="j1"), ask(llm, job_id="j1")
    assert (first.value.word, first.cached, second.value.word, second.cached) == ("hi", False, "hi", True)
    assert llm.servers[0].calls == 1
    assert llm.store.calls_for_job("j1") == 1 and llm.store.calls_today() == {"p1": 1}


def test_a_different_prompt_or_model_is_not_served_from_cache(world):
    llm = world([answer({"word": "hi"})])
    ask(llm), ask(llm, "Say hello.")
    assert not ask(world(llm.servers[0], model="other-model")).cached
    assert not ask(world(llm.servers[0], params={"temperature": 1})).cached
    assert llm.servers[0].calls == 4


def test_answer_from_the_backup_is_reused_when_the_first_provider_returns(world):
    llm = world([daily_limit(), answer({"word": "again"})], [answer({"word": "hi"})])
    ask(llm)
    llm.clock.time += 900
    assert ask(llm).cached and llm.servers[0].calls == 1


def test_each_provider_gets_its_own_model_key_and_params(world):
    llm = world([daily_limit()], [answer({"word": "hi"})], params={"reasoning_effort": "low"}, keys={"KEY": KEY, "B": "b-key"},
                second={"model": "model-b", "key_env": "B", "params": {"temperature": 0.5}})
    ask(llm)
    request = llm.servers[1].requests[0]
    assert request["path"] == "/v1/chat/completions" and request["headers"]["Authorization"] == "Bearer b-key"
    assert request["body"]["model"] == "model-b" and request["body"]["temperature"] == 0.5
    assert "reasoning_effort" not in request["body"] and KEY not in str(request)


def test_cached_answer_that_fails_a_new_check_is_asked_again(world):
    llm = world([answer({"word": "old"}), answer({"word": "new"})])
    ask(llm)

    def check(value):
        if value.word == "old":
            raise ValueError("no")
    assert ask(llm, check=check).value.word == "new"


@pytest.mark.parametrize("content", [
    '```json\n{"word": "hi"}\n```', '<think>Is {this} it?</think>{"word": "hi"}', 'Sure! {"word": "hi"} Done.',
])
def test_json_is_found_inside_chatter(world, content):
    assert ask(world([answer(content)])).value.word == "hi"


# Rate limits

@pytest.mark.parametrize("step, seconds", [
    (rate_limit(7), 7),
    (error(429, "Slow down. Please try again in 1m2.5s."), 62.5),
    (error(429, "Slow down.", {"Retry-After": "Fri, 15 Jan 2027 08:00:30 GMT"}), 30),
    (error(429, "x", {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1800000045000"}), 45),
])
def test_waits_as_long_as_the_response_says(world, step, seconds):
    llm = world([step, answer({"word": "hi"})], [answer({"word": "wrong provider"})])
    assert ask(llm).value.word == "hi"
    assert llm.clock.sleeps == [pytest.approx(seconds + 0.5)]
    assert llm.servers[1].calls == 0


def test_rate_limited_calls_do_not_count_as_used(world):
    llm = world([rate_limit(1), rate_limit(1), answer({"word": "hi"})])
    ask(llm, job_id="j1"), ask(llm, "another", job_id="j2")
    assert llm.store.calls_for_job("j1") == 1 and llm.store.calls_today() == {"p1": 2}
    llm.clock.time += 2 * 86400
    assert llm.store.calls_today() == {}


def test_rate_limit_with_no_wait_time_still_pauses(world):
    llm = world([error(429, "Too Many Requests"), answer({"word": "hi"})])
    ask(llm)
    assert llm.clock.sleeps[0] >= 5


def test_very_long_wait_uses_next_provider_and_remembers(world):
    llm = world([rate_limit(1200)], [answer({"word": "hi"})])
    assert ask(llm).provider == "p2" and llm.clock.sleeps == []
    alone = world([rate_limit(1200)])
    with pytest.raises(NoProviderWorked) as caught:
        ask(alone, "again")
    assert caught.value.retry_at == alone.clock.time + 1200


def test_no_credit_left_is_not_waited_for(world):
    llm = world([error(429, "You exceeded your current quota", type="insufficient_quota")], [answer({"word": "hi"})])
    assert ask(llm).provider == "p2" and llm.clock.sleeps == []


def test_rate_limit_without_end_moves_on(world):
    llm = world([rate_limit(5)], [answer({"word": "hi"})])
    assert ask(llm).provider == "p2"
    assert len(llm.clock.sleeps) == 5


def test_daily_quota_uses_next_provider_at_once_even_if_the_wait_is_short(world):
    llm = world([daily_limit()], [answer({"word": "hi"})])
    assert ask(llm).provider == "p2"
    assert llm.clock.sleeps == []


def test_used_up_provider_is_skipped_until_its_quota_returns(world):
    first = FakeLLM([daily_limit(), answer({"word": "back"})])
    second = FakeLLM([answer({"word": "hi"})])
    ask(world(first, second), "one")
    llm = world(first, second)  # a new process, same database
    assert ask(llm, "two").provider == "p2" and first.calls == 1
    llm.clock.time += 900
    assert ask(llm, "three").provider == "p1"


def test_new_key_is_tried_even_if_the_old_one_ran_out(world):
    first = FakeLLM([daily_limit(), answer({"word": "hi"})])
    with pytest.raises(NoProviderWorked):
        ask(world(first))
    assert ask(world(first, keys={"KEY": "another"})).value.word == "hi"


def test_all_used_up_says_when_to_resume(world):
    llm = world([daily_limit()], [error(429, "requests per day", {"retry-after": "60"})])
    for _ in range(2):  # the second time, both are already known to be used up
        with pytest.raises(NoProviderWorked) as caught:
            ask(llm)
        assert caught.value.retry_at == llm.clock.time + 60
        assert "p1: today's free quota is used up" in str(caught.value)
    assert [s.calls for s in llm.servers] == [1, 1]


# Servers in trouble

@pytest.mark.parametrize("step", [
    error(500, "boom"), Step(502, "<html>Bad gateway</html>"), error(503, "over capacity"), Step(200, "not json"),
    Step(200, {"error": {"code": 502, "message": "upstream failed"}}),
])
def test_server_trouble_is_retried_then_next_provider(world, step):
    llm = world([step], [answer({"word": "hi"})])
    assert ask(llm).provider == "p2"
    assert llm.servers[0].calls == 3


@pytest.mark.parametrize("body", [
    {"choices": [None]}, {"choices": {"a": 1}}, {"choices": [{"message": "hi"}]}, {"choices": [{"message": {"content": 5}}]},
    {"choices": [{"message": {"content": [{"text": {}}]}}]}, {"choices": [{"message": {"content": "{}"}}], "usage": [1]}, [1],
])
def test_strange_replies_use_the_next_provider(world, body):
    assert ask(world([Step(200, body)], [answer({"word": "hi"})])).provider == "p2"


def test_reply_that_cannot_be_unpacked_uses_the_next_provider(world):
    assert ask(world([Step(200, "x", {"Content-Encoding": "gzip"})], [answer({"word": "hi"})])).provider == "p2"


def test_a_short_outage_is_survived(world):
    assert ask(world([error(503, "Loading model"), answer({"word": "hi"})])).provider == "p1"


def test_server_that_is_not_running(world):
    llm = world("http://127.0.0.1:9/v1", [answer({"word": "hi"})])
    assert ask(llm).provider == "p2"
    assert any("Start that app" in line for line in llm.said)


def test_resume_time_ignores_a_local_server_that_is_off(world):
    llm = world([daily_limit()], "http://127.0.0.1:9/v1")
    for _ in range(2):
        with pytest.raises(NoProviderWorked) as caught:
            ask(llm)
        assert caught.value.retry_at == pytest.approx(llm.clock.time + 842)


def test_server_that_never_answers(world):
    llm = world([answer({"word": "late"})._replace(delay=0.6)], [answer({"word": "hi"})], llm={"timeout_seconds": 0.2})
    assert ask(llm).provider == "p2"
    assert llm.servers[0].calls == 1  # one long wait is enough


@pytest.mark.parametrize("step, words", [
    (error(401, f"Invalid API Key {KEY}", code="invalid_api_key"), "the key was refused"),
    (error(403, "Access denied. Please check your network settings."), "network settings"),
    (error(404, "model 'fake-model' not found"), "no model called fake-model"),
    (error(400, "The model `x` has been decommissioned", code="model_decommissioned"), "no model called"),
    (error(413, "Request too large on tokens per minute (TPM): Limit 8000", {"retry-after": "23"}), "Raise the model's context"),
    (error(400, "request (6061 tokens) exceeds the available context size (4096 tokens), try increasing it"), "Raise the model's context"),
    (error(400, "Invalid value for reasoning_effort"), "reasoning_effort"),
])
def test_problems_that_waiting_cannot_fix_move_on_at_once(world, step, words):
    llm = world([step], [answer({"word": "hi"})])
    assert ask(llm).provider == "p2"
    assert llm.servers[0].calls == 1 and llm.clock.sleeps == []
    assert words in llm.said[0]
    assert KEY not in "".join(llm.said)


def test_reason_for_a_404_is_passed_on(world):
    llm = world([error(404, "No endpoints found matching your data policy")], [answer({"word": "hi"})])
    ask(llm)
    assert "data policy" in llm.said[0]


@pytest.mark.parametrize("key", ["\u201cgsk_abc\u201d", "gsk\nabc"])
def test_key_with_a_wrong_character_is_explained(world, key):
    llm = world([answer({"word": "hi"})], [answer({"word": "hi"})], keys={"KEY": key, "B": "ok"}, second={"key_env": "B"})
    assert ask(llm).provider == "p2" and "Paste it again" in llm.said[0]


def test_missing_key_is_named_and_next_provider_used(world):
    with FakeLLM([answer({"word": "hi"})]) as server:
        with pytest.raises(NoProviderWorked, match="KEY is missing. Add it to .env"):
            ask(world(server, keys={}))
        assert server.calls == 0


# Bad output

def test_broken_json_is_sent_back_with_the_error(world):
    llm = world([answer('{"word": '), answer({"wrong": 1}), answer({"word": "hi"})])
    assert ask(llm).value.word == "hi"
    second, third = (r["body"]["messages"] for r in llm.servers[0].requests[1:])
    assert second[-2] == {"role": "assistant", "content": '{"word": '} and "not valid JSON" in second[-1]["content"]
    assert "word: Field required" in third[-1]["content"]


def test_gives_up_on_bad_output_after_two_retries(world):
    llm = world([answer("nonsense")], [answer({"word": "hi"})])
    assert ask(llm).provider == "p2"
    assert llm.servers[0].calls == 3


@pytest.mark.parametrize("finish", ["stop", "length"])
def test_retry_leaves_room_for_a_whole_new_reply(world, finish):
    llm = world([answer({"wrong": "x" * 4000}, finish=finish), answer({"word": "hi"})])
    ask(llm, "word " * 2600)
    first, second = (r["body"] for r in llm.servers[0].requests)
    assert second["max_tokens"] > 1100 and "rejected" in second["messages"][-1]["content"]


def test_error_points_at_the_broken_spot_and_not_at_a_piece(world):
    broken = 'Here you go:\n```json\n{"items": [{"word": "inner"}], "word": "the "best" one"}\n```'
    llm = world([answer(broken), answer({"word": "hi"})])
    assert ask(llm).value.word == "hi"
    assert "not valid JSON: Expecting ',' delimiter" in llm.servers[0].requests[1]["body"]["messages"][-1]["content"]


def test_number_of_retries_comes_from_config(world):
    llm = world([answer("nonsense")], [answer({"word": "hi"})], llm={"retries_on_bad_output": 0})
    ask(llm)
    assert llm.servers[0].calls == 1


@pytest.mark.parametrize("content, finish", [
    ('Maybe {"word": "draft"}? </think> {"word": "final"}', "stop"),
    ('<think>Maybe {"word": "draft"}', "length"), ('Here you go: {"items": [{"word": "draft"}, {"w', "length"),
])
def test_drafts_and_pieces_are_never_the_answer(world, content, finish):
    assert ask(world([answer(content, finish=finish), answer({"word": "final"})])).value.word == "final"


def test_bad_output_everywhere_never_reaches_the_caller_or_the_cache(world):
    llm = world([answer("nonsense")])
    for _ in range(2):
        with pytest.raises(NoProviderWorked):
            ask(llm)
    assert llm.servers[0].calls == 6


def test_cut_off_list_is_not_mistaken_for_an_inner_object(world):
    class Loose(BaseModel):
        items: list[Word] = []
        word: str = "none"
    llm = world([answer('{"items": [{"word": "inner"}, {"wo', finish="length"), answer({"items": [], "word": "ok"})])
    assert ask(llm, schema=Loose).value.word == "ok"
    messages = llm.servers[0].requests[1]["body"]["messages"]
    assert "ran out of room" in messages[-1]["content"]
    assert [m["role"] for m in messages] == ["system", "user", "user"]  # the cut-off text would only take up space


def test_model_that_only_thinks_gets_a_useful_hint(world):
    llm = world([answer("", finish="length", reasoning="hmm")])
    with pytest.raises(NoProviderWorked, match="reasoning_effort"):
        ask(llm)


def test_invented_fact_is_rejected_and_explained(world):
    facts = {"F1": "Answered 40 tickets a week"}

    class Bullet(BaseModel):
        fact_id: str
        text: str

    def check(bullet):
        if bullet.fact_id not in facts:
            raise ValueError(f"{bullet.fact_id} is not a fact.")
        if extra := set(re.findall(r"\d+", bullet.text)) - set(re.findall(r"\d+", facts[bullet.fact_id])):
            raise ValueError(f"{extra.pop()} is not in the fact.")

    llm = world([answer({"fact_id": "F9", "text": "Led a team"}), answer({"fact_id": "F1", "text": "Answered 900 tickets"}),
                 answer({"fact_id": "F1", "text": "Handled 40 tickets weekly"})])
    assert ask(llm, schema=Bullet, check=check).value.text == "Handled 40 tickets weekly"
    feedback = [r["body"]["messages"][-1]["content"] for r in llm.servers[0].requests[1:]]
    assert "F9 is not a fact." in feedback[0] and "900 is not in the fact." in feedback[1]


def test_groq_json_failure_is_treated_as_bad_output(world):
    failed = error(400, "Failed to generate JSON.", code="json_validate_failed", failed_generation='{"word"')
    llm = world([failed, answer({"word": "hi"})])
    assert ask(llm).value.word == "hi"
    assert llm.servers[0].requests[1]["body"]["response_format"]["type"] == "json_schema"


# JSON modes and request shape

def modes(server):
    return [r["body"].get("response_format", {}).get("type", "text") for r in server.requests]


def test_steps_down_when_json_modes_are_refused_and_remembers(world):
    def picky(body):
        kind = body.get("response_format", {}).get("type")
        return error(400, f"'response_format.type' {kind} is not supported") if kind else answer({"word": "hi"})
    llm = world(FakeLLM(picky))
    ask(llm, "one"), ask(llm, "two")
    assert modes(llm.servers[0]) == ["json_schema", "json_object", "text", "text"]


def test_empty_reply_tries_a_simpler_mode_for_this_task_only(world):
    llm = world([answer(""), answer({"word": "hi"}), answer({"word": "hi"})])
    ask(llm, "one"), ask(llm, "two")
    assert modes(llm.servers[0]) == ["json_schema", "json_object", "json_schema"]


def test_empty_reply_from_one_provider_does_not_weaken_the_next(world):
    llm = world([answer("")], [answer({"word": "hi"})])
    ask(llm)
    assert modes(llm.servers[1]) == ["json_schema"]


def test_one_empty_reply_does_not_switch_schema_mode_off_for_good(world):
    played = []

    def lm_studio(body):
        kind = body.get("response_format", {}).get("type")
        if kind == "json_object":
            return error(400, "'response_format.type' must be 'json_schema' or 'text'")
        played.append(kind)
        return answer("" if len(played) == 1 else {"word": "hi"})
    llm = world(FakeLLM(lm_studio))
    ask(llm, "one"), ask(llm, "two")
    assert modes(llm.servers[0]) == ["json_schema", "json_object", "text", "json_schema"]


def test_config_can_fix_the_json_mode_and_callers_can_limit_the_reply(world):
    llm = world([answer({"word": "hi"})], json_mode="json_object")
    ask(llm, max_reply_tokens=700)
    body = llm.servers[0].requests[0]["body"]
    assert modes(llm.servers[0]) == ["json_object"] and body["max_tokens"] == 700
    assert '"word"' in body["messages"][0]["content"]


def test_newer_token_setting_is_learned(world):
    def picky(body):
        if "max_tokens" in body:
            return error(400, "Unsupported parameter: 'max_tokens' is not supported. Use 'max_completion_tokens' instead.")
        return answer({"word": "hi"})
    llm = world(FakeLLM(picky))
    ask(llm, "one"), ask(llm, "two")
    assert llm.servers[0].calls == 3


def test_prompt_and_reply_stay_within_the_token_setting(world):
    llm = world([answer("x" * 4000), answer("x" * 4000), answer({"word": "hi"})], llm={"max_tokens_per_call": 2000})
    ask(llm, "word " * 800)
    for request in llm.servers[0].requests:
        body = request["body"]
        assert estimate_tokens(body["messages"]) + body["max_tokens"] <= 2000 and body["max_tokens"] >= 500


def test_too_long_prompt_is_never_sent(world):
    llm = world([answer({"word": "hi"})])
    with pytest.raises(PromptTooLong):
        ask(llm, "word " * 6000)
    assert llm.servers[0].calls == 0


def test_params_from_config_are_passed_on_and_key_only_goes_in_the_header(world):
    llm = world([answer({"word": "hi"})], params={"reasoning_effort": "low", "provider": {"data_collection": "deny"}})
    ask(llm)
    request = llm.servers[0].requests[0]
    assert "word" in request["body"]["response_format"]["json_schema"]["schema"]["properties"]
    assert request["body"]["reasoning_effort"] == "low" and request["body"]["provider"] == {"data_collection": "deny"}
    assert request["headers"]["Authorization"] == f"Bearer {KEY}" and KEY not in request["raw"]


def test_strict_schema_requires_everything_and_drops_limits():
    class Inner(BaseModel):
        n: int = Field(3, ge=1, le=5)

    class Outer(BaseModel):
        inner: Inner
        note: str | None = Field(None, max_length=10, description="why")
    shape = strict_schema(Outer)
    assert shape["required"] == ["inner", "note"] and shape["additionalProperties"] is False
    assert shape["$defs"]["Inner"] == {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"],
                                       "additionalProperties": False}
    assert shape["properties"]["note"] == {"anyOf": [{"type": "string"}, {"type": "null"}], "description": "why"}
    with pytest.raises(TypeError):
        strict_schema(type("Open", (BaseModel,), {"__annotations__": {"d": dict[str, str]}}))


# Privacy

RESUME = "Asha Rao, asha.rao@example.com, (+91) 98765-43210, 12 Lake View Road, linkedin.com/in/asharao42. ASHA led support."
PRIVATE = ["asha", "rao", "98765", "43210", "lake view", "asharao42", "example.com"]


def test_nothing_personal_is_sent_even_in_retries(world):
    def check(value):
        if "wrong" in value.word:
            raise ValueError(f"Asha Rao (asha.rao@example.com) did not say {value.word}")
    llm = world([answer("I am Asha Rao, 98765 43210"), answer({"word": "wrong [[NAME]]"}),
                 answer({"word": "[[NAME]] at [[EMAIL]], [[PHONE]]"})])
    reply = llm.ask("task", "You write as Asha Rao.", RESUME, Word, check=check)
    assert reply.value.word == "Asha Rao at asha.rao@example.com, +91 98765 43210"
    assert llm.servers[0].calls == 3
    sent = "".join(r["raw"] + r["path"] + str(r["headers"]) for r in llm.servers[0].requests).lower()
    assert [p for p in PRIVATE if p in sent] == []


def test_database_holds_no_personal_details_or_keys(world):
    llm = world([error(500, f"boom {KEY}"), answer({"word": "[[NAME]]"})])
    assert ask(llm, RESUME).value.word == "Asha Rao"
    assert ask(llm, RESUME).cached and ask(llm, RESUME).value.word == "Asha Rao"
    dump = "\n".join(sqlite3.connect(llm.db).iterdump()).lower()
    assert [p for p in [*PRIVATE, KEY] if p in dump] == []


def test_made_up_placeholder_is_rejected(world):
    llm = world([answer({"word": "[[SALARY]]"}), answer({"word": "hi"})])
    assert ask(llm).value.word == "hi"


def test_long_feedback_is_hidden_before_it_is_shortened(world):
    def check(value):
        if value.word == "bad":
            raise ValueError("x" * 790 + " +91 98765 43210")
    llm = world([answer({"word": "bad"}), answer({"word": "hi"})])
    ask(llm, check=check)
    assert "98765" not in llm.servers[0].requests[1]["raw"]


def test_name_that_is_also_a_word_in_our_own_instructions_works(world):
    llm = world([answer({"word": "hi"})], redactor=Redactor(name="Else Object"))
    assert ask(llm, "I am Else Object").value.word == "hi"


# Rules for the code itself

def test_code_names_no_provider_model_or_sdk():
    source = "\n".join(p.read_text() for p in (Path(__file__).parents[1] / "src").rglob("*.py"))
    assert not re.search(r"^\s*(import|from)\s+(openai|groq|ollama|anthropic|mistralai|google)", source, re.M)
    assert not re.search(r"gpt-|llama-|qwen|gemma|gemini-|mistral-|claude-|api\.groq", source, re.I)
