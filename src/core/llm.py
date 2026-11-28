"""
LLM Client for the Google Gemini API (OpenAI-compatible endpoint,
default model: gemini-3.8-flash).

Implements:
  - SSE streaming with live finish_reason capture
  - Truncation recovery (finish_reason == "length" or dropped stream)
  - Typed error classification (QuotaExhaustedError, LLMConfigError,
    TransientAPIError, ProviderAccessError) so callers can react appropriately
  - Exponential backoff with Retry-After header support for transients
  - Auto-continuation of truncated responses so stages are never partial
  - Provider fallback: when the primary Gemini endpoint is quota-exhausted
    or persistently failing, transparently retry against, in order, the
    built-in free cloud catalog (key-gated free tiers such as Groq, NVIDIA
    and OpenRouter when configured, then keyless Pollinations / OVHcloud /
    LLM7 / Kilo), FreeLLMAPI (a free multi-provider router), any extra
    OpenAI-compatible endpoints (LLM_EXTRA_PROVIDERS), AgentRouter (DeepSeek),
    and finally the OrcaRouter gateway. Every optional tier is enabled only
    when its key is configured; the keyless catalog needs no secret at all.
"""

from __future__ import annotations

import json
import random
import re
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Callable, Optional

import requests

from src.config.settings import (
    APIConfig,
    _resolve_agentrouter_api_key,
    _resolve_api_keys,
    _resolve_catalog_providers,
    _resolve_fallback_api_key,
    _resolve_freellmapi_api_key,
    _resolve_polza_api_key,
)
from src.core.gigachat import (
    GigaChatAuthError,
    headers_provider as gigachat_headers_provider,
    verify_setting as gigachat_verify_setting,
)


class QuotaExhaustedError(RuntimeError):
    """Daily / spend-based quota exhausted. Not recoverable within a session."""


class LLMConfigError(RuntimeError):
    """Bad request (400/403/404). Not retryable; check model name and key."""


class TransientAPIError(RuntimeError):
    """Transient API error (429 rate limit, 5xx). Retry with backoff."""

    def __init__(self, message: str, retry_after: Optional[float] = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class StreamDeadlineExceeded(requests.exceptions.Timeout):
    """
    A provider streamed tokens past the wall-clock deadline for one request.

    A read timeout only fires when the socket goes silent; a provider that
    emits a reasoning token every few seconds keeps the socket alive forever.
    TokenRouter's free DeepSeek did exactly that, so a stage could hang for
    hours without ever tripping ``timeout=(30, 300)``. Subclassing
    ``requests.Timeout`` lets the existing "park the provider and move on"
    branch handle it.
    """


class ProviderAccessError(RuntimeError):
    """
    The provider account is not entitled to the requested model.

    Not retryable: retrying the identical request fails forever. Raised for
    OrcaRouter's ``err_free_access_denied`` (the workspace owner has not
    linked an established GitHub account and has not added credits) and for
    ``err_free_prompt_cap`` (the request exceeded the free tier's per-request
    prompt-token ceiling).
    """


@dataclass
class LLMResponse:
    """Structured response from the LLM API."""
    content: str
    tokens_used: int
    model: str
    finish_reason: str
    attempt_count: int


@dataclass
class _Provider:
    """A single upstream endpoint (primary Gemini or fallback OrcaRouter)."""
    name: str
    base_url: str
    model: str
    headers: dict
    is_reasoning_model: bool
    # Reasoning models (e.g. DeepSeek) spend part of the token budget on
    # hidden reasoning_content before emitting any visible content. Scale the
    # requested budget up and enforce a floor so the visible answer is never
    # starved. 1.0 / 0 == no change.
    token_scale: float = 1.0
    token_floor: int = 0
    # Hard ceiling advertised by the provider (0 == unknown). Keeps a scaled
    # reasoning budget from exceeding a documented max_output_tokens.
    token_cap: int = 0
    # True for providers that accept anonymous requests (no Authorization).
    keyless: bool = False
    # Input ceiling of the anonymous tier in characters (0 == not enforced).
    # A prompt above it can only ever return 413, so the client skips the
    # provider without a request instead of wasting the tier's allowance.
    max_prompt_chars: int = 0
    # Dynamic auth (GigaChat): called per request to mint a fresh Bearer
    # header from a short-lived OAuth token. When set, ``headers`` is unused.
    headers_provider: Optional[Callable[[], dict]] = None
    # ``requests`` verify argument: True (system CA), a CA-bundle path, or
    # False. GigaChat passes the bundled Russian Trusted Root CA.
    verify: object = True
    # GigaChat rejects / ignores OpenAI's stream_options field.
    supports_stream_options: bool = True
    # True when the endpoint honours ``reasoning_effort``. Opt-in per provider:
    # some routers reject the field with HTTP 400.
    accepts_reasoning_effort: bool = False
    # ``time.monotonic()`` deadline until which the provider is skipped.
    # Set when the endpoint reports an error that cannot recover within the
    # run (quota exhausted, rejected key, silent stream), so later stages do
    # not spend a round-trip on a provider that is already known to be down.
    parked_until: float = 0.0

    def auth_headers(self) -> dict:
        """Headers for the next request, refreshing OAuth tokens as needed."""
        if self.headers_provider is not None:
            return self.headers_provider()
        return dict(self.headers)


_QUOTA_MARKERS = (
    "you exceeded your current quota",
    "resource_exhausted",
    "quota exceeded",
    "quota_exceeded",
    "insufficient_quota",
    "token allowance",
    "free limit reached",
    "daily limit",
    "billing details",
)

# Input-size failures: identical retries can never succeed, and the provider
# will often answer with a generic 5xx the caller would otherwise retry.
_INPUT_TOO_LONG_MARKERS = (
    "payload too large",
    "prompt too long",
    "context length",
    "maximum context",
    "too many tokens",
    "input is too long",
)


def _auth_headers(api_key: str) -> dict:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


def build_providers(config: APIConfig) -> list[_Provider]:
    """
    Build the ordered provider chain for ``config``.

    Order (each tier is skipped when it has no key / is disabled):
      1. Polza.AI — only for the local profile (LLM_PROFILE=local), leading
         with DeepSeek V4.1 Flash 1017 so a workstation run does not depend on
         a region-blocked provider
      2. Gemini models × keys (GEMINI_MODEL / GEMINI_MODELS / GEMINI_API_KEYS)
      3. Built-in free cloud catalog (GigaChat first for the cloud profile,
         then the other key-gated free tiers, then keyless Pollinations /
         OVHcloud / LLM7 / Kilo)
      4. FreeLLMAPI — free multi-provider router (FREELLMAPI_API_KEY)
      5. LLM_EXTRA_PROVIDERS — any extra OpenAI-compatible gateways
      6. AgentRouter (AGENTROUTER_API_KEY)
      7. Generic fallback (FALLBACK_API_KEY / ORCAROUTER_API_KEY)

    Separated from ``LLMClient.__init__`` so diagnostics can inspect (and
    probe) the exact chain a deployment would use.
    """
    providers: list[_Provider] = []

    # 0) Local profile: Polza.AI leads. The public deployment leaves
    # LLM_PROFILE unset, so it runs the cloud profile (Gemini Flash-Lite ->
    # GigaChat) and never spends the Polza balance.
    polza_key = _resolve_polza_api_key()
    if config.profile == "local" and config.enable_polza and polza_key:
        providers.append(
            _Provider(
                name="polza",
                base_url=config.polza_base_url,
                model=config.polza_model,
                headers=_auth_headers(polza_key),
                # DeepSeek V4.1 Flash emits hidden reasoning_content, so the
                # visible answer needs a larger budget (x3, min 8000).
                is_reasoning_model=True,
                token_scale=3.0,
                token_floor=8000,
            )
        )

    # 1) Primary: Gemini, ordered model-major — every key is tried for one
    # model before dropping to the next model, so the newest model is kept as
    # long as any key can still serve it.
    gemini_keys = _resolve_api_keys() if config.enable_gemini else []
    multi_key = len(gemini_keys) > 1
    for gemini_model in config.gemini_model_chain:
        for ki, key in enumerate(gemini_keys):
            providers.append(
                _Provider(
                    name="gemini" + (f"#{ki + 1}" if multi_key else ""),
                    base_url=config.base_url,
                    model=gemini_model,
                    headers=_auth_headers(key),
                    is_reasoning_model=gemini_model.startswith("gemini-3"),
                )
            )

    # 2) Built-in free cloud catalog: GigaChat first (the agreed fallback for
    # the cloud profile), then the other key-gated free tiers, then the
    # keyless endpoints that need no secret at all. This is what keeps a
    # Streamlit Cloud deployment alive after Gemini's daily quota is exhausted
    # — no self-hosting required.
    catalog_entries = (
        _resolve_catalog_providers(
            config.blocked_countries, config.disabled_providers
        )
        if config.enable_cloud_catalog
        else []
    )
    catalog_providers: list[_Provider] = []
    for entry in catalog_entries:
        # A keyless entry may still carry an optional key (Pollinations):
        # authenticate with it when present, otherwise go anonymous.
        api_key = entry.get("api_key") or ""
        anonymous = bool(entry["keyless"]) and not api_key
        is_gigachat = entry.get("auth") == "gigachat"
        catalog_providers.append(
            _Provider(
                name=entry["name"],
                base_url=entry["base_url"],
                model=entry["model"],
                headers=(
                    {"Content-Type": "application/json"}
                    if anonymous or is_gigachat
                    else _auth_headers(api_key)
                ),
                is_reasoning_model=bool(entry["reasoning"]),
                token_scale=3.0 if entry["reasoning"] else 1.0,
                token_floor=8000 if entry["reasoning"] else 0,
                token_cap=int(entry.get("max_output_tokens") or 0),
                keyless=anonymous,
                max_prompt_chars=(
                    int(entry.get("max_prompt_chars") or 0) if anonymous else 0
                ),
                headers_provider=(
                    gigachat_headers_provider(
                        api_key, entry.get("scope") or "GIGACHAT_API_PERS"
                    )
                    if is_gigachat
                    else None
                ),
                verify=gigachat_verify_setting() if is_gigachat else True,
                supports_stream_options=not is_gigachat,
                accepts_reasoning_effort=bool(
                    entry.get("accepts_reasoning_effort")
                ),
            )
        )
    # User-provided free keys are far more reliable than the anonymous
    # tiers (per-IP quotas are shared on Streamlit Cloud), so they are tried
    # first. Within the keyed group GigaChat leads (the cloud fallback);
    # ``sorted`` is stable, preserving CATALOG order otherwise.
    providers.extend(
        sorted(catalog_providers, key=lambda p: (p.keyless, p.name != "gigachat"))
    )

    # 3) FreeLLMAPI: stacks many free provider tiers behind one endpoint and
    # fails over internally, which is what removes the hard Gemini quota
    # ceiling. Its "auto" router can pick reasoning models (DeepSeek & co.),
    # which spend part of the budget on hidden reasoning — hence the scale.
    freellmapi_key = (
        _resolve_freellmapi_api_key() if config.enable_freellmapi else ""
    )
    if freellmapi_key:
        providers.append(
            _Provider(
                name="freellmapi",
                base_url=config.freellmapi_base_url,
                model=config.freellmapi_model,
                headers=_auth_headers(freellmapi_key),
                is_reasoning_model=True,
                token_scale=3.0,
                token_floor=8000,
            )
        )

    # 5) User-defined OpenAI-compatible endpoints (OpenRouter, Groq, a second
    # FreeLLMAPI instance, ...). Explicit configuration outranks the legacy
    # built-in secondary.
    for extra in config.extra_provider_list:
        providers.append(
            _Provider(
                name=extra["name"],
                base_url=extra["base_url"],
                model=extra["model"],
                headers=_auth_headers(extra["api_key"]),
                is_reasoning_model=bool(extra["reasoning"]),
                token_scale=3.0 if extra["reasoning"] else 1.0,
                token_floor=8000 if extra["reasoning"] else 0,
            )
        )

    # 6) Secondary: AgentRouter (DeepSeek), after every Gemini attempt.
    agentrouter_key = _resolve_agentrouter_api_key()
    if agentrouter_key:
        providers.append(
            _Provider(
                name="agentrouter",
                base_url=config.agentrouter_base_url,
                model=config.agentrouter_model,
                headers=_auth_headers(agentrouter_key),
                is_reasoning_model=True,
                token_scale=3.0,
                token_floor=8000,
            )
        )

    # 7) Fallback: OrcaRouter (or any gateway via FALLBACK_*).
    fallback_key = _resolve_fallback_api_key()
    if config.enable_fallback and fallback_key:
        providers.append(
            _Provider(
                name="orcarouter",
                base_url=config.fallback_base_url,
                model=config.fallback_model,
                headers=_auth_headers(fallback_key),
                # DeepSeek v4 is a reasoning model: it emits hidden
                # `reasoning_content` that consumes the token budget before
                # any visible `content`. OrcaRouter does not accept Gemini's
                # reasoning_effort field, so instead we enlarge the budget
                # (x3, min 8000) so the visible answer is never starved.
                is_reasoning_model=True,
                token_scale=3.0,
                token_floor=8000,
            )
        )

    return providers


def describe_provider_chain(config: Optional[APIConfig] = None) -> list[str]:
    """
    Human-readable provider chain labels (never includes key material).

    Returns an empty list when no provider is configured, so the UI can show
    a clear "nothing configured" hint instead of raising.
    """
    try:
        return LLMClient(config)._provider_labels()  # noqa: SLF001
    except ValueError:
        return []



class LLMClient:
    """
    HTTP client for the Google Gemini OpenAI-compatible API using SSE streaming.

    Implements a resilience chain:
    1. Primary request with configurable timeout
    2. Live finish_reason detection (does not assume "stop")
    3. Auto-continuation of truncated responses so stages are never saved partial
    4. Exponential backoff with Retry-After honor for transient 429/5xx
    5. Fail-fast (within a provider) on quota exhaustion and config errors
    6. Provider fallback: on quota exhaustion or exhausted retries against the
       primary (Gemini), switch to the OrcaRouter gateway if configured.
    """

    MAX_CONTINUATIONS = 4
    MAX_CONTINUATION_TOKENS = 28000
    MAX_BACKOFF_S = 60.0

    # Provider parking. A stage takes 2-20 s on a healthy provider, so a
    # round-trip spent on a dead one is pure latency: with six Gemini slots
    # (three models x two keys) an exhausted quota added ~6 requests to every
    # stage before GigaChat was even tried. Parking keeps the failure on the
    # first stage only.
    QUOTA_PARK_S = 1800.0
    AUTH_PARK_S = 3600.0
    TIMEOUT_PARK_S = 300.0

    # Wall-clock cap for a single streamed request. A read timeout only fires
    # when the socket goes silent, but a reasoning model that emits one
    # thinking token every few seconds keeps it alive indefinitely: TokenRouter
    # free DeepSeek held a stage for hours this way. The cap turns that into a
    # normal timeout, so the provider is parked and the chain moves on. 900 s
    # leaves room for a legitimate 6k-token stage plus thinking, while still
    # bounding a stage that would otherwise never return.
    STREAM_DEADLINE_S = 900.0

    def __init__(self, config: Optional[APIConfig] = None) -> None:
        self.config = config or APIConfig()

        self._providers = build_providers(self.config)
        if not self._providers:
            raise ValueError(
                "No LLM provider is configured. Set at least one of:\n"
                "  GEMINI_API_KEY / GEMINI_API_KEYS   (Google Gemini)\n"
                "  FREELLMAPI_API_KEY                 (free multi-provider router)\n"
                "  LLM_EXTRA_PROVIDERS                (JSON list of OpenAI-compatible endpoints)\n"
                "  AGENTROUTER_API_KEY                (DeepSeek gateway)\n"
                "  FALLBACK_API_KEY / ORCAROUTER_API_KEY\n"
                "Set them via Colab Secrets | Streamlit secrets | .env | environment."
            )

        # Backwards-compatible attribute: the first provider's headers were
        # exposed historically; keep it non-breaking for callers that read it.
        self.headers = dict(self._providers[0].headers)

        # Round-robin cursor for the keyless tier (see _ordered_providers).
        self._keyless_offset = 0

        print("  [llm] provider chain: " + " -> ".join(self._provider_labels()))

    @property
    def is_anonymous_only(self) -> bool:
        """True when every configured provider works without a key."""
        return bool(self._providers) and all(p.keyless for p in self._providers)

    def _provider_labels(self) -> list[str]:
        """Human-readable provider chain labels (never includes key material)."""
        labels: list[str] = []
        for p in self._providers:
            if p.name.startswith("gemini"):
                labels.append(f"{p.model}{p.name[len('gemini'):]}")
            elif p.keyless:
                labels.append(f"{p.model} ({p.name}, keyless)")
            else:
                labels.append(f"{p.model} ({p.name})")
        return labels

    @staticmethod
    def _error_summary(text: str, limit: int = 300) -> str:
        """
        Extract the provider's own ``error.message`` from an error body.

        Raw bodies (Gemini returns a JSON *array*, others an object) are noisy
        in a UI/console; the message is the part that explains the failure.
        """
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            data = None

        message = None
        if isinstance(data, list) and data:
            data = data[0]
        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict):
                message = error.get("message") or error.get("code")
            elif isinstance(error, str):
                message = error
            if not message:
                message = data.get("message")

        if isinstance(message, str) and message.strip():
            text = message.strip()
        return text.replace("\n", " ")[:limit]

    def probe_providers(
        self, timeout_s: int = 45, include_keyless: bool = False
    ) -> list[dict]:
        """
        Send one minimal request to every provider in the chain.

        This is the fastest way to answer "why is the app failing?" in a
        deployment whose logs are not visible: it separates a bad key (401),
        a geo/entitlement block (400/403), and an exhausted quota (429) per
        provider. Never raises; every failure is reported in the result.

        Keyless tiers are skipped by default: their free allowance is
        per-IP and shared on Streamlit Cloud, so a probe can consume the
        last request the app itself needs.
        """
        results: list[dict] = []
        for provider in self._providers:
            entry: dict = {
                "name": provider.name,
                "model": provider.model,
                "url": provider.base_url,
                "ok": False,
                "status": None,
                "detail": "",
                "keyless": provider.keyless,
            }
            if provider.keyless and not include_keyless:
                entry["ok"] = None
                entry["skipped"] = (
                    "keyless tier (per-IP free quota) — not probed; "
                    "it can still serve the run"
                )
                results.append(entry)
                continue
            payload = {
                "model": provider.model,
                "messages": [
                    {"role": "user", "content": "Reply with the single word OK."}
                ],
                "max_tokens": 8,
                "temperature": 0,
                "stream": False,
            }
            try:
                response = requests.post(
                    provider.base_url,
                    headers=provider.auth_headers(),
                    json=payload,
                    timeout=(10, timeout_s),
                    verify=provider.verify,
                )
                entry["status"] = response.status_code
                entry["ok"] = response.status_code == 200
                if not entry["ok"]:
                    entry["detail"] = self._error_summary(response.text)
            except Exception as exc:  # noqa: BLE001 - diagnostics must not raise
                entry["detail"] = f"{type(exc).__name__}: {exc}"
            results.append(entry)
        return results

    def _base_payload(self, provider: _Provider, max_new_tokens: int) -> dict:
        payload = {
            "model": provider.model,
            "max_tokens": self._provider_token_budget(provider, max_new_tokens),
            "temperature": self.config.temperature,
            "top_p": self.config.top_p,
            "stream": True,
        }
        if provider.supports_stream_options:
            # Ask for a real usage summary in the final SSE chunk so token
            # counts reflect the provider's own accounting rather than a
            # per-chunk proxy (which reads 0 when content arrives in one chunk).
            payload["stream_options"] = {"include_usage": True}
        effort = self._reasoning_effort(provider)
        if effort:
            payload["reasoning_effort"] = effort
        return payload

    @staticmethod
    def _provider_token_budget(provider: _Provider, max_new_tokens: int) -> int:
        """Scale the requested output budget for reasoning-heavy providers.

        DeepSeek and similar models spend part of ``max_tokens`` on hidden
        reasoning before any visible content, so a budget sized for a
        non-reasoning model can be fully consumed by thinking and return an
        empty answer. Scaling up (and applying a floor) keeps the visible
        answer from being starved.
        """
        scaled = int(max_new_tokens * max(provider.token_scale, 1.0))
        budget = max(scaled, provider.token_floor, max_new_tokens)
        if provider.token_cap > 0:
            budget = min(budget, provider.token_cap)
        return budget

    def _reasoning_effort(self, provider: _Provider) -> Optional[str]:
        """Best-effort thinking reduction for reasoning models.

        Lowering reasoning effort frees output budget for actual content,
        which reduces how often truncation recovery is triggered. Applied to
        Gemini 3.x and to ``gpt-oss`` models (the keyless OVH/LLM7 tier):
        both accept the field. Any provider that rejects it with HTTP 400 is
        retried automatically without it by ``_post_stream``.
        """
        model = provider.model.lower()
        if provider.accepts_reasoning_effort:
            if self.config.reasoning_effort is not None:
                return self.config.reasoning_effort or None
            return "low"
        if not (model.startswith("gemini-3") or "gpt-oss" in model):
            return None
        if self.config.reasoning_effort is not None:
            return self.config.reasoning_effort or None
        return "low"

    # Anonymous tiers get a shorter read timeout than keyed providers: a
    # stalled free endpoint must not hold a stage for the full configured
    # 5-minute timeout when the next tier could answer in seconds.
    KEYLESS_READ_TIMEOUT_S = 120

    def _request_timeout(self, provider: _Provider) -> tuple[int, int]:
        """(connect, read) timeout for one request to ``provider``."""
        read = self.config.timeout_s
        if provider.keyless:
            read = min(read, self.KEYLESS_READ_TIMEOUT_S)
        return (30, read)

    def _post_stream(self, provider: _Provider, payload: dict):
        """POST + classify. Returns (content, finish_reason, saw_done, tokens)."""
        response = requests.post(
            provider.base_url,
            headers=provider.auth_headers(),
            json=payload,
            stream=True,
            timeout=self._request_timeout(provider),
            verify=provider.verify,
        )

        if response.status_code == 200:
            return self._consume_stream(response, self.STREAM_DEADLINE_S)

        full_body = response.text
        body = full_body[:300].replace("\n", " ")
        error_code, error_reason = self._parse_error_meta(full_body)
        retry_after = self._parse_retry_after(response.headers.get("Retry-After"))

        if response.status_code == 400 and payload.get("reasoning_effort"):
            clean = {k: v for k, v in payload.items() if k != "reasoning_effort"}
            self._log_status(-1, "400 retrying without reasoning_effort")
            response = requests.post(
                provider.base_url,
                headers=provider.auth_headers(),
                json=clean,
                stream=True,
                timeout=self._request_timeout(provider),
                verify=provider.verify,
            )
            if response.status_code == 200:
                return self._consume_stream(response, self.STREAM_DEADLINE_S)
            full_body = response.text
            body = full_body[:300].replace("\n", " ")
            error_code, error_reason = self._parse_error_meta(full_body)

        # Input-size failures are permanent for this prompt: retrying the
        # identical body can never succeed, so move to the next provider with
        # a message that explains what to do.
        lowered_body = full_body.lower()
        if response.status_code == 413 or any(
            marker in lowered_body for marker in _INPUT_TOO_LONG_MARKERS
        ):
            raise ProviderAccessError(
                f"The prompt is too long for {provider.name} "
                f"({provider.model}): {body}. Late simulation stages inject "
                f"every earlier output, which outgrows the anonymous free "
                f"tiers. Add a free API key for this provider or a keyed tier "
                f"such as GROQ_API_KEY to handle long-context stages."
            )

        # OrcaRouter free-tier entitlement: permanent, retrying cannot help.
        if (
            error_reason == "err_free_access_denied"
            or "err_free_access_denied" in full_body
            or "not available to this account" in body.lower()
        ):
            raise ProviderAccessError(
                f"{provider.model} is not available to this account yet. "
                f"OrcaRouter free models require the workspace owner to link an "
                f"established GitHub account in the profile settings (a newly "
                f"created GitHub account does not qualify yet), or to add "
                f"credits. See https://docs.orcarouter.ai/routing/free-models. "
                f"Server said: {body}"
            )

        # OrcaRouter free-tier per-request prompt cap: retrying the identical
        # (oversized) prompt fails forever, so fail fast with guidance.
        if error_reason == "err_free_prompt_cap" or "err_free_prompt_cap" in full_body:
            raise ProviderAccessError(
                f"The request exceeded the OrcaRouter free-tier per-request "
                f"prompt cap for {provider.model} (long context: free requests "
                f"carry a small prompt-token ceiling). Shorten the injected "
                f"prior-stage context, use the paid base model, or raise the "
                f"account tier. Server said: {body}"
            )

        if response.status_code == 429:
            if any(marker in body.lower() for marker in _QUOTA_MARKERS):
                raise QuotaExhaustedError(
                    f"Daily / spend quota exhausted for {provider.model}. "
                    f"The free-tier allowance is used up; wait for the daily "
                    f"quota to reset or upgrade the plan. Server said: {body}"
                )
            raise TransientAPIError(
                f"HTTP 429: {body}", retry_after=retry_after
            )

        # 401/403 are authentication/authorisation failures — retrying the
        # identical request cannot succeed, so fail fast and let the chain
        # move to the next provider (a 401 is common when a secondary
        # provider's key is missing, wrong, or blocked).
        if response.status_code in (400, 401, 403, 404):
            if "user location is not supported" in full_body.lower():
                raise ProviderAccessError(
                    "Google Gemini rejects requests from this location (HTTP 400 "
                    "'User location is not supported for the API use'). The "
                    "Gemini API is not available in every region. Run from a "
                    "supported region (e.g. the Streamlit Cloud deployment), "
                    "use a VPN, or point GEMINI_BASE_URL at a supported proxy. "
                    f"Server said: {body}"
                )
            raise LLMConfigError(
                f"HTTP {response.status_code}: {body}. Check the model name "
                f"and API key permissions."
            )

        raise TransientAPIError(
            f"HTTP {response.status_code}: {body}", retry_after=retry_after
        )

    @staticmethod
    def _parse_error_meta(text: str) -> tuple[Optional[str], Optional[str]]:
        """Extract (error.code, error.metadata.reason) from a JSON error body."""
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return None, None
        if not isinstance(data, dict):
            return None, None
        error = data.get("error")
        if not isinstance(error, dict):
            return None, None
        code = error.get("code")
        metadata = error.get("metadata")
        reason = metadata.get("reason") if isinstance(metadata, dict) else None
        return (
            code if isinstance(code, str) else None,
            reason if isinstance(reason, str) else None,
        )

    @staticmethod
    def _parse_retry_after(value: Optional[str]) -> Optional[float]:
        """Parse a Retry-After header (seconds or HTTP-date) to a float."""
        if not value:
            return None
        try:
            return max(0.0, float(value))
        except ValueError:
            try:
                target = parsedate_to_datetime(value)
                if target is None:
                    return None
                return max(0.0, target.timestamp() - time.time())
            except (TypeError, ValueError, OverflowError):
                return None

    @staticmethod
    def _consume_stream(
        response: requests.Response,
        deadline_s: float = 900.0,
    ) -> tuple[str, Optional[str], bool, int, bool]:
        """
        Drain an SSE stream, returning:
          (content, finish_reason, saw_done, tokens_received, saw_reasoning)

        ``saw_done`` is False when the connection ends before the ``[DONE]``
        marker, which is the signature of a silently dropped stream.
        ``saw_reasoning`` is True when the provider emitted hidden
        ``reasoning_content`` (reasoning models such as DeepSeek), which is
        relevant when the visible ``content`` is empty because the token
        budget was consumed by thinking.

        ``deadline_s`` bounds the whole drain by wall-clock time. Without it a
        provider that trickles reasoning tokens keeps the socket from ever
        timing out; ``StreamDeadlineExceeded`` is a ``requests.Timeout`` so the
        caller parks the provider and falls through to the next tier.
        """
        collected: list[str] = []
        finish_reason: Optional[str] = None
        saw_done = False
        saw_reasoning = False
        chunk_count = 0
        usage_tokens: Optional[int] = None
        started = time.monotonic()

        for line in response.iter_lines():
            if not line:
                continue

            elapsed = time.monotonic() - started
            if elapsed > deadline_s:
                response.close()
                raise StreamDeadlineExceeded(
                    f"stream exceeded its {deadline_s:.0f}s wall-clock deadline "
                    f"after {elapsed:.0f}s ({len(collected)} content chunks, "
                    f"{'reasoning only' if saw_reasoning and not collected else 'partial content'})"
                )

            decoded = line.decode("utf-8", errors="replace")
            if not decoded.startswith("data: "):
                continue

            raw = decoded[6:]

            if raw.strip() == "[DONE]":
                saw_done = True
                break

            try:
                chunk = json.loads(raw)

                # Usage summary (final chunk when include_usage is set). Some
                # providers send a usage-only chunk with an empty choices list.
                usage = chunk.get("usage")
                if isinstance(usage, dict):
                    ct = usage.get("completion_tokens")
                    if isinstance(ct, int) and ct >= 0:
                        usage_tokens = ct

                choices = chunk.get("choices") or []
                if not choices:
                    continue
                choice = choices[0]
                delta = choice.get("delta") or {}
                # Reasoning models (DeepSeek) stream hidden thinking in a
                # separate reasoning_content field before the visible answer.
                if delta.get("reasoning_content") or delta.get("reasoning"):
                    saw_reasoning = True
                content_piece = delta.get("content", "")
                if content_piece:
                    collected.append(content_piece)
                    chunk_count += 1
                fr = choice.get("finish_reason")
                if fr:
                    finish_reason = fr
            except (json.JSONDecodeError, KeyError, IndexError, TypeError):
                continue

        content = "".join(collected)
        # Prefer the provider's reported completion tokens; fall back to the
        # per-chunk count, and finally to a rough word estimate so a non-empty
        # response never reports 0 tokens.
        if usage_tokens is not None and usage_tokens > 0:
            tokens_received = usage_tokens
        elif chunk_count > 0:
            tokens_received = chunk_count
        else:
            tokens_received = len(content.split()) if content.strip() else 0

        return content, finish_reason, saw_done, tokens_received, saw_reasoning

    def _is_truncated(self, finish_reason: Optional[str], saw_done: bool) -> bool:
        """True when the model hit its token cap or the stream was cut off."""
        if finish_reason == "length":
            return True
        if finish_reason is None and not saw_done:
            return True
        return False

    @staticmethod
    def _looks_incomplete(content: str) -> bool:
        """
        Conservative structural check for output that was cut off even though
        the stream reported ``stop`` (Gemini sometimes truncates mid-JSON or
        mid-code-fence while still ending the stream cleanly).
        """
        if not content:
            return False
        stripped = content.rstrip()
        if not stripped:
            return False

        # Unclosed triple-backtick code fence (e.g. remediation bash block).
        if stripped.count("```") % 2 != 0:
            return True
        # Unbalanced JSON-ish braces / brackets (Alert payload, RCA artifacts).
        if stripped.count("{") > stripped.count("}"):
            return True
        if stripped.count("[") > stripped.count("]"):
            return True
        # Unbalanced double quotes on the LAST line, JSON-style: a truncated value
        # like `"description": "HTTP 5xx error rate for payment-gateway-``.
        # Only applies when the line looks like JSON (has a `": ` key/value
        # separator), ignoring escaped quotes to avoid false positives.
        last_line = stripped.rsplit("\n", 1)[-1]
        unescaped = last_line.replace('\\"', "")
        if unescaped.count('"') % 2 != 0 and ('": "' in last_line or '": ' in last_line):
            return True
        # Response ends on a dangling continuation token.
        if stripped.endswith((",", ":", "-", "--", "\\", "|", "| ", ">")):
            return True
        return False

    @staticmethod
    def _strip_preamble(text: str) -> str:
        """
        Remove a leading planning-outline block that reasoning models
        occasionally emit as real content before the actual answer
        (e.g. ``), Stage 1 (Alert), ... 6. Refine Markdown Formatting: ...``
        followed by the first real ``#`` heading). Only triggers on
        outline-looking text so legitimate intros are never damaged.
        """
        if not text:
            return text
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if re.match(r"^#{1,6}\s", line):
                prefix = "\n".join(lines[:i]).strip()
                if not prefix or len(prefix) > 700:
                    return text
                outline = re.search(r"^\d+\.\s*\*\*", prefix, flags=re.M)
                stage_recap = ") Stage " in prefix
                if outline or stage_recap:
                    return "\n".join(lines[i:])
                return text
        return text

    def _backoff_delay(
        self, attempt: int, retry_after: Optional[float]
    ) -> float:
        """Compute the next retry delay (seconds), honoring Retry-After."""
        if retry_after is not None and retry_after > 0:
            return min(retry_after, self.MAX_BACKOFF_S)
        base = min(2 ** max(0, attempt - 1), self.MAX_BACKOFF_S)
        return base + random.uniform(0, 1)

    def generate(
        self,
        prompt: str,
        max_new_tokens: int = 3000,
        max_retries: Optional[int] = None,
    ) -> LLMResponse:
        """
        Generate a completion via the Google Gemini OpenAI-compatible API
        with SSE streaming.

        Collects incremental token deltas over Server-Sent Events,
        bypassing long-generation timeouts.

        If the stream reports truncation (``finish_reason == "length"`` or a
        dropped stream), issue continuation calls that resume exactly where
        the previous response stopped, up to ``MAX_CONTINUATIONS`` times,
        so the returned content is always a complete stage output.

        Quota-exhaustion and configuration errors are surfaced immediately
        without burning retries; transient 429/5xx responses use
        exponential backoff and honor ``Retry-After`` headers.

        Post-processes reasoning model leakage (<think>...</think> tags)
        via regex sanitization.
        """
        max_retries = max_retries or self.config.max_retries
        provider_failures: list[str] = []
        providers = self._ordered_providers()

        for index, provider in enumerate(providers):
            is_last = index == len(providers) - 1
            try:
                response = self._generate_with_provider(
                    provider, prompt, max_new_tokens, max_retries
                )
                # Round-robin across the OVH models: their limits are per-IP
                # *per model*, so spreading stages over the three models keeps
                # each one under its requests-per-minute allowance.
                if provider.name.startswith("ovh"):
                    self._keyless_offset += 1
                return response
            except (
                QuotaExhaustedError,
                LLMConfigError,
                ProviderAccessError,
                RuntimeError,
            ) as exc:
                provider_failures.append(f"{provider.name} [{provider.model}]: {exc}")
                # Remember the failure so the next stage starts below it.
                # Quota exhaustion and rejected credentials are per-account,
                # not per-prompt: retrying them costs seconds on every call
                # and nothing else.
                if isinstance(exc, QuotaExhaustedError):
                    self._park(provider, self.QUOTA_PARK_S, "quota exhausted")
                elif isinstance(exc, (LLMConfigError, ProviderAccessError)):
                    self._park(provider, self.AUTH_PARK_S, type(exc).__name__)
                if is_last:
                    detail = "\n".join(f"  - {f}" for f in provider_failures)
                    # Preserve the exception type (callers branch on it) while
                    # surfacing EVERY provider's failure — otherwise the last
                    # provider's error hides why the earlier ones failed.
                    raise type(exc)(
                        f"All {len(providers)} LLM providers failed:\n{detail}"
                    ) from exc
                self._log_status(
                    -1,
                    f"{provider.name} [{provider.model}] failed "
                    f"({type(exc).__name__}); falling back to "
                    f"{providers[index + 1].name} "
                    f"[{providers[index + 1].model}]",
                )

        raise RuntimeError("No LLM providers configured")

    def _park(self, provider: _Provider, seconds: float, reason: str) -> None:
        """Skip ``provider`` for the next ``seconds`` (see the class constants)."""
        provider.parked_until = time.monotonic() + seconds
        print(
            f"  [chain] parked {provider.name} [{provider.model}] "
            f"for {int(seconds)} s ({reason})"
        )

    def _active_providers(self) -> list[_Provider]:
        """Providers not parked by an earlier failure in this session."""
        now = time.monotonic()
        active = [p for p in self._providers if p.parked_until <= now]
        if not active:
            # Everything is parked. Fail over to a full sweep instead of
            # raising before a single request: quotas reset, keys are fixed,
            # and a dead run is worse than one extra probe.
            for provider in self._providers:
                provider.parked_until = 0.0
            return list(self._providers)
        return active

    def _ordered_providers(self) -> list[_Provider]:
        """
        Return the chain with the OVH models rotated by one position.

        Providers parked after a quota/auth/timeout failure are removed: the
        remaining stages must start where the previous one actually succeeded
        instead of re-probing a known-dead endpoint.

        OVHcloud's anonymous tier allows 2 requests/minute per IP **per
        model**, so always starting at the same model wastes stages on a 429
        while the others are idle. Only the OVH group is rotated: Pollinations
        (a single endpoint with its own 45 s cooldown) stays first, and the
        keyed providers keep their configured priority.
        """
        providers = self._active_providers()
        ovh_indexes = [
            i for i, p in enumerate(providers) if p.name.startswith("ovh")
        ]
        if len(ovh_indexes) > 1:
            ovh = [providers[i] for i in ovh_indexes]
            offset = self._keyless_offset % len(ovh)
            rotated = ovh[offset:] + ovh[:offset]
            for index, provider in zip(ovh_indexes, rotated):
                providers[index] = provider
        return providers

    def _generate_with_provider(
        self,
        provider: _Provider,
        prompt: str,
        max_new_tokens: int,
        max_retries: int,
    ) -> LLMResponse:
        """Run the full retry + continuation loop against one provider."""
        failures: list[str] = []
        # Anonymous tiers are rate-limited per IP and shared on hosted
        # platforms: retrying a 429 immediately only burns time, so give them
        # a single attempt and move to the next provider.
        attempt_limit = 1 if provider.keyless else max_retries

        # Input ceiling of the anonymous tier: a too-long prompt is always a
        # 413, so skip the tier instead of spending a request on it. Late
        # stages inject every earlier output and outgrow these caps.
        if provider.max_prompt_chars and len(prompt) > provider.max_prompt_chars:
            raise LLMConfigError(
                f"prompt is {len(prompt):,} characters, above the "
                f"{provider.max_prompt_chars:,}-character anonymous cap of "
                f"{provider.name}. The provider would reject it with HTTP 413. "
                f"Add a free API key for this provider (or a keyed tier such "
                f"as GROQ_API_KEY) to handle long-context stages."
            )

        for attempt in range(1, attempt_limit + 1):
            try:
                payload = self._base_payload(provider, max_new_tokens)
                payload["messages"] = [{"role": "user", "content": prompt}]

                content, finish_reason, saw_done, tokens_received, saw_reasoning = (
                    self._post_stream(provider, payload)
                )
                content = self._strip_reasoning(content).strip()

                # Reasoning-model starvation: the model spent the whole token
                # budget on hidden reasoning_content and never emitted a visible
                # answer (empty content, truncated by length). Retry once with a
                # much larger budget so the answer has room to be produced.
                budget = max_new_tokens
                if (
                    not content
                    and saw_reasoning
                    and finish_reason == "length"
                    and attempt < attempt_limit
                ):
                    self._log_status(
                        attempt,
                        f"{provider.name}: reasoning consumed budget, "
                        f"no visible content; retrying with larger budget",
                    )
                    failures.append("reasoning starved content")
                    budget = min(max_new_tokens * 4, self.MAX_CONTINUATION_TOKENS)
                    payload = self._base_payload(provider, budget)
                    payload["messages"] = [{"role": "user", "content": prompt}]
                    content, finish_reason, saw_done, tokens_received, saw_reasoning = (
                        self._post_stream(provider, payload)
                    )
                    content = self._strip_reasoning(content).strip()

                # Continuation loop: recover from token-cap / dropped-stream
                # truncation until the response ends cleanly or we hit limits.
                continuations = 0
                while (
                    (self._is_truncated(finish_reason, saw_done)
                     or self._looks_incomplete(content))
                    and continuations < self.MAX_CONTINUATIONS
                    and content
                    and tokens_received < self.MAX_CONTINUATION_TOKENS
                ):
                    tail = content[-1500:]
                    messages = [
                        {"role": "user", "content": prompt},
                        {"role": "assistant", "content": tail},
                        {
                            "role": "user",
                            "content": (
                                "The previous assistant message was cut off. "
                                "Continue writing exactly where it stopped. "
                                "Do not repeat text, do not summarize, do not "
                                "add a preamble. Continue the content directly."
                            ),
                        },
                    ]
                    cont_payload = self._base_payload(provider, budget)
                    cont_payload["messages"] = messages

                    cont_content, finish_reason, saw_done, cont_tokens, _ = (
                        self._post_stream(provider, cont_payload)
                    )
                    cont_content = self._strip_reasoning(cont_content).strip()
                    if not cont_content:
                        break

                    content = f"{content}\n{cont_content}".strip()
                    tokens_received += cont_tokens
                    continuations += 1

                # Guard against intentionally empty responses
                if not content and attempt < attempt_limit:
                    self._log_status(attempt, 0, empty=True)
                    failures.append("empty response")
                    time.sleep(self._backoff_delay(attempt, None))
                    continue

                return LLMResponse(
                    content=self._strip_preamble(content),
                    tokens_used=tokens_received,
                    model=provider.model,
                    finish_reason=finish_reason or "stop",
                    attempt_count=attempt,
                )

            except (QuotaExhaustedError, LLMConfigError, ProviderAccessError):
                raise
            except GigaChatAuthError as exc:
                # A rejected authorization key cannot recover by retrying:
                # fail this provider fast and let the chain move on.
                raise ProviderAccessError(str(exc)) from exc
            except TransientAPIError as exc:
                delay = self._backoff_delay(attempt, exc.retry_after)
                if attempt < attempt_limit:
                    self._log_status(
                        attempt, f"transient ({exc}); waiting {delay:.1f}s"
                    )
                    time.sleep(delay)
                else:
                    # Anonymous tiers get one attempt: log the reason without
                    # pretending a retry is coming.
                    self._log_status(
                        attempt,
                        f"transient ({exc}); no retry on an anonymous tier",
                    )
                failures.append(str(exc))
            except requests.exceptions.Timeout:
                # A read timeout means the stream went silent for the whole
                # timeout window (300 s by default). Repeating that two more
                # times costs 10+ minutes before the chain reaches a healthy
                # provider, which is exactly what users see as "it hangs".
                print(
                    f"  [retry] Attempt {attempt}: API timeout - "
                    "moving to the next provider"
                )
                failures.append("timeout")
                self._park(provider, self.TIMEOUT_PARK_S, "read timeout")
                break
            except Exception as exc:
                self._log_status(attempt, f"error:{exc!r}")
                failures.append(f"error:{exc!r}")
                if attempt < attempt_limit:
                    time.sleep(self._backoff_delay(attempt, None))

        raise RuntimeError(
            f"LLM call failed after {attempt_limit} attempts "
            f"(provider={provider.name}, url={provider.base_url}, "
            f"model={provider.model}): {failures}"
        )

    @staticmethod
    def _strip_reasoning(text: str) -> str:
        """Remove internal monologue tags from reasoning model outputs."""
        return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()

    def _log_status(self, attempt: int, status: str | int, empty: bool = False) -> None:
        suffix = " (empty response)" if empty else ""
        print(f"  [retry] Attempt {attempt}: API {status}{suffix} - retrying...")
