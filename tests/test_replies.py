"""Error messages as real servers word them (collected December 2026)."""

import json

import httpx
import pytest

from trueply.replies import Problem, classify, error_status, error_text, find_json, wait_seconds

NOW = 1_800_000_000.0


def read(status, body, headers=None):
    response = httpx.Response(status, headers=headers or {}, content=body if isinstance(body, str) else json.dumps(body))
    text = error_text(response)
    return classify(error_status(response), text), wait_seconds(response.headers, text, NOW), text


GOOGLE = {"error": {"code": 429, "message": "You exceeded your current quota, please check your plan and billing details.",
                    "status": "RESOURCE_EXHAUSTED", "details": [
                        {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": "ID"}]},
                        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "34s"}]}}


def google(quota_id):
    return [json.loads(json.dumps(GOOGLE).replace('"ID"', f'"{quota_id}"'))]


@pytest.mark.parametrize("who, status, body, headers, problem, wait", [
    ("groq per minute", 429, {"error": {"message": "Rate limit reached for model `m` in organization `org_x` service tier `on_demand` on tokens per minute (TPM): Limit 8000, Used 7000, Requested 3000. Please try again in 15s. Need more tokens? Upgrade to Dev Tier today at https://x", "type": "tokens", "code": "rate_limit_exceeded"}}, {"retry-after": "15", "x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "2m59.56s"}, Problem.WAIT, 15),
    ("groq tokens per day", 429, {"error": {"message": "Rate limit reached on tokens per day (TPD): Limit 200000, Used 198823, Requested 3126. Please try again in 14m1.968s.", "type": "tokens", "code": "rate_limit_exceeded"}}, {}, Problem.QUOTA, 841.968),
    ("groq requests per day", 429, {"error": {"message": "Rate limit reached on requests per day (RPD): Limit 100, Used 100, Requested 1. Please try again in 14m24s.", "type": "requests", "code": "rate_limit_exceeded"}}, {"retry-after": "864"}, Problem.QUOTA, 864),
    ("groq too large", 413, {"error": {"message": "Request too large on tokens per minute (TPM): Limit 8000, Requested 10974", "type": "tokens", "code": "rate_limit_exceeded"}}, {"retry-after": "23"}, Problem.TOO_BIG, 23),
    ("groq bad schema", 400, {"error": {"message": "invalid JSON schema for response_format: 'x': additionalProperties:false must be set on every object", "type": "invalid_request_error"}}, {}, Problem.MODE, None),
    ("groq capacity", 503, {"error": {"message": "m is currently over capacity.", "type": "internal_server_error"}}, {}, Problem.DOWN, None),
    ("google per minute", 429, google("GenerateRequestsPerMinutePerProjectPerModel-FreeTier"), {}, Problem.WAIT, 34),
    ("google per day", 429, google("GenerateRequestsPerDayPerProjectPerModel-FreeTier"), {}, Problem.QUOTA, 34),
    ("openrouter per minute", 429, {"error": {"message": "Rate limit exceeded: free-models-per-min", "code": 429}}, {"X-RateLimit-Limit": "20", "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1800000020000"}, Problem.WAIT, 20),
    ("openrouter per day", 429, {"error": {"message": "Rate limit exceeded: free-models-per-day-high-balance. ", "code": 429, "metadata": {"limit_source": "openrouter_free_tier_daily"}}}, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1800003600000"}, Problem.QUOTA, 3600),
    ("openrouter error in a 200", 200, {"error": {"code": 429, "message": "Rate limit exceeded"}}, {}, Problem.WAIT, None),
    ("cerebras per minute", 429, {"message": "Tokens per minute limit exceeded - too many tokens processed.", "type": "too_many_tokens_error", "param": "quota", "code": "token_quota_exceeded"}, {"retry-after": "60"}, Problem.WAIT, 60),
    ("mistral", 429, {"object": "error", "message": "Rate limit exceeded", "type": "rate_limited", "param": None, "code": "1300"}, {}, Problem.WAIT, None),
    ("nvidia", 429, {"status": 429, "title": "Too Many Requests"}, {}, Problem.WAIT, None),
    ("sambanova per day", 429, {"error": {"message": "Request would exceed rate limit. Violated duration_s: 86400, current usage: 33, limit: 20", "code": "insufficient_quota"}}, {}, Problem.QUOTA, None),
    ("lm studio", 400, {"error": "'response_format.type' must be 'json_schema' or 'text'"}, {}, Problem.MODE, None),
    ("llama.cpp loading", 503, {"error": {"message": "Loading model", "type": "unavailable_error", "code": 503}}, {}, Problem.DOWN, None),
    ("llama.cpp context", 400, {"error": {"code": 400, "message": "request (9000 tokens) exceeds the available context size (4096 tokens), try increasing it", "type": "exceed_context_size_error"}}, {}, Problem.TOO_BIG, None),
    ("ollama context", 400, {"error": {"message": "the prompt is longer than the context length currently available to the model", "type": "invalid_request_error"}}, {}, Problem.TOO_BIG, None),
    ("ollama no model", 404, {"error": {"message": "model 'x' not found", "type": "not_found_error"}}, {}, Problem.NO_MODEL, None),
    ("openai no credit", 429, {"error": {"message": "You exceeded your current quota, please check your plan and billing details.", "type": "insufficient_quota", "code": "insufficient_quota"}}, {}, Problem.QUOTA, None),
    ("negative wait", 429, {"error": {"message": "Slow down"}}, {"retry-after-ms": "-5"}, Problem.WAIT, 0),
    ("credit gone", 402, {"error": {"message": "Payment required"}}, {}, Problem.QUOTA, None),
    ("proxy page", 502, "<html><h1>Bad gateway</h1></html>", {}, Problem.DOWN, None),
])
def test_real_errors(who, status, body, headers, problem, wait):
    found, seconds, text = read(status, body, headers)
    assert found is problem and seconds == (pytest.approx(wait) if wait is not None else None)
    assert text


@pytest.mark.parametrize("value, seconds", [
    ("7.66s", 7.66), ("2m59.56s", 179.56), ("1h2m", 3720), ("450ms", 0.45), ("12", 12), ("1800000030", 30),
    ("2027-01-15T08:00:10Z", 10), ("soon", None),
])
def test_reset_header_formats(value, seconds):
    headers = httpx.Headers({"x-ratelimit-remaining-tokens": "0", "x-ratelimit-reset-tokens": value})
    assert wait_seconds(headers, "", NOW) == (pytest.approx(seconds) if seconds is not None else None)


@pytest.mark.parametrize("text", ["", "  ", "<think>so</think>", "no braces", '{"a": 1', '{"a": {"b": 1}, "c'])
def test_text_without_whole_json_is_refused(text):
    with pytest.raises(ValueError):
        find_json(text)
