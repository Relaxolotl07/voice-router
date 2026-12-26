"""TypeSafe's Jev: a fast "System One" model that picks from options you give it (Choice), scores (Score) or answers
yes/no (Noul), and writes no text. Used by fastlane.py to pick the next computer-use action in one call.

The key is TYPESAFE_API_KEY (user environment), or C:\\Users\\Its4a\\.secrets\\typesafe.env (KEY=value lines). It is
never written anywhere by this code: not to logs, results, or errors.

    python jev.py --ping    one tiny request: latency and the model that answered
"""
from __future__ import annotations

import os, sys, time
from pathlib import Path

import httpx

URL = "https://api.typesafe.ai/v1/systemone"
MODEL = "jev-latest"
SECRETS = Path(r"C:\Users\Its4a\.secrets\typesafe.env")
_client: httpx.Client | None = None


def api_key() -> str | None:
    k = os.environ.get("TYPESAFE_API_KEY")
    if not k and sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as h:
                k = winreg.QueryValueEx(h, "TYPESAFE_API_KEY")[0]
        except OSError:
            k = None
    if not k and SECRETS.exists():
        for line in SECRETS.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "TYPESAFE_API_KEY" and value.strip():
                k = value.strip().strip('"').strip("'")
    return k or None


class JevError(RuntimeError):
    pass


def ask(state, questions: dict, model: str = MODEL, timeout: float = 10.0) -> dict:
    """One request: the state plus named questions; returns {"answers": ..., "model": ..., "usage": ..., "ms": ...}."""
    global _client
    key = api_key()
    if not key:
        raise JevError("no TYPESAFE_API_KEY (user environment or .secrets\\typesafe.env)")
    if _client is None:  # keep the connection warm: one TLS handshake, not one per step
        _client = httpx.Client(timeout=timeout, http2=False)
    t = time.perf_counter()
    try:
        r = _client.post(URL, json={"state": state, "model": model, "questions": questions},
                         headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as e:
        raise JevError(f"request failed: {type(e).__name__}") from None
    ms = round((time.perf_counter() - t) * 1000)
    if r.status_code != 200:
        raise JevError(f"HTTP {r.status_code}: {r.text[:300]}")
    out = r.json()
    out["ms"] = ms
    return out


if __name__ == "__main__":
    if "--ping" in sys.argv:
        for i in range(3):
            r = ask("The user says: open the settings, then turn on dark mode.",
                    {"first": {"type": "choice", "instructions": "What should happen first?",
                               "criteria": {"open_settings": None, "dark_mode": None, "nothing": None}}})
            a = r["answers"]["first"]
            print(f"{r['ms']} ms  {r['model']}  choice={a['choice']} confidence={a['confidence']:.2f}  tokens in={r['usage']['input_tokens']}")
