#!/usr/bin/env python3
"""
Probe which Gemini models the configured keys can actually reach.

Google answers HTTP 400 "User location is not supported" from some regions,
which looks like a key problem but is a network problem. Run this from a
supported region (or behind a VPN) to tell the two apart:

    python tools/probe_gemini.py
    python tools/probe_gemini.py --models gemini-3.5-flash-lite gemini-3.1-flash-lite

It lists the account's own models (filtered to flash/lite) and then sends one
16-token request per model, printing status, latency and usage. Keys are never
printed.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import requests

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.config.settings import APIConfig, _resolve_api_keys  # noqa: E402

DEFAULT_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    parser.add_argument("--timeout", type=float, default=90.0)
    args = parser.parse_args()

    keys = _resolve_api_keys()
    print(f"keys configured: {len(keys)}")
    if not keys:
        print("No GEMINI_API_KEY / GEMINI_API_KEYS found in .env or st.secrets.")
        return 2

    base = APIConfig().base_url.removesuffix("/openai/chat/completions")
    print(f"base: {base}")
    print(f"chain: {APIConfig().gemini_model_chain}\n")

    for index, key in enumerate(keys, 1):
        try:
            response = requests.get(
                f"{base}/models", params={"key": key, "pageSize": 200}, timeout=60
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[key {index}] models: error {exc!r}")
        else:
            if response.status_code != 200:
                print(f"[key {index}] models: HTTP {response.status_code} {response.text[:300]}")
            else:
                names = [
                    m.get("name", "").replace("models/", "")
                    for m in response.json().get("models", [])
                ]
                hits = sorted(
                    n for n in names if "flash" in n or "lite" in n
                )
                print(f"[key {index}] {len(names)} models; flash/lite: {hits[:20]}")

        for model in args.models:
            started = time.time()
            try:
                response = requests.post(
                    f"{base}/openai/chat/completions",
                    headers={"Authorization": f"Bearer {key}"},
                    json={
                        "model": model,
                        "messages": [
                            {"role": "user", "content": "Reply with exactly: OK"}
                        ],
                        "max_tokens": 16,
                    },
                    timeout=args.timeout,
                )
            except Exception as exc:  # noqa: BLE001
                print(f"[key {index}] {model}: error {exc!r}")
                continue

            elapsed = time.time() - started
            if response.status_code != 200:
                print(
                    f"[key {index}] {model}: HTTP {response.status_code} "
                    f"in {elapsed:.1f}s {response.text[:300]}"
                )
                continue

            body = response.json()
            text = (
                (body.get("choices") or [{}])[0].get("message", {}).get("content", "")
            )
            print(
                f"[key {index}] {model}: 200 in {elapsed:.1f}s "
                f"text={text[:30]!r} usage={body.get('usage', {})}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
