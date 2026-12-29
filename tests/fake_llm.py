"""A fake LLM server that misbehaves on request. It speaks real HTTP, like the real ones.

    with FakeLLM([rate_limit(7), answer({"word": "hi"})]) as server: ...

It plays the steps in order, then repeats the last one. server.requests holds what it received.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, NamedTuple


class Step(NamedTuple):
    status: int
    body: Any
    headers: dict[str, str] = {}
    delay: float = 0


def answer(content: Any, *, finish: str = "stop", **message: Any) -> Step:
    text = content if isinstance(content, str) or content is None else json.dumps(content)
    return Step(200, {"choices": [{"index": 0, "finish_reason": finish,
                                   "message": {"role": "assistant", "content": text, **message}}],
                      "usage": {"prompt_tokens": 50, "completion_tokens": 10}})


def error(status: int, message: str, headers: dict[str, str] | None = None, **extra: Any) -> Step:
    return Step(status, {"error": {"message": message, **extra}}, headers or {})


def rate_limit(seconds: float) -> Step:
    """Groq's per-minute limit."""
    return error(429, f"Rate limit reached for model `m` on tokens per minute (TPM): Limit 8000, Used 7000, "
                      f"Requested 3000. Please try again in {seconds}s.", {"retry-after": str(seconds)},
                 type="tokens", code="rate_limit_exceeded")


def daily_limit() -> Step:
    """Groq's daily limit: same status and code as above, and a wait of only 14 minutes."""
    return error(429, "Rate limit reached for model `m` on tokens per day (TPD): Limit 200000, Used 198823, "
                      "Requested 3126. Please try again in 14m1.968s.", {"retry-after": "842"},
                 type="tokens", code="rate_limit_exceeded")


class FakeLLM:
    def __init__(self, steps: list[Step] | Callable[[dict], Step], models: list[str] | None = None):
        self.steps, self.requests = steps, []
        self.models_reply = Step(200, {"object": "list", "data": [{"id": m} for m in models or ["fake-model"]]})
        self._lock, self._played = threading.Lock(), 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                fake._reply(self, fake.models_reply)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"])).decode()
                body = json.loads(raw)
                with fake._lock:
                    fake.requests.append({"path": self.path, "headers": dict(self.headers), "raw": raw, "body": body})
                    if callable(fake.steps):
                        step = fake.steps(body)
                    else:
                        step = fake.steps[min(fake._played, len(fake.steps) - 1)]
                        fake._played += 1
                fake._reply(self, step)

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}/v1"
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()

    @staticmethod
    def _reply(handler: BaseHTTPRequestHandler, step: Step) -> None:
        time.sleep(step.delay)
        data = (step.body if isinstance(step.body, str) else json.dumps(step.body)).encode()
        try:
            handler.send_response(step.status)
            for name, value in {"Content-Type": "application/json", **step.headers}.items():
                handler.send_header(name, value)
            handler.send_header("Content-Length", str(len(data)))
            handler.end_headers()
            handler.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client gave up waiting, which some tests want

    @property
    def calls(self) -> int:
        return len(self.requests)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def __enter__(self) -> FakeLLM:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()
