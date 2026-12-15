"""Optional LLM fallback for logs that no deterministic pattern explains.

Off by default. Enable with DEVOPS_AGENT_LLM_URL (an OpenAI-compatible base URL,
e.g. https://api.openai.com/v1 or http://localhost:11434/v1 for Ollama),
DEVOPS_AGENT_LLM_MODEL and DEVOPS_AGENT_LLM_KEY. Only the log tail is sent,
after secrets are redacted.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request

from .diagnose import Diagnosis

_SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|token|secret|password|passwd|authorization)(\s*[:=]\s*|\s+)(\S+)"),
    re.compile(r"\b(ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9-_]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
]

SYSTEM = ("You are a senior DevOps engineer. Given a failing CI log, reply ONLY with JSON: "
          '{"category": snake_case string, "summary": one sentence root cause, '
          '"suggestion": concrete fix, "confidence": number 0..1}.')


def redact(text: str) -> str:
    for rx in _SECRET_PATTERNS:
        text = rx.sub(lambda m: (m.group(1) + m.group(2) + "[REDACTED]") if m.lastindex and m.lastindex >= 3
                      else "[REDACTED]", text)
    return text


def enabled() -> bool:
    return bool(os.getenv("DEVOPS_AGENT_LLM_URL"))


def diagnose_with_llm(log: str, max_chars: int = 6000, timeout: float = 60) -> Diagnosis | None:
    base = os.getenv("DEVOPS_AGENT_LLM_URL")
    if not base:
        return None
    body = json.dumps({
        "model": os.getenv("DEVOPS_AGENT_LLM_MODEL", "gpt-4o-mini"), "temperature": 0,
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": redact(log[-max_chars:])}],
    }).encode()
    req = urllib.request.Request(f"{base.rstrip('/')}/chat/completions", body, {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {os.getenv('DEVOPS_AGENT_LLM_KEY', '')}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            content = json.loads(r.read())["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", content, re.S)
        d = json.loads(m[0]) if m else {}
        conf = max(0.0, min(float(d.get("confidence", 0.5)), 0.69))  # never outrank a deterministic rule
        return Diagnosis(str(d.get("category", "unknown")), str(d.get("summary", "")),
                         str(d.get("suggestion", "")), conf, ["source: llm"], False, {"llm": True})
    except Exception:  # an optional assistant must never break the pipeline
        return None
