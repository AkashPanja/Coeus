from types import SimpleNamespace

import pytest

from coeus.llm.providers import (AnthropicProvider, HourlyLimiter, RateLimited, full_address,
                                 get_provider, parse_identification)
from coeus.settings_store import DEFAULTS, llm_choice


def test_parse_identification():
    r = parse_identification('Sure: {"name": "alex", "confidence": 0.8, "reason": "beard"}',
                             ["Alex", "Sam"])
    assert (r.name, r.confidence) == ("Alex", 0.8)
    assert parse_identification('{"name": "unknown", "confidence": 0.9}', ["Alex"]).name is None
    assert parse_identification("no json", ["Alex"]).name is None


def test_limiter():
    lim = HourlyLimiter(2)
    lim.acquire()
    lim.acquire()
    with pytest.raises(RateLimited):
        lim.acquire()


class FakeMessages:
    def __init__(self, stop="end_turn"):
        self.calls, self.stop = [], stop

    def create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(stop_reason=self.stop,
                               content=[SimpleNamespace(type="text", text=" A man at the gate. ")])


def provider(stop="end_turn"):
    p = AnthropicProvider(api_key="sk-test")
    fake = FakeMessages(stop)
    p._client = SimpleNamespace(messages=fake, beta=SimpleNamespace(messages=fake))
    return p, fake


def test_anthropic_request_shape():
    p, fake = provider()
    assert p.describe(b"\xff\xd8jpeg", "Front Door", "gate") == "A man at the gate."
    call = fake.calls[0]
    assert call["model"] == "claude-opus-5-6"
    assert call["fallbacks"] == "default" and call["betas"] == ["server-side-fallback-2026-07-01"]
    assert call["output_config"] == {"effort": "low"}
    img = call["messages"][0]["content"][0]
    assert img["type"] == "image" and img["source"]["media_type"] == "image/jpeg"


def test_anthropic_identify_uses_schema_and_handles_refusal():
    p, fake = provider()
    fake.create = lambda **kw: (fake.calls.append(kw) or SimpleNamespace(
        stop_reason="end_turn",
        content=[SimpleNamespace(type="text", text='{"name":"Sam","confidence":0.7,"reason":"x"}')]))
    r = p.identify(b"face", [("Sam", b"ref1"), ("Alex", b"ref2")])
    assert r.name == "Sam"
    assert fake.calls[0]["output_config"]["format"]["type"] == "json_schema"
    p2, _ = provider(stop="refusal")
    with pytest.raises(RuntimeError, match="declined"):
        p2.describe(b"x")


# --- The chat-completions providers, against a stand-in server ----------------------

@pytest.fixture
def standin():
    """A local server that answers like the real ones and remembers what it was sent."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    seen, answer = [], {"status": 200, "body": {"choices": [{"message": {
        "content": '{"name": "Sam", "confidence": 0.9, "reason": "same beard"}'}}]}}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers.get("Authorization"), body))
            data = json.dumps(answer["body"]).encode()
            self.send_response(answer["status"])
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(url=f"127.0.0.1:{server.server_port}", seen=seen, answer=answer)
    server.shutdown()


@pytest.mark.parametrize("name,model,limit", [
    ("openai", "gpt-6-luna", "max_completion_tokens"),
    ("openrouter", "google/gemini-3-flash-preview", "max_completion_tokens"),
    ("grok", "grok-4.7", "max_completion_tokens"),
    ("ollama", "qwen3-vl:8b", "max_tokens"),
])
def test_each_provider_sends_pictures_and_reads_the_answer(standin, name, model, limit):
    p = get_provider(name, "", "" if name == "ollama" else "key-1", standin.url, 60)
    who = p.identify(b"\xff\xd8face", [("Sam", b"ref1"), ("Alex", b"ref2")])
    assert (who.name, who.confidence) == ("Sam", 0.9)
    path, auth, body = standin.seen[0]
    assert path == "/v1/chat/completions" and body["model"] == model and limit in body
    assert auth == (None if name == "ollama" else "Bearer key-1")
    pictures = [c for c in body["messages"][0]["content"] if c["type"] == "image_url"]
    assert len(pictures) == 3
    assert pictures[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_provider_errors_are_readable(standin):
    p = get_provider("openai", "", "bad", standin.url, 60)
    standin.answer.update(status=401, body={"error": {"message": "Incorrect API key"}})
    with pytest.raises(RuntimeError, match="401: Incorrect API key"):
        p.describe(b"x")
    standin.answer.update(status=200, body={"choices": [{"message": {"content": ""}}]})
    with pytest.raises(RuntimeError, match="accept pictures"):
        p.describe(b"x")
    with pytest.raises(RuntimeError, match="no answer from"):
        get_provider("ollama", "", "", "127.0.0.1:9", 60).describe(b"x")
    with pytest.raises(ValueError):
        get_provider("ollama", "", "", "", 60)  # nobody can guess where it runs


def test_addresses_are_completed():
    assert full_address("192.168.1.10:11434/") == "http://192.168.1.10:11434/v1"
    assert full_address("https://example.com/api/v2") == "https://example.com/api/v2"


def test_older_shared_settings_still_choose_the_same_service():
    def choice(**kw):
        return llm_choice({**DEFAULTS, **{f"llm.{k}": v for k, v in kw.items()}})
    assert choice()[0] == "none"
    assert choice(provider="anthropic", api_key="k") == (
        "anthropic", {"model": "", "api_key": "k", "base_url": ""})
    assert choice(provider="openai", base_url="http://nas:11434/v1", model="llava")[0] == "ollama"
    assert choice(provider="openai", base_url="https://openrouter.ai/api/v1")[0] == "openrouter"
    assert choice(provider="openai", base_url="http://nas:1234/v1")[0] == "custom"
    assert choice(provider="openai", api_key="k")[0] == "openai"
    assert choice(provider="openai", api_key="old", configs={"openai": {"api_key": "new"}})[1] == {
        "api_key": "new"}
