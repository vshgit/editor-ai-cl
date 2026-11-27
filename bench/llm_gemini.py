"""Step 5b: Gemini API with a key — region check, structured output (JSON), latency.

The key is read from the repo .env (GEMINI_API_KEY) and sent only in the
x-goog-api-key header. It is never printed or written to results.
1. list models (small GET) -> pick a Flash model
2. 2 short generateContent requests with responseSchema (JSON)
Usage: llm_gemini.py [--model NAME] [--tag run1]  -> results/llm-gemini-<tag>.json
"""

import argparse
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from lib import BENCH_DIR, stamp, write_json

API = "https://generativelanguage.googleapis.com/v1beta"
ENV_FILE = BENCH_DIR.parent / ".env"

# Mirrors the planned LLM judge for takes: which of the repeated takes to keep.
PROMPTS = [
    "Фразы из ролика блогера (дубли одной мысли): "
    "1) 'топ пять фак топ пять фактов о новом хоррор фильме'; "
    "2) 'топ пять фактов о новом хоррор фильме'; "
    "3) 'топ пять самых интересных фактов о новом хорроре'. "
    "Какой дубль оставить — последний полный и без запинок? Ответь по схеме.",
    "Фраза: 'безумец стэнли ку безумец сте безу первый вариант картины'. "
    "Есть ли в ней фальстарт? Ответь по схеме.",
]
SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "keep_take": {"type": "INTEGER"},
        "has_false_start": {"type": "BOOLEAN"},
        "reason": {"type": "STRING"},
    },
    "required": ["has_false_start", "reason"],
}


def api_key() -> str:
    for line in ENV_FILE.read_text().splitlines():
        if line.startswith("GEMINI_API_KEY="):
            key = line.split("=", 1)[1].strip().strip('"').strip("'")
            if key:
                return key
    raise SystemExit("GEMINI_API_KEY is empty in .env")


def call(method: str, path: str, key: str, body: dict | None = None) -> tuple[int, dict, float]:
    req = urllib.request.Request(
        f"{API}/{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    t = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            code, data = r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        code = e.code
        try:
            data = json.loads(e.read())
        except ValueError:
            data = {}
    return code, data, round((time.perf_counter() - t) * 1000)


def error_info(data: dict) -> dict:
    err = data.get("error") or {}
    reasons = [d.get("reason") for d in err.get("details", []) if d.get("reason")]
    return {"status": err.get("status"), "message": (err.get("message") or "")[:200],
            "reasons": reasons}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=None)
    ap.add_argument("--tag", default="run1")
    a = ap.parse_args()
    key = api_key()
    out = {"tag": a.tag, "date": stamp()}

    code, data, ms = call("GET", "models?pageSize=200", key)
    out["list_models"] = {"http": code, "ms": ms, **({} if code == 200 else error_info(data))}
    names = [m["name"].split("/", 1)[1] for m in data.get("models", [])
             if "generateContent" in m.get("supportedGenerationMethods", [])]
    flash = sorted(n for n in names if "flash" in n and "lite" not in n
                   and "preview" not in n and "exp" not in n and "image" not in n
                   and "tts" not in n and "live" not in n)
    out["flash_models_available"] = flash
    # plain numbered Flash models only (gemini-<version>-flash); newest version wins
    numbered = [n for n in flash if re.fullmatch(r"gemini-\d+(\.\d+)?-flash", n)]
    numbered.sort(key=lambda n: tuple(int(x) for x in n.split("-")[1].split(".")))
    model = a.model or (numbered[-1] if numbered else None)
    out["model"] = model
    out["requests"] = []
    if model and code == 200:
        for prompt in PROMPTS:
            body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json",
                                         "responseSchema": SCHEMA, "temperature": 0,
                                         "maxOutputTokens": 512}}
            c, d, ms = call("POST", f"models/{model}:generateContent", key, body)
            r = {"http": c, "ms": ms}
            if c == 200:
                text = d["candidates"][0]["content"]["parts"][0]["text"]
                try:
                    r["json_valid"] = True
                    r["answer"] = json.loads(text)
                except ValueError:
                    r["json_valid"] = False
                    r["raw"] = text[:300]
                u = d.get("usageMetadata", {})
                r["tokens"] = {"prompt": u.get("promptTokenCount"),
                               "output": u.get("candidatesTokenCount"),
                               "thoughts": u.get("thoughtsTokenCount"),
                               "total": u.get("totalTokenCount")}
                r["model_version"] = d.get("modelVersion")
            else:
                r |= error_info(d)
            out["requests"].append(r)
    text = json.dumps(out, ensure_ascii=False, indent=1)
    assert key not in text  # the key must never reach the results
    print(text)
    write_json(f"llm-gemini-{a.tag}.json", out)


if __name__ == "__main__":
    main()
