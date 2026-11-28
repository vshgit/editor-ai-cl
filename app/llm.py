"""The only module that talks to an LLM (ARCHITECTURE: "LLM-судья").

Gemini API, structured output (JSON schema), thinking limited, timeout with one retry.
The key comes from settings (GEMINI_API_KEY in .env), is sent only in a header and is
never logged. Any failure raises LLMError — callers fall back to rules.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request

from .settings import get_settings

log = logging.getLogger("llm")
API = "https://generativelanguage.googleapis.com/v1beta"


class LLMError(Exception):
    pass


def judge(prompt: str, schema: dict, *, purpose: str, thinking: str | None = None,
          timeout: float | None = None) -> tuple[dict, dict]:
    """One structured call. Returns (answer, usage). Raises LLMError."""
    s = get_settings()
    thinking = thinking or s.llm_thinking
    timeout = timeout or s.llm_timeout_sec
    if not s.gemini_api_key:
        raise LLMError("no API key")
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": schema,
                                 "temperature": 0, "seed": s.llm_seed,
                                 "maxOutputTokens": s.llm_max_output_tokens,
                                 "thinkingConfig": {"thinkingLevel": thinking}}}
    url = f"{s.llm_api_base.rstrip('/')}/models/{s.llm_model}:generateContent"
    last = ""
    for attempt in (1, 2):  # timeout or 5xx -> one retry
        req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"x-goog-api-key": s.gemini_api_key,
                                              "Content-Type": "application/json"})
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read())
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code >= 500 or e.code == 429:
                continue
            raise LLMError(last) from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = f"network: {type(e).__name__}"
            continue
        ms = round((time.perf_counter() - t0) * 1000)
        try:
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            answer = json.loads(text)
        except (KeyError, IndexError, ValueError):
            raise LLMError("answer is not valid JSON") from None
        u = data.get("usageMetadata", {})
        usage = {"purpose": purpose, "model": data.get("modelVersion", s.llm_model), "ms": ms,
                 "attempt": attempt, "prompt_tokens": u.get("promptTokenCount"),
                 "output_tokens": u.get("candidatesTokenCount"),
                 "thinking_tokens": u.get("thoughtsTokenCount") or 0}
        log.info("llm %s: %s ms, tokens in %s out %s think %s", purpose, ms, usage["prompt_tokens"],
                 usage["output_tokens"], usage["thinking_tokens"])
        return answer, usage
    raise LLMError(f"no answer after retry ({last})")
