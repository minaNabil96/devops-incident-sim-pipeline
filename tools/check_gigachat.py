"""
Verify a GigaChat (Sber) credential end-to-end.

Usage:
    python tools/check_gigachat.py
    python tools/check_gigachat.py --model GigaChat-2-Pro --prompt "Reply with OK"

Reads the credential through the same four-tier resolver as the app
(Streamlit secrets / .env / environment):
    GIGACHAT_AUTHORIZATION_KEY   or   GIGACHAT_CLIENT_ID + GIGACHAT_CLIENT_SECRET

It performs the two calls the pipeline makes:
  1. OAuth token exchange (30-minute token);
  2. one streamed chat completion, including the Russian Trusted Root CA.

Exit codes: 0 = working, 1 = API failure, 2 = no credential configured.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import requests  # noqa: E402

from src.config.settings import (  # noqa: E402
    _resolve_env_key,
    as_chat_completions_url,
)
from src.core.gigachat import (  # noqa: E402
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    DEFAULT_SCOPE,
    GigaChatAuthError,
    get_access_token,
    verify_setting,
)

INSTRUCTIONS = """
No GigaChat credential found.

1. Create a project at https://developers.sber.ru/studio with the
   GIGACHAT_API_PERS scope.
2. Copy the authorization key (Base64 client_id:client_secret).
3. Provide it in one of these places:
     - local .env:        GIGACHAT_AUTHORIZATION_KEY=<key>
     - shell:             $env:GIGACHAT_AUTHORIZATION_KEY="<key>"
     - Streamlit Cloud:   Settings -> Secrets -> GIGACHAT_AUTHORIZATION_KEY = "<key>"
   (or set GIGACHAT_CLIENT_ID + GIGACHAT_CLIENT_SECRET instead)
"""


def _resolve_credential() -> str:
    key = (_resolve_env_key("GIGACHAT_AUTHORIZATION_KEY") or "").strip()
    if key:
        return key
    client_id = (_resolve_env_key("GIGACHAT_CLIENT_ID") or "").strip()
    client_secret = (_resolve_env_key("GIGACHAT_CLIENT_SECRET") or "").strip()
    if client_id and client_secret:
        return base64.b64encode(
            f"{client_id}:{client_secret}".encode("utf-8")
        ).decode("ascii")
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="", help="override GIGACHAT_MODEL")
    parser.add_argument(
        "--prompt", default="Reply with exactly: OK", help="test prompt"
    )
    parser.add_argument("--max-tokens", type=int, default=64)
    args = parser.parse_args()

    key = _resolve_credential()
    if not key:
        print(INSTRUCTIONS)
        return 2

    scope = (_resolve_env_key("GIGACHAT_SCOPE") or DEFAULT_SCOPE).strip()
    model = (
        args.model
        or (_resolve_env_key("GIGACHAT_MODEL") or DEFAULT_MODEL).strip()
    )
    base_url = (
        _resolve_env_key("GIGACHAT_BASE_URL") or DEFAULT_BASE_URL
    ).strip()

    print(f"credential: <set, {len(key)} chars>  scope: {scope}")
    print(f"model: {model}  base: {base_url}")
    print(f"verify: {verify_setting()}")

    try:
        started = time.time()
        token = get_access_token(key, scope)
        print(f"[1/2] OAuth token OK ({len(token)} chars, {time.time() - started:.2f}s)")
    except GigaChatAuthError as exc:
        print(f"[1/2] OAuth FAILED: {exc}")
        return 1

    url = as_chat_completions_url(base_url)
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": args.prompt}],
        "max_tokens": args.max_tokens,
        "temperature": 0,
        "stream": True,
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    started = time.time()
    try:
        response = requests.post(
            url,
            headers=headers,
            json=payload,
            stream=True,
            timeout=(15, 120),
            verify=verify_setting(),
        )
    except Exception as exc:  # noqa: BLE001 - CLI reports the real reason
        print(f"[2/2] chat FAILED: {type(exc).__name__}: {exc}")
        return 1

    if response.status_code != 200:
        print(f"[2/2] chat FAILED: HTTP {response.status_code}")
        print(response.text[:500])
        return 1

    parts: list[str] = []
    finish = None
    for line in response.iter_lines():
        if not line:
            continue
        decoded = line.decode("utf-8", errors="replace")
        if not decoded.startswith("data: "):
            continue
        raw = decoded[6:].strip()
        if raw == "[DONE]":
            break
        try:
            chunk = json.loads(raw)
        except json.JSONDecodeError:
            continue
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            parts.append(delta.get("content") or "")
            finish = choice.get("finish_reason") or finish

    content = "".join(parts).strip()
    elapsed = time.time() - started
    print(f"[2/2] chat OK ({elapsed:.2f}s, finish_reason={finish})")
    print(f"reply: {content[:400] or '<empty>'}")
    return 0 if content else 1


if __name__ == "__main__":
    raise SystemExit(main())
