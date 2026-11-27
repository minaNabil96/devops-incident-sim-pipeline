"""
GigaChat (Sber) provider adapter.

GigaChat is the only permanently free, Russia-friendly option in the catalog:
individuals get a freemium allowance of 365M tokens for 12 months (250M Lite,
40M Pro, 25M Max, 50M Ultra) with no credit card, and the API is reachable
from Russia without a VPN. It also exposes an OpenAI-compatible endpoint, so
the rest of the client works unchanged.

Two things differ from the other catalog entries:

  * authentication is a short-lived OAuth token (30 minutes) exchanged from an
    "authorization key", so headers must be refreshed per request instead of
    being baked into the provider at construction time;
  * TLS is served by the Russian Trusted Root CA (НУЦ Минцифры), which is not
    in ``certifi``. The certificate is bundled under ``certs/`` and passed as
    the ``verify`` path for GigaChat requests only.

Environment variables (resolved by ``src.config.settings``):

  GIGACHAT_AUTHORIZATION_KEY   Base64 "client_id:client_secret" from Sber Studio
  GIGACHAT_CLIENT_ID           alternative: client id (key is derived)
  GIGACHAT_CLIENT_SECRET       alternative: client secret
  GIGACHAT_SCOPE               default GIGACHAT_API_PERS (individuals)
  GIGACHAT_MODEL               default GigaChat-2 (128K context, 8K output)
  GIGACHAT_BASE_URL            default https://api.giga.chat/v1
  GIGACHAT_CA_BUNDLE           override the bundled Russian Trusted Root CA
  GIGACHAT_VERIFY_SSL=false    opt out of verification (OS-level CA install)
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

import requests

# src/core/gigachat.py -> src/core -> src -> repository root
PROJECT_ROOT = Path(__file__).resolve().parents[2]

CA_BUNDLE = PROJECT_ROOT / "certs" / "russian_trusted_ca.pem"

TOKEN_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
DEFAULT_SCOPE = "GIGACHAT_API_PERS"
DEFAULT_MODEL = "GigaChat-2"
DEFAULT_BASE_URL = "https://api.giga.chat/v1"

# Refresh a minute before the documented 30-minute expiry.
_EXPIRY_MARGIN_S = 60
_FALLBACK_TTL_S = 25 * 60

_lock = threading.Lock()
_cache: dict[str, tuple[str, float]] = {}


class GigaChatAuthError(RuntimeError):
    """The authorization key was rejected or the token endpoint failed."""


def verify_setting() -> object:
    """
    Value for ``requests``' ``verify`` argument.

    Defaults to the bundled Russian Trusted Root CA. ``GIGACHAT_CA_BUNDLE``
    overrides the path; ``GIGACHAT_VERIFY_SSL=false`` disables verification
    for deployments that installed the CA at the OS level.
    """
    override = (os.getenv("GIGACHAT_CA_BUNDLE") or "").strip()
    if override:
        return override
    if (os.getenv("GIGACHAT_VERIFY_SSL") or "").strip().lower() in (
        "false",
        "0",
        "no",
        "off",
    ):
        return False
    if CA_BUNDLE.exists():
        return str(CA_BUNDLE)
    return True


def get_access_token(authorization_key: str, scope: str = DEFAULT_SCOPE) -> str:
    """Return a cached OAuth token, refreshing it when it is about to expire."""
    cache_key = f"{scope}:{authorization_key}"
    now = time.time()
    with _lock:
        token, expires_at = _cache.get(cache_key, ("", 0.0))
        if token and now < expires_at - _EXPIRY_MARGIN_S:
            return token

        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "RqUID": str(uuid.uuid4()),
            "Authorization": f"Basic {authorization_key}",
        }
        try:
            response = requests.post(
                TOKEN_URL,
                data={"scope": scope},
                headers=headers,
                timeout=(10, 30),
                verify=verify_setting(),
            )
        except requests.RequestException as exc:
            raise GigaChatAuthError(
                f"GigaChat token request failed: {type(exc).__name__}: {exc}. "
                f"If this is an SSL error, bundle the Russian Trusted Root CA "
                f"(certs/russian_trusted_ca.pem) or set GIGACHAT_VERIFY_SSL=false."
            ) from exc

        if response.status_code != 200:
            body = response.text[:300].replace("\n", " ")
            raise GigaChatAuthError(
                f"GigaChat rejected the authorization key (HTTP "
                f"{response.status_code}): {body}. Regenerate the key in Sber "
                f"Studio and set GIGACHAT_AUTHORIZATION_KEY."
            )

        try:
            data = response.json()
            token = str(data["access_token"])
        except (ValueError, KeyError, TypeError) as exc:
            raise GigaChatAuthError(
                "GigaChat token response did not contain access_token."
            ) from exc

        raw_expiry = float(data.get("expires_at") or 0)
        if raw_expiry > 0:
            # The API reports milliseconds since the epoch.
            expires_at = (
                raw_expiry / 1000.0 if raw_expiry > 1e11 else raw_expiry
            )
        else:
            expires_at = now + _FALLBACK_TTL_S

        _cache[cache_key] = (token, expires_at)
        return token


def headers_provider(authorization_key: str, scope: str = DEFAULT_SCOPE):
    """Return a callable producing fresh OpenAI-style auth headers."""

    def _headers() -> dict:
        return {
            "Authorization": f"Bearer {get_access_token(authorization_key, scope)}",
            "Content-Type": "application/json",
        }

    return _headers


def reset_token_cache() -> None:
    """Clear cached tokens (used by tests and after re-entering a credential)."""
    with _lock:
        _cache.clear()


__all__ = [
    "CA_BUNDLE",
    "DEFAULT_BASE_URL",
    "DEFAULT_MODEL",
    "DEFAULT_SCOPE",
    "GigaChatAuthError",
    "TOKEN_URL",
    "get_access_token",
    "headers_provider",
    "reset_token_cache",
    "verify_setting",
]
