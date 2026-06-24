# © Sabino Gervasio
"""Generic free-tier LLM cascade: Groq -> OpenRouter -> local Ollama.
Reads API keys from environment variables, no hardcoded secrets.
Used by risk_overlay.py and news_scout.py for sentiment/correlation reasoning.

Required env vars (at least one):
    GROQ_API_KEY       - https://console.groq.com (free tier, fast)
    OPENROUTER_API_KEY - https://openrouter.ai (free tier models available)
Optional:
    OLLAMA_URL         - default http://localhost:11434 (local fallback, no key needed)
"""
import os
import json
import urllib.request


def _post(url, payload, headers, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                  headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _try_groq(system, user, temperature, max_tokens):
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        return None
    try:
        out = _post(
            "https://api.groq.com/openai/v1/chat/completions",
            {"model": "llama-3.3-70b-versatile",
             "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
             "temperature": temperature, "max_tokens": max_tokens},
            {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        return out["choices"][0]["message"]["content"]
    except Exception:
        return None


def _try_openrouter(system, user, temperature, max_tokens):
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        return None
    try:
        out = _post(
            "https://openrouter.ai/api/v1/chat/completions",
            {"model": "meta-llama/llama-3.3-70b-instruct:free",
             "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
             "temperature": temperature, "max_tokens": max_tokens},
            {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        return out["choices"][0]["message"]["content"]
    except Exception:
        return None


def _try_ollama(system, user, temperature, max_tokens):
    url = os.environ.get("OLLAMA_URL", "http://localhost:11434")
    try:
        out = _post(
            f"{url}/api/generate",
            {"model": "llama3.1", "prompt": f"{system}\n\n{user}", "stream": False},
            {"Content-Type": "application/json"}, timeout=120,
        )
        return out.get("response")
    except Exception:
        return None


def chat(system: str, user: str, temperature: float = 0.5, max_tokens: int = 300, **_kwargs):
    """Returns (text, provider_name). Tries Groq -> OpenRouter -> Ollama in order.
    Returns (None, None) if no provider available/configured — callers must handle
    this gracefully (fail-safe to neutral, never block on a missing LLM)."""
    for fn, name in [(_try_groq, "groq"), (_try_openrouter, "openrouter"), (_try_ollama, "ollama")]:
        out = fn(system, user, temperature, max_tokens)
        if out:
            return out.strip(), name
    return None, None
