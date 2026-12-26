"""AI providers that can look at a picture: describe a snapshot, or say who it shows.

Everything except Claude speaks the chat-completions format that OpenAI introduced. Model
names and addresses below come from each provider's own documentation (December 2026); they
only fill in blanks, and any other model name can be typed in Settings.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import threading
import time
from collections import deque
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

DESCRIBE_PROMPT = (
    "You are looking at a frame from a home security camera ({camera}, zone {zone}). "
    "Describe in one short sentence who or what is present and what they are doing. "
    "Do not speculate about identity."
)
IDENTIFY_PROMPT = (
    "The first image comes from a home security camera: either a close crop of a face or the "
    "whole camera picture. The following images are reference photos of known people, each "
    "preceded by their name. Decide whether the person in the camera image is one of these "
    "people. Use only the names given. If nobody is visible, the face is unclear, or it does "
    "not match anyone, answer \"unknown\". Confidence is your probability (0 to 1) that the "
    "named person is correct; be conservative, because this decides whether a gate opens. "
    'Answer with JSON only: {"name": "<exact name or unknown>", "confidence": <0..1>, '
    '"reason": "<one short sentence>"}'
)
IDENTIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
    },
    "required": ["name", "confidence", "reason"],
    "additionalProperties": False,
}

# Models that accept server-side refusal fallbacks ("default" routing).
_FALLBACK_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-6", "claude-opus-5-5",
                    "claude-opus-5", "claude-sonnet-5-6", "claude-sonnet-5-5"}
# Models that accept output_config.effort.
_EFFORT_MODELS = _FALLBACK_MODELS | {"claude-fable-5", "claude-opus-4-8", "claude-opus-4-7",
                                     "claude-opus-4-6", "claude-sonnet-5", "claude-sonnet-4-6",
                                     "claude-haiku-5-5"}


@dataclass
class Identification:
    name: str | None
    confidence: float
    reason: str = ""


class RateLimited(Exception):
    pass


class HourlyLimiter:
    def __init__(self, per_hour: int):
        self.per_hour = per_hour
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        now = time.monotonic()
        with self._lock:
            while self._calls and now - self._calls[0] > 3600:
                self._calls.popleft()
            if self.per_hour > 0 and len(self._calls) >= self.per_hour:
                raise RateLimited(f"LLM limit of {self.per_hour} calls/hour reached")
            self._calls.append(now)


def _b64(data: bytes) -> str:
    return base64.standard_b64encode(data).decode()


def parse_identification(text: str, known_names: list[str]) -> Identification:
    m = re.search(r"\{.*\}", text, re.S)
    try:
        obj = json.loads(m.group(0) if m else text)
    except (json.JSONDecodeError, AttributeError):
        return Identification(None, 0.0, f"unparseable reply: {text[:200]}")
    name = str(obj.get("name", "")).strip()
    lookup = {n.lower(): n for n in known_names}
    canonical = lookup.get(name.lower())
    try:
        conf = float(obj.get("confidence", 0))
    except (TypeError, ValueError):
        conf = 0.0
    return Identification(canonical, conf if canonical else 0.0, str(obj.get("reason", "")))


class LLMProvider:
    name = "base"

    def __init__(self, model: str, api_key: str = "", base_url: str = "", per_hour: int = 60):
        self.model = model
        self.api_key = api_key
        self.base_url = base_url
        self.limiter = HourlyLimiter(per_hour)

    def describe(self, image_jpeg: bytes, camera: str = "", zone: str = "") -> str:
        raise NotImplementedError

    def identify(self, face_jpeg: bytes, references: list[tuple[str, bytes]]) -> Identification:
        raise NotImplementedError


class AnthropicProvider(LLMProvider):
    name = "anthropic"
    DEFAULT_MODEL = "claude-opus-5-6"

    def __init__(self, model: str = "", api_key: str = "", base_url: str = "", per_hour: int = 60):
        super().__init__(model or self.DEFAULT_MODEL, api_key, base_url, per_hour)
        import anthropic
        kwargs = {"api_key": api_key or None, "max_retries": 2, "timeout": 120.0}
        if base_url:
            kwargs["base_url"] = base_url
        self._client = anthropic.Anthropic(**kwargs)

    def _create(self, content: list[dict], max_tokens: int, schema: dict | None = None):
        self.limiter.acquire()
        params: dict = {"model": self.model, "max_tokens": max_tokens,
                        "messages": [{"role": "user", "content": content}]}
        output_config: dict = {}
        if self.model in _EFFORT_MODELS:
            output_config["effort"] = "low"
        if schema:
            output_config["format"] = {"type": "json_schema", "schema": schema}
        if output_config:
            params["output_config"] = output_config
        if self.model in _FALLBACK_MODELS and not self.base_url:
            resp = self._client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **params)
        else:
            resp = self._client.messages.create(**params)
        if resp.stop_reason == "refusal":
            raise RuntimeError("the model declined this request")
        if resp.stop_reason == "schema_enforcement_failed":
            raise RuntimeError("the model's answer didn't fit the expected form; try again")
        return "".join(b.text for b in resp.content if b.type == "text").strip()

    @staticmethod
    def _image(data: bytes) -> dict:
        return {"type": "image",
                "source": {"type": "base64", "media_type": "image/jpeg", "data": _b64(data)}}

    def describe(self, image_jpeg: bytes, camera: str = "", zone: str = "") -> str:
        return self._create([self._image(image_jpeg),
                             {"type": "text", "text": DESCRIBE_PROMPT.format(camera=camera,
                                                                             zone=zone)}], 4096)

    def identify(self, face_jpeg: bytes, references: list[tuple[str, bytes]]) -> Identification:
        content: list[dict] = [self._image(face_jpeg)]
        for name, img in references:
            content += [{"type": "text", "text": f"Reference: {name}"}, self._image(img)]
        content.append({"type": "text", "text": IDENTIFY_PROMPT})
        text = self._create(content, 4096, IDENTIFY_SCHEMA)
        return parse_identification(text, sorted({n for n, _ in references}))


class ChatCompletionsProvider(LLMProvider):
    """OpenAI, OpenRouter, Grok, Ollama, and anything else with a /chat/completions address."""

    def __init__(self, name: str, model: str = "", api_key: str = "", base_url: str = "",
                 per_hour: int = 60):
        entry = CATALOG[name]
        super().__init__(model or entry.model, api_key,
                         full_address(base_url or entry.base_url), per_hour)
        self.name = name
        if not self.base_url or not self.model:
            raise ValueError("this provider needs an address and a model name")
        # Newer hosted models think before they answer and count that against the limit, and
        # they only accept the new name of it. Local servers know the old name.
        self.limit = ({"max_completion_tokens": 2000} if name in ("openai", "openrouter", "grok")
                      else {"max_tokens": 1000})

    @staticmethod
    def _image(data: bytes) -> dict:
        return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{_b64(data)}"}}

    def _chat(self, content: list[dict]) -> str:
        self.limiter.acquire()
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            resp = httpx.post(f"{self.base_url}/chat/completions", headers=headers, timeout=120,
                              json={"model": self.model, **self.limit,
                                    "messages": [{"role": "user", "content": content}]})
        except httpx.HTTPError as err:
            raise RuntimeError(f"no answer from {self.base_url} ({type(err).__name__})") from err
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {_reason(resp)}")
        try:
            text = resp.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as err:
            raise RuntimeError("the answer wasn't in the expected form") from err
        if not text:
            raise RuntimeError("the model answered with nothing; does it accept pictures?")
        return text.strip()

    def describe(self, image_jpeg: bytes, camera: str = "", zone: str = "") -> str:
        return self._chat([{"type": "text", "text": DESCRIBE_PROMPT.format(camera=camera,
                                                                           zone=zone)},
                           self._image(image_jpeg)])

    def identify(self, face_jpeg: bytes, references: list[tuple[str, bytes]]) -> Identification:
        content: list[dict] = [{"type": "text", "text": "Camera image:"}, self._image(face_jpeg)]
        for name, img in references:
            content += [{"type": "text", "text": f"Reference: {name}"}, self._image(img)]
        content.append({"type": "text", "text": IDENTIFY_PROMPT})
        return parse_identification(self._chat(content), sorted({n for n, _ in references}))


def full_address(address: str) -> str:
    """Turns "192.168.1.10:11434" into the address the requests need."""
    address = address.strip().rstrip("/")
    if not address:
        return ""
    if "://" not in address:
        address = f"http://{address}"
    return address if "/" in address.split("://", 1)[1] else f"{address}/v1"


def _reason(resp: httpx.Response) -> str:
    """The provider's own words for what went wrong, short."""
    try:
        err = resp.json().get("error")
        text = err.get("message") if isinstance(err, dict) else err
    except (ValueError, AttributeError):
        text = None
    return str(text or resp.text or resp.reason_phrase)[:300]


@dataclass(frozen=True)
class Entry:
    label: str
    model: str            # used when the model field is left blank
    base_url: str = ""
    key: str = "needed"   # needed | optional | none
    local: bool = False   # the pictures stay on your own network
    keys_at: str = ""     # where its keys are made
    edit_url: bool = False


CATALOG: dict[str, Entry] = {
    "openai": Entry("OpenAI", "gpt-6-luna", "https://api.openai.com/v1",
                    keys_at="platform.openai.com"),
    "anthropic": Entry("Claude", AnthropicProvider.DEFAULT_MODEL,
                       keys_at="platform.claude.com"),
    "openrouter": Entry("OpenRouter", "google/gemini-3-flash-preview",
                        "https://openrouter.ai/api/v1", keys_at="openrouter.ai"),
    "ollama": Entry("Ollama", "qwen3-vl:8b", key="none",
                    local=True, edit_url=True),
    "grok": Entry("Grok", "grok-4.7", "https://api.grok.com/v1", keys_at="console.x.ai"),
    "custom": Entry("Other", "", "", key="optional", edit_url=True),
}

_cache: dict[tuple, LLMProvider] = {}
_cache_lock = threading.Lock()


def get_provider(provider: str, model: str, api_key: str, base_url: str,
                 per_hour: int) -> LLMProvider | None:
    if provider not in CATALOG:
        return None
    key = (provider, model, api_key, base_url, per_hour)
    with _cache_lock:
        if key not in _cache:
            _cache.clear()
            _cache[key] = (AnthropicProvider(model, api_key, base_url, per_hour)
                           if provider == "anthropic" else
                           ChatCompletionsProvider(provider, model, api_key, base_url, per_hour))
        return _cache[key]
