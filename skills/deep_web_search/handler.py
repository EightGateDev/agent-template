#!/usr/bin/env python3
"""Deep web search via Perplexity API.

Usage: python handler.py "your query here"
Env:   PERPLEXITY_API_KEY
"""
import sys
import os
import json
import urllib.request
import urllib.error

try:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "_shared"))
    from usage_logger import log_usage as _log_usage
except Exception:
    def _log_usage(*a, **kw): pass

API_KEY = os.environ.get("PERPLEXITY_API_KEY", "")
API_BASE_URL = os.environ.get("PERPLEXITY_BASE_URL", "https://api.perplexity.ai").rstrip("/")
API_URL = f"{API_BASE_URL}/chat/completions"


def deep_web_search(query: str) -> str:
    if not API_KEY:
        return "PERPLEXITY_API_KEY not set. Add it to the agent .env (key from https://www.perplexity.ai/settings/api)."
    payload = json.dumps({
        "model": "sonar",
        "messages": [{"role": "user", "content": query}],
        "return_citations": True,
    }).encode()
    req = urllib.request.Request(
        API_URL,
        data=payload,
        headers={
            "Authorization": f"Bearer {API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())
            content = data["choices"][0]["message"]["content"]
            citations = data.get("citations", [])
            if citations:
                content += "\n\nSources:\n" + "\n".join(f"- {c}" for c in citations[:5])
            model  = data.get("model", "sonar")
            _log_usage("perplexity", 1, "requests", {"model": model})
            return content
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        return f"Perplexity API error {e.code}: {body[:200]}"
    except Exception as e:
        return f"Search error: {e}"


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: handler.py <query>", file=sys.stderr)
        sys.exit(1)
    print(deep_web_search(" ".join(sys.argv[1:])))
