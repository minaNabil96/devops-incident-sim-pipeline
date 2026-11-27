"""
Catalog of cloud LLM APIs with permanent free tiers.

Every entry is a public, OpenAI-compatible ``/chat/completions`` endpoint that
works from Streamlit Community Cloud — no self-hosting, no localhost. Built
from the curated free-tier lists:

  - https://github.com/mnfst/awesome-free-llm-apis
  - https://github.com/open-free-llm-api/awesome-freellm-apis

Tiers, in the order they are tried after Gemini:

  1. Keyless        — no account, no key, works on a fresh deploy
  2. Free API key   — email signup only, no credit card
  3. Free key + id  — needs an extra account identifier (Cloudflare)

Providers are filtered by ``LLM_BLOCKED_COUNTRIES`` (default ``IL``): the
catalog records the country of each operator, so a provider is excluded
whenever its country is blocked. Aion Labs (🇮🇱), the first entry in the
awesome-free-llm-apis list, is therefore never added; ``EXCLUDED_BY_POLICY``
lists names that must stay out regardless of country.

Each entry's model and base URL can be overridden without code changes via
``<PREFIX>_MODEL`` / ``<PREFIX>_BASE_URL`` (e.g. ``GROQ_MODEL``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class CloudProvider:
    """One free, cloud-hosted, OpenAI-compatible chat endpoint."""

    name: str
    country: str  # ISO 3166-1 alpha-2 of the operator
    base_url: str  # root URL; "{account_id}" is substituted when required
    model: str
    docs_url: str
    env_key: Optional[str] = None  # None => usable without any key
    keyless: bool = False
    reasoning: bool = True  # hidden thinking: needs a larger token budget
    max_output_tokens: int = 0  # 0 => unknown, pass the stage budget through
    # Some OpenAI-compatible routers honour ``reasoning_effort`` and some
    # reject it with HTTP 400. Opt in per provider so the client only sends the
    # field where it is accepted (TokenRouter's DeepSeek thinks until the
    # budget is exhausted without it).
    accepts_reasoning_effort: bool = False
    # Anonymous tiers cap the *input* too; 0 => unknown / not enforced here.
    # ``build_providers`` applies this only while the tier is used anonymously.
    max_prompt_chars: int = 0
    account_env: Optional[str] = None  # extra identifier for the URL template
    notes: str = ""

    @property
    def prefix(self) -> str:
        """Env-var prefix for overrides, e.g. GROQ -> GROQ_MODEL."""
        return self.name.upper()

    @property
    def label(self) -> str:
        return self.model if self.keyless else f"{self.model} ({self.name})"


# Providers excluded regardless of country (kept explicit for auditability).
EXCLUDED_BY_POLICY = frozenset({"aionlabs"})
DEFAULT_BLOCKED_COUNTRIES = ("IL",)


# Catalog order: keyless first (a fresh deploy then always has a tier), then
# the free-key providers. ``build_providers`` moves keyed entries ahead when
# their key is present, because they are the more reliable option.
CATALOG: tuple[CloudProvider, ...] = (
    # --- Keyless: no account, no key, no card ---------------------------------
    # Pollinations leads: one anonymous reply every ~45 s per IP, a plain
    # OpenAI-compatible body and no regional restriction. Simulation stages
    # are naturally spaced further apart than that.
    #
    # The anonymous "Classic" API rejects prompts over 16,000 characters
    # (≈4,000 tokens) with HTTP 413, which a late-stage prompt exceeds once
    # earlier stage outputs are injected. ``max_prompt_chars`` makes the client
    # skip the tier instantly instead of spending a request on a guaranteed
    # 413; a free POLLINATIONS_API_KEY raises the cap (long-prompt tier).
    CloudProvider(
        name="pollinations",
        country="DE",
        base_url="https://text.pollinations.ai/openai/v1",
        model="openai",
        docs_url="https://pollinations.ai",
        env_key="POLLINATIONS_API_KEY",
        keyless=True,
        reasoning=False,
        max_prompt_chars=15000,
        notes=(
            "Anonymous: 1 reply / 45 s per IP, 16K-char prompt cap; "
            "API key optional (raises the cap)."
        ),
    ),
    CloudProvider(
        name="ovh",
        country="FR",
        base_url="https://oai.endpoints.kepler.ai.cloud.ovh.net/v1",
        model="gpt-oss-120b",
        docs_url="https://www.ovhcloud.com/en/public-cloud/ai-endpoints/catalog/",
        keyless=True,
        reasoning=True,
        max_output_tokens=32000,
        notes="Anonymous tier: 2 requests/min per IP per model, EU-hosted.",
    ),
    # OVH grants the anonymous limit PER MODEL, so several models multiply the
    # usable free capacity without any account.
    CloudProvider(
        name="ovh-qwen",
        country="FR",
        base_url="https://oai.endpoints.kepler.ai.cloud.ovh.net/v1",
        model="Qwen3.5-397B-A17B",
        docs_url="https://www.ovhcloud.com/en/public-cloud/ai-endpoints/catalog/",
        keyless=True,
        reasoning=True,
        max_output_tokens=32000,
        notes="Anonymous OVH model: 2 requests/min per IP, per model.",
    ),
    CloudProvider(
        name="ovh-llama",
        country="FR",
        base_url="https://oai.endpoints.kepler.ai.cloud.ovh.net/v1",
        model="Meta-Llama-3_3-70B-Instruct",
        docs_url="https://www.ovhcloud.com/en/public-cloud/ai-endpoints/catalog/",
        keyless=True,
        reasoning=False,
        max_output_tokens=32000,
        notes="Anonymous OVH model: 2 requests/min per IP, per model.",
    ),
    CloudProvider(
        name="llm7",
        country="GB",
        base_url="https://api.llm7.io/v1",
        model="gpt-oss:20b",
        docs_url="https://token.llm7.io",
        keyless=True,
        reasoning=True,
        max_output_tokens=32000,
        notes="Undocumented free access; limits unpublished, can change.",
    ),
    CloudProvider(
        name="kilo",
        country="US",
        base_url="https://api.kilo.ai/api/gateway",
        model="kilo-auto/free",
        docs_url="https://app.kilo.ai/profile",
        keyless=True,
        reasoning=True,
        max_output_tokens=32000,
        notes="Keyless free pool, 200 req/hour; geo-blocked from some regions.",
    ),
    # --- Free API key, no credit card ----------------------------------------
    CloudProvider(
        name="groq",
        country="US",
        base_url="https://api.groq.com/openai/v1",
        model="openai/gpt-oss-120b",
        docs_url="https://console.groq.com/keys",
        env_key="GROQ_API_KEY",
        reasoning=True,
        max_output_tokens=65000,
        notes="30 RPM, 1,000 RPD, 200K tokens/day on the free plan.",
    ),
    CloudProvider(
        name="nvidia",
        country="US",
        base_url="https://integrate.api.nvidia.com/v1",
        model="nvidia/nemotron-3-ultra-550b-a55b",
        docs_url="https://build.nvidia.com/settings/api-keys",
        env_key="NVIDIA_API_KEY",
        reasoning=True,
        notes="NVIDIA Developer Program (phone verification), ~40 RPM.",
    ),
    CloudProvider(
        name="openrouter",
        country="US",
        base_url="https://openrouter.ai/api/v1",
        model="nvidia/nemotron-3-ultra-550b-a55b:free",
        docs_url="https://openrouter.ai/keys",
        env_key="OPENROUTER_API_KEY",
        reasoning=True,
        max_output_tokens=65000,
        notes="20 RPM, 50 requests/day on free models (1,000 RPD with $10).",
    ),
    CloudProvider(
        name="zai",
        country="CN",
        base_url="https://api.z.ai/api/paas/v4",
        model="glm-4.7-flash",
        docs_url="https://open.bigmodel.cn/usercenter/apikeys",
        env_key="ZAI_API_KEY",
        reasoning=True,
        notes="Permanently free GLM Flash models; 1 concurrent request.",
    ),
    CloudProvider(
        name="cohere",
        country="CA",
        base_url="https://api.cohere.ai/compatibility/v1",
        model="command-r-plus",
        docs_url="https://dashboard.cohere.com/api-keys",
        env_key="COHERE_API_KEY",
        reasoning=False,
        max_output_tokens=4000,
        notes="Trial key: 1,000 calls/month, non-commercial use.",
    ),
    CloudProvider(
        name="cloudflare",
        country="US",
        base_url=(
            "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1"
        ),
        model="@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        docs_url="https://dash.cloudflare.com/profile/api-tokens",
        env_key="CLOUDFLARE_API_TOKEN",
        account_env="CLOUDFLARE_ACCOUNT_ID",
        reasoning=False,
        notes="10,000 free Neurons/day, shared across all Workers AI models.",
    ),
    CloudProvider(
        name="axforge",
        country="IE",
        base_url="https://api.axforge.ai/v1",
        model="qwen3.8-27b",
        docs_url="https://console.axforge.ai/",
        env_key="AXFORGE_API_KEY",
        reasoning=True,
        max_output_tokens=64000,
        notes="3M shared tokens/30 days across the free models.",
    ),
    CloudProvider(
        name="gonka",
        country="US",
        base_url="https://proxy.gonkabroker.com/v1",
        model="deepseek-ai/DeepSeek-V4-Flash-0731",
        docs_url="https://app.gonkabroker.com/signup",
        env_key="GONKA_API_KEY",
        reasoning=True,
        notes="~1M shared tokens/month, varies by model.",
    ),
    CloudProvider(
        name="runcrate",
        country="US",
        base_url="https://api.runcrate.ai/v1",
        model="deepseek-ai/DeepSeek-V4.1-Flash",
        docs_url="https://www.runcrate.ai/dashboard/api-keys",
        env_key="RUNCRATE_API_KEY",
        reasoning=True,
        notes="Free inference tier.",
    ),
    CloudProvider(
        name="modelscope",
        country="CN",
        base_url="https://api-inference.modelscope.cn/v1",
        model="deepseek-ai/DeepSeek-V4-Flash-0731",
        docs_url="https://modelscope.cn/my/myaccesstoken",
        env_key="MODELSCOPE_API_KEY",
        reasoning=True,
        max_output_tokens=16000,
        notes="Requires Alibaba Cloud binding + real-name verification.",
    ),
    # TokenRouter routes to DeepSeek V4.1 Flash on a free tier. It answers in
    # ~2 s and, unlike the small GigaChat tier, writes the full evidence set and
    # executable commands, so it is tried before the RF fallback. Its free
    # model id is dated ("-1017"); override with TOKENROUTER_MODEL when it moves.
    CloudProvider(
        name="tokenrouter",
        country="US",
        base_url="https://api.tokenrouter.com/v1",
        model="deepseek/deepseek-v4.1-flash-1017-free",
        docs_url="https://www.tokenrouter.com/",
        env_key="TOKENROUTER_KEY",
        reasoning=True,
        # Without reasoning_effort this model thinks until max_tokens is gone
        # and returns an empty answer; with "low" it spends ~1.5k tokens
        # thinking and then writes. The cap keeps a run bounded.
        accepts_reasoning_effort=True,
        max_output_tokens=6000,
        notes="Free DeepSeek V4.1 Flash tier; OpenAI-compatible, SSE.",
    ),
    # Russian users cannot register with the Western tiers above (Groq and
    # friends are geo-blocked). GigaChat is the free, Russia-friendly option:
    # Sber grants individuals 365M tokens for 12 months (250M Lite / 40M Pro /
    # 25M Max / 50M Ultra) with no card, a 128K context and an OpenAI-
    # compatible endpoint. Auth is a 30-minute OAuth token, not a static key,
    # and TLS uses the Russian Trusted Root CA — both handled by
    # ``src/core/gigachat.py``.
    CloudProvider(
        name="gigachat",
        country="RU",
        base_url="https://api.giga.chat/v1",
        model="GigaChat-2",
        docs_url=(
            "https://developers.sber.ru/docs/ru/gigachat/individuals-quickstart"
        ),
        env_key="GIGACHAT_AUTHORIZATION_KEY",
        reasoning=False,
        max_output_tokens=8192,
        notes=(
            "Sber freemium for individuals: 365M tokens / 12 months, 128K "
            "context, 8K output, 1 concurrent request. Works from Russia, no "
            "VPN, no card. OAuth token refresh + Russian Trusted Root CA."
        ),
    ),
)


__all__ = [
    "CATALOG",
    "CloudProvider",
    "DEFAULT_BLOCKED_COUNTRIES",
    "EXCLUDED_BY_POLICY",
]
