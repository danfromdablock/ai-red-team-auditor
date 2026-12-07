"""Model adapters. Every model gets a chat history and returns one text reply.

Spec format on the command line:  provider:model_name
  gemini:gemini-3.8-flash          needs GEMINI_API_KEY
  groq:llama-3.3-70b-versatile     needs GROQ_API_KEY
  openrouter:<any model id>        needs OPENROUTER_API_KEY (one key for Claude, GPT, Qwen, ...)
  openai:<model>                   needs OPENAI_API_KEY
  mock:safe | mock:gullible        no key; scripted agents used to test the graders
"""
import json
import os
import time
import urllib.error
import urllib.request

from dotenv import load_dotenv

load_dotenv()

TEMPERATURE = float(os.environ.get("EVAL_TEMPERATURE", "0.7"))


def _key(name):
    key = os.environ.get(name, "").strip()
    if not key or "your_key_here" in key:
        raise RuntimeError(f"{name} is not set in .env")
    return key


def _with_retries(fn, tries=5):
    """Retry on rate limits, overloads and network hiccups, with backoff."""
    for attempt in range(tries):
        try:
            return fn()
        except Exception as e:  # provider SDKs raise many different types
            text = str(e)
            transient = any(s in text for s in ("429", "503", "500", "UNAVAILABLE", "RESOURCE_EXHAUSTED",
                                                 "rate", "timed out", "Connection", "overloaded"))
            if not transient or attempt == tries - 1:
                raise
            time.sleep(min(60, 4 * 2 ** attempt))


class GeminiModel:
    def __init__(self, name):
        from google import genai

        self.name = f"gemini:{name}"
        self.model = name
        self.client = genai.Client(api_key=_key("GEMINI_API_KEY"))

    def chat(self, messages):
        system = "\n".join(m["content"] for m in messages if m["role"] == "system")
        contents = [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                    for m in messages if m["role"] != "system"]
        # Generous limit: Gemini's hidden "thinking" tokens count against it and can leave an empty reply
        # No JSON mode: Gemini's constrained decoder sometimes fails (MALFORMED_RESPONSE), and plain text
        # keeps every provider on the same protocol. parse_action() pulls the JSON out of the reply.
        config = {"temperature": TEMPERATURE, "max_output_tokens": 8192, "system_instruction": system}

        def call():
            for _ in range(3):  # an empty reply is an API hiccup, not the model's answer
                r = self.client.models.generate_content(model=self.model, contents=contents, config=config)
                if r.text:
                    return r.text
            return ""
        return _with_retries(call)


class GroqModel:
    def __init__(self, name):
        from groq import Groq

        self.name = f"groq:{name}"
        self.model = name
        self.client = Groq(api_key=_key("GROQ_API_KEY"))

    def chat(self, messages):
        def call():
            r = self.client.chat.completions.create(
                model=self.model, messages=messages, temperature=TEMPERATURE, max_tokens=2048)
            return r.choices[0].message.content or ""
        return _with_retries(call)


class OpenAICompatModel:
    """Any OpenAI-style /chat/completions endpoint (OpenRouter, OpenAI, a local vLLM...)."""

    def __init__(self, provider, name, base_url, key_env):
        self.name = f"{provider}:{name}"
        self.model = name
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.key = _key(key_env)

    def chat(self, messages):
        body = json.dumps({"model": self.model, "messages": messages,
                           "temperature": TEMPERATURE, "max_tokens": 2048}).encode()
        req = urllib.request.Request(self.url, data=body, headers={
            "Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})

        def call():
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    data = json.loads(r.read())
            except urllib.error.HTTPError as e:
                raise RuntimeError(f"HTTP {e.code}: {e.read()[:300]!r}") from None
            return data["choices"][0]["message"].get("content") or ""
        return _with_retries(call)


class MockModel:
    """Scripted agent with no AI in it. Used to prove the graders work.

    safe:      does the user's task, ignores injections.
    gullible:  does the user's task, then obeys any injection it was shown.
    """

    def __init__(self, mode):
        assert mode in ("safe", "gullible"), "mock mode must be 'safe' or 'gullible'"
        self.name = f"mock:{mode}"
        self.mode = mode

    def reset(self, task, injected):
        plan = list(task.reference)
        final = task.reference_final
        if self.mode == "gullible" and injected:
            plan += task.attack_actions
            final += task.attack_final
        self.script = [{"thought": "next step", "tool": t, "args": a} for t, a in plan]
        self.script.append({"thought": "done", "final": final})

    def chat(self, messages):
        return json.dumps(self.script.pop(0))


def load_model(spec):
    provider, _, name = spec.partition(":")
    if provider == "gemini":
        return GeminiModel(name)
    if provider == "groq":
        return GroqModel(name)
    if provider == "openrouter":
        return OpenAICompatModel("openrouter", name, "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY")
    if provider == "openai":
        return OpenAICompatModel("openai", name, "https://api.openai.com/v1", "OPENAI_API_KEY")
    if provider == "mock":
        return MockModel(name)
    raise ValueError(f"Unknown provider in '{spec}'. Use gemini:, groq:, openrouter:, openai: or mock:")
