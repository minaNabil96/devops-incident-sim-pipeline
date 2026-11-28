"""
Configuration module for the DevOps Incident Simulation Pipeline.

Centralizes all runtime settings: API credentials, model parameters,
simulation defaults, and environment management.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from pydantic import BaseModel

from src.config.provider_catalog import (
    CATALOG,
    DEFAULT_BLOCKED_COUNTRIES,
    EXCLUDED_BY_POLICY,
)

# Resolve project root regardless of CWD
PROJECT_ROOT = Path(__file__).parent.parent.parent
load_dotenv(PROJECT_ROOT / ".env")


def _detect_environment() -> str:
    """Detect runtime environment: 'colab', 'streamlit', 'huggingface', or 'local'."""
    try:
        import google.colab  # noqa: F401
        return "colab"
    except ImportError:
        pass

    if os.environ.get("STREAMLIT_SERVER_PORT") or os.environ.get("STREAMLIT_SHARING_MODE"):
        return "streamlit"

    if os.environ.get("SPACE_ID"):  # Hugging Face Spaces
        return "huggingface"

    return "local"


def _resolve_env_key(name: str) -> str:
    """
    Resolve an API key through a four-tier fallback chain:
    1. Google Colab Secrets (if in Colab)
    2. Streamlit secrets (st.secrets) — covers Streamlit Cloud / HF Spaces
    3. .env file (loaded at import time)
    4. Environment variable
    """
    env = _detect_environment()

    # Tier 1: Colab Secrets
    if env == "colab":
        try:
            from google.colab import userdata
            key = userdata.get(name)
            if key:
                return key
        except Exception:
            pass

    # Tier 2: Streamlit secrets. On Streamlit Cloud, dashboard secrets are
    # exposed via st.secrets; env-var mirroring is not guaranteed, so read
    # st.secrets explicitly. Guarded so it never raises when Streamlit is
    # absent or no secrets file exists (bare CLI / pytest / Colab).
    try:
        import streamlit as st  # noqa: PLC0415

        if name in st.secrets:
            value = st.secrets[name]
            if value:
                # TOML lists (e.g. GEMINI_API_KEYS = ["a", "b"]) arrive as
                # list/tuple; join them so downstream comma-splitting works.
                if isinstance(value, (list, tuple)):
                    return ",".join(str(v) for v in value)
                return str(value)
    except Exception:
        pass

    # Tier 3: .env file (already loaded by load_dotenv) / Tier 4: env var
    return os.getenv(name) or ""


def _split_keys(raw: str) -> list[str]:
    """Split a comma/newline separated key list, preserving order."""
    return [k.strip() for k in str(raw).replace("\n", ",").split(",") if k.strip()]


def _resolve_api_keys() -> list[str]:
    """
    Resolve ALL Gemini API keys, de-duplicated and order-preserving.

    Sources: GEMINI_API_KEY (single) and GEMINI_API_KEYS (comma-separated or
    a TOML list in st.secrets). Every key is tried for every model before the
    chain moves on to the secondary providers.
    """
    keys: list[str] = []
    for name in ("GEMINI_API_KEY", "GEMINI_API_KEYS"):
        for key in _split_keys(_resolve_env_key(name)):
            if key not in keys:
                keys.append(key)
    return keys


def _resolve_api_key() -> str:
    """Resolve the primary provider key (first GEMINI_API_KEY)."""
    keys = _resolve_api_keys()
    return keys[0] if keys else ""


def _resolve_agentrouter_api_key() -> str:
    """Resolve the AgentRouter key (AGENTROUTER_API_KEY). Optional."""
    return _resolve_env_key("AGENTROUTER_API_KEY")


def _resolve_polza_api_key() -> str:
    """Resolve the Polza.AI key (POLZA_API_KEY). Optional, local profile only."""
    return _resolve_env_key("POLZA_API_KEY")


def _resolve_freellmapi_api_key() -> str:
    """
    Resolve the FreeLLMAPI unified key (FREELLMAPI_API_KEY). Optional.

    FreeLLMAPI (https://github.com/tashfeenahmed/freellmapi) is a self-hosted
    router that stacks ~87 free providers behind one OpenAI-compatible
    endpoint. Both spellings are accepted so the key works whether it is
    stored as FREELLMAPI_API_KEY or FREELMAPI_API_KEY.
    """
    return _resolve_env_key("FREELLMAPI_API_KEY") or _resolve_env_key(
        "FREELMAPI_API_KEY"
    )


def _resolve_fallback_api_key() -> str:
    """Resolve the fallback provider key (FALLBACK_API_KEY or ORCAROUTER_API_KEY)."""
    return _resolve_env_key("FALLBACK_API_KEY") or _resolve_env_key(
        "ORCAROUTER_API_KEY"
    )


class APIKeyResolution(BaseModel):
    """Secure API key resolution with three-tier fallback chain."""

    source: str = "auto"
    value: Optional[str] = None

    def resolve(self) -> str:
        if self.value:
            return self.value
        return _resolve_api_key()


def as_chat_completions_url(base_url: str) -> str:
    """
    Normalise a provider base URL to its chat-completions endpoint.

    Accepts both styles users copy from provider docs:
      - ``https://api.groq.com/openai/v1``            -> append ``/chat/completions``
      - ``https://api.groq.com/openai/v1/chat/completions`` -> unchanged
    A trailing slash is tolerated.
    """
    url = (base_url or "").strip().rstrip("/")
    if not url:
        return url
    if url.endswith("/chat/completions"):
        return url
    return f"{url}/chat/completions"


def _parse_extra_providers(raw: str) -> list[dict]:
    """
    Parse ``LLM_EXTRA_PROVIDERS`` (JSON list) into provider descriptors.

    Entries are OpenAI-compatible chat endpoints tried after the built-in
    tiers and before the generic fallback, e.g.::

        [
          {"name": "groq",
           "base_url": "https://api.groq.com/openai/v1",
           "model": "llama-3.3-70b-versatile",
           "api_key_env": "GROQ_API_KEY"},
          {"name": "freellmapi-2",
           "base_url": "http://10.0.0.5:3001/v1",
           "model": "auto",
           "api_key": "freellmapi-...",
           "reasoning": true}
        ]

    Malformed input is ignored rather than raising: a broken optional env var
    must never take the app down. ``api_key`` wins over ``api_key_env``; an
    entry whose key cannot be resolved is skipped.
    """
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(data, list):
        return []

    providers: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        base_url = str(item.get("base_url") or "").strip()
        model = str(item.get("model") or "").strip()
        if not base_url or not model:
            continue
        api_key = str(item.get("api_key") or "").strip()
        if not api_key and item.get("api_key_env"):
            api_key = _resolve_env_key(str(item["api_key_env"]).strip())
        if not api_key:
            continue
        providers.append(
            {
                "name": str(item.get("name") or "extra").strip() or "extra",
                "base_url": as_chat_completions_url(base_url),
                "model": model,
                "api_key": api_key,
                # Unknown models may be reasoning models: give them room.
                "reasoning": bool(item.get("reasoning", True)),
            }
        )
    return providers


def _resolve_catalog_providers(
    blocked_raw: str = "",
    disabled_raw: str = "",
) -> list[dict]:
    """
    Resolve the built-in cloud catalog into provider descriptors.

    Rules:
      - a keyless provider is always available (no secret needed);
      - a key-gated provider is included only when its env var is set;
      - providers whose operator country is blocked (``LLM_BLOCKED_COUNTRIES``,
        default ``IL``) are dropped, as is anything in ``EXCLUDED_BY_POLICY``;
      - ``LLM_DISABLE_PROVIDERS`` (comma-separated names) drops specific ones;
      - ``<PREFIX>_MODEL`` / ``<PREFIX>_BASE_URL`` override the defaults.

    An empty result is valid: the chain then continues with FreeLLMAPI, the
    extra gateways, AgentRouter and the generic fallback.
    """
    blocked_value = (blocked_raw or "").strip() or _resolve_env_key(
        "LLM_BLOCKED_COUNTRIES"
    )
    if not blocked_value.strip():
        blocked = set(DEFAULT_BLOCKED_COUNTRIES)
    elif blocked_value.strip().lower() in ("none", "off", "-"):
        blocked = set()
    else:
        blocked = {
            code.strip().upper()
            for code in blocked_value.split(",")
            if code.strip()
        }

    disabled_value = (disabled_raw or "").strip() or _resolve_env_key(
        "LLM_DISABLE_PROVIDERS"
    )
    disabled = {
        name.strip().lower()
        for name in disabled_value.split(",")
        if name.strip()
    }

    providers: list[dict] = []
    for entry in CATALOG:
        name = entry.name.lower()
        if name in EXCLUDED_BY_POLICY or name in disabled:
            continue
        if entry.country.upper() in blocked:
            continue

        api_key = ""
        if entry.env_key:
            api_key = _resolve_env_key(entry.env_key)
            # GigaChat also accepts the client id/secret pair directly; the
            # authorization key is just their Base64 encoding.
            if not api_key and entry.name == "gigachat":
                client_id = _resolve_env_key("GIGACHAT_CLIENT_ID")
                client_secret = _resolve_env_key("GIGACHAT_CLIENT_SECRET")
                if client_id and client_secret:
                    api_key = base64.b64encode(
                        f"{client_id}:{client_secret}".encode("utf-8")
                    ).decode("ascii")
            # A keyless entry may also accept an optional key that lifts its
            # anonymous limits, so only key-gated entries are skipped.
            if not api_key and not entry.keyless:
                continue

        base_url = _resolve_env_key(f"{entry.prefix}_BASE_URL") or entry.base_url
        if entry.account_env:
            account_id = _resolve_env_key(entry.account_env)
            if not account_id:
                continue
            base_url = base_url.replace("{account_id}", account_id)
        if "{account_id}" in base_url:
            continue

        providers.append(
            {
                "name": entry.name,
                "base_url": as_chat_completions_url(base_url),
                "model": _resolve_env_key(f"{entry.prefix}_MODEL") or entry.model,
                "api_key": api_key,
                "keyless": entry.keyless,
                "reasoning": entry.reasoning,
                "max_output_tokens": entry.max_output_tokens,
                "max_prompt_chars": entry.max_prompt_chars,
                "accepts_reasoning_effort": entry.accepts_reasoning_effort,
                # GigaChat needs an OAuth token exchange plus the Russian
                # Trusted Root CA; everything else is a static bearer key.
                "auth": "gigachat" if entry.name == "gigachat" else "",
                "scope": (
                    _resolve_env_key("GIGACHAT_SCOPE") or "GIGACHAT_API_PERS"
                )
                if entry.name == "gigachat"
                else "",
            }
        )
    return providers


class APIConfig(BaseModel):
    """Google Gemini API configuration (OpenAI-compatible endpoint)."""

    base_url: str = os.getenv(
        "GEMINI_BASE_URL",
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    )
    model: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    # Ordered Gemini models to attempt before the fallback provider. Google
    # retires Flash models quickly (2.5 -> 404) and the free tier grants a
    # separate daily quota per model, so a chain adds both resilience and
    # free capacity. GEMINI_MODEL is always tried first.
    #
    # Order: the two Flash-Lite models lead because the free tier grants them
    # the highest requests-per-day, which is what a 7-stage x N-run experiment
    # actually needs. Gemini 3.8 Flash stays third as the quality fallback for
    # the stages where Lite output is too thin.
    gemini_models: str = os.getenv(
        "GEMINI_MODELS",
        "gemini-3.1-flash-lite,gemini-3.8-flash",
    )
    max_tokens: int = 8192
    temperature: float = 0.1
    top_p: float = 0.9
    max_retries: int = 3
    timeout_s: int = 300
    # Optional override for thinking budget. When None, the LLM client
    # auto-selects "low" for Gemini 3.x reasoning models to keep content
    # within max_tokens. Set GEMINI_REASONING_EFFORT to force a value.
    reasoning_effort: Optional[str] = os.getenv("GEMINI_REASONING_EFFORT") or None
    # Gemini rejects requests from some regions with HTTP 400 ("User location
    # is not supported"). Set ENABLE_GEMINI=false to run the chain entirely on
    # the free aggregators below (local dev, or when the quota is spent).
    enable_gemini: bool = os.getenv("ENABLE_GEMINI", "true").lower() not in (
        "0",
        "false",
        "no",
    )

    # --- Runtime profile: cloud (default) or local -------------------------
    # The public Streamlit deployment is the *cloud* profile: Gemini Flash-Lite
    # leads, GigaChat is the Russian fallback. A workstation run sets
    # LLM_PROFILE=local and leads with Polza.AI's DeepSeek V4.1 Flash 1017.
    profile: str = (os.getenv("LLM_PROFILE") or "cloud").strip().lower()

    # --- Local profile: Polza.AI (OpenAI-compatible, works without a VPN) ---
    # https://polza.ai/api/v1 serves DeepSeek V4.1 Flash 1017. Only used when
    # LLM_PROFILE=local and POLZA_API_KEY is set, so the cloud app never
    # accidentally spends the paid balance.
    polza_base_url: str = as_chat_completions_url(
        os.getenv("POLZA_BASE_URL") or "https://polza.ai/api/v1"
    )
    polza_model: str = (
        os.getenv("POLZA_MODEL") or "deepseek/deepseek-v4.1-flash-1017"
    )
    enable_polza: bool = os.getenv("ENABLE_POLZA", "true").lower() not in (
        "0",
        "false",
        "no",
    )

    # --- Built-in cloud free-tier catalog ----------------------------------
    # curl-able OpenAI-compatible endpoints from awesome-free-llm-apis.
    # Keyless entries (OVHcloud, LLM7, Kilo) need no account at all, so a
    # fresh Streamlit Cloud deploy keeps working after Gemini's quota is
    # spent. Key-gated entries join only when their env var is present.
    enable_cloud_catalog: bool = os.getenv(
        "ENABLE_CLOUD_CATALOG", "true"
    ).lower() not in ("0", "false", "no")
    # Empty => LLM_BLOCKED_COUNTRIES, else the policy default ("IL").
    blocked_countries: str = ""
    # Comma-separated provider names to skip, e.g. "kilo,cohere".
    disabled_providers: str = ""

    # --- Secondary provider: FreeLLMAPI (free multi-provider router) --------
    # https://github.com/tashfeenahmed/freellmapi stacks dozens of free tiers
    # behind one OpenAI-compatible endpoint. Self-hosted by default, so
    # FREELLMAPI_BASE_URL must point at an instance the app can reach (a
    # public deployment for Streamlit Cloud, or http://localhost:3001/v1 for
    # a local run). The model "auto" lets FreeLLMAPI pick and fail over.
    freellmapi_base_url: str = as_chat_completions_url(
        os.getenv("FREELLMAPI_BASE_URL")
        or os.getenv("FREELMAPI_BASE_URL")
        or "http://localhost:3001/v1"
    )
    freellmapi_model: str = (
        os.getenv("FREELLMAPI_MODEL") or os.getenv("FREELMAPI_MODEL") or "auto"
    )
    enable_freellmapi: bool = os.getenv("ENABLE_FREELLMAPI", "true").lower() not in (
        "0",
        "false",
        "no",
    )

    # --- Extra OpenAI-compatible providers (JSON list) ----------------------
    # Any gateway (OpenRouter, Groq, Cerebras, a second FreeLLMAPI, vLLM ...)
    # can be added without code changes. See _parse_extra_providers.
    extra_providers: str = os.getenv("LLM_EXTRA_PROVIDERS", "")

    # --- Third provider: AgentRouter (DeepSeek) -----------------------------
    # OpenAI-compatible gateway exposing DeepSeek. Only used when
    # AGENTROUTER_API_KEY is present.
    agentrouter_base_url: str = os.getenv(
        "AGENTROUTER_BASE_URL",
        "https://agentrouter.org/v1/chat/completions",
    )
    agentrouter_model: str = os.getenv("AGENTROUTER_MODEL", "deepseek-v4-flash")

    # --- Fallback provider (used when Gemini and AgentRouter are exhausted/down) ---
    # Any OpenAI-compatible endpoint works. Defaults to OrcaRouter. The generic
    # FALLBACK_* names take precedence, so the fallback can be repointed at
    # another gateway (e.g. OpenRouter, Groq) without touching the code.
    fallback_base_url: str = (
        os.getenv("FALLBACK_BASE_URL")
        or os.getenv("ORCAROUTER_BASE_URL")
        or "https://api.orcarouter.ai/v1/chat/completions"
    )
    fallback_model: str = (
        os.getenv("FALLBACK_MODEL")
        or os.getenv("ORCAROUTER_MODEL")
        or "deepseek/deepseek-v4-flash-free"
    )
    enable_fallback: bool = os.getenv("ENABLE_LLM_FALLBACK", "true").lower() not in (
        "0",
        "false",
        "no",
    )

    key_resolution: APIKeyResolution = APIKeyResolution()

    @property
    def gemini_model_chain(self) -> list[str]:
        """Ordered, de-duplicated Gemini models to try before the fallback."""
        chain: list[str] = []
        for candidate in [self.model, *self.gemini_models.split(",")]:
            candidate = candidate.strip()
            if candidate and candidate not in chain:
                chain.append(candidate)
        return chain

    @property
    def extra_provider_list(self) -> list[dict]:
        """Parsed ``LLM_EXTRA_PROVIDERS`` entries (invalid ones dropped)."""
        return _parse_extra_providers(self.extra_providers)

    @property
    def catalog_provider_list(self) -> list[dict]:
        """Built-in free cloud providers that apply to this configuration."""
        if not self.enable_cloud_catalog:
            return []
        return _resolve_catalog_providers(
            self.blocked_countries, self.disabled_providers
        )


class SimulationDefaults(BaseModel):
    """Default scenario parameters matching Paper Table 4.1 (SPbETU 2026)."""

    application_type: str = "banking platform"
    application_name: str = "SecureBank Pro"
    service_name: str = "payment-gateway-service"
    tech_stack: str = "Python/FastAPI, PostgreSQL 14, Redis 7, Kubernetes 1.27"
    orchestration_platform: str = "Kubernetes 1.27 on AWS EKS"
    monitoring_tools: str = "Prometheus + Grafana + PagerDuty"
    severity_level: str = "critical"
    business_context: str = "regular hours"
    alert_count: str = "1"
    incident_trigger: str = "high error rate"
    engineer_level: str = "mid-level"
    teaching_mode: str = "socratic"
    investigation_scope: str = "full-stack"
    max_steps: str = "3"
    evidence_type: str = "logs + metrics"
    log_format: str = "JSON"
    evidence_lines: str = "15"
    clue_visibility: str = "subtle"
    analysis_depth: str = "deep"
    mitigation_horizon: str = "immediate"
    risk_tolerance: str = "low"
    include_rollback: str = "yes"
    code_style: str = "imperative"
    audience_type: str = "all"
    incident_status: str = "investigating"
    impact_duration: str = "28 minutes"
    max_words: int = 150
    communication_channel: str = "Slack #incidents"
    tone: str = "professional"
    postmortem_style: str = "Google SRE"
    action_items_count: int = 4
    include_metrics: str = "yes"
    blameless_mode: str = "strict"
    output_format: str = "Markdown"

    # NOTE: hidden_cause is intentionally NOT a default field.
    # It must be supplied by the caller at runtime.
