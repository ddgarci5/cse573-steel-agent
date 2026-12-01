"""ASU Voyager chat client (OpenAI-compatible). Key and base URL come from the gitignored .env; they are never printed or logged.

make_ask(model) returns ask(messages) -> {"response", "finish_reason", "completion_tokens", "prompt_tokens", "seconds"} as agent.extract expects.
Settings are the ones used for every saved run: temperature 0, seed 573, max_tokens 1000; Qwen is called with thinking off (see eval/system_c_pilot.py).
"""
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODELS = ["qwen38-27b", "gemma4-31b-it"]
THINKING_OFF = {"qwen38-27b": {"chat_template_kwargs": {"enable_thinking": False}}}
SEED, MAX_TOKENS, TEMPERATURE = 573, 1000, 0


class LLMUnavailable(RuntimeError):
    """Network or service failure (the app then suggests the saved-run replay)."""


def load_env(path=ROOT / ".env"):
    env = {}
    if not Path(path).exists():
        raise LLMUnavailable("no .env file with VOYAGER_BASE_URL / VOYAGER_API_KEY")
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _post(base, key, body, retries, timeout):
    req = urllib.request.Request(base.rstrip("/") + "/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    for attempt in range(retries):
        try:
            return json.load(urllib.request.urlopen(req, timeout=timeout))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(2 ** attempt * 2)
                continue
            raise LLMUnavailable(f"HTTP {e.code}: {e.read()[:200].decode('utf-8', 'replace')}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt < retries - 1:
                time.sleep(2 ** attempt * 2)
                continue
            raise LLMUnavailable(f"network error: {getattr(e, 'reason', e)}") from None


def make_ask(model, retries=6, timeout=900, max_tokens=MAX_TOKENS):
    env = load_env()
    base, key = env["VOYAGER_BASE_URL"], env["VOYAGER_API_KEY"]
    extra = THINKING_OFF.get(model, {})

    def ask(messages):
        t0 = time.time()
        d = _post(base, key, {"model": model, "messages": messages, "temperature": TEMPERATURE, "seed": SEED, "max_tokens": max_tokens, **extra}, retries, timeout)
        ch, m, u = d["choices"][0], d["choices"][0]["message"], d.get("usage") or {}
        return {"response": m.get("content") or "", "finish_reason": ch.get("finish_reason"), "completion_tokens": u.get("completion_tokens"),
                "prompt_tokens": u.get("prompt_tokens"), "seconds": round(time.time() - t0, 2)}
    return ask
