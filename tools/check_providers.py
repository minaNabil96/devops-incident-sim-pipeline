"""
Provider health check.

Answers "why is the simulation failing?" without reading Streamlit Cloud logs:
for every configured provider in the fallback chain it sends one tiny request
and prints the HTTP status plus the server's own explanation.

Usage:
    python tools/check_providers.py            # probe keyed providers
    python tools/check_providers.py --list     # only show the chain
    python tools/check_providers.py --keyless  # also probe anonymous tiers

Exit code is 0 when at least one provider works, 1 when none does.

Anonymous (keyless) tiers are skipped by default: their allowance is per-IP,
so on a shared host (Streamlit Cloud) a probe can use up what the app needs.

Reading the output:
    200  provider is healthy
    400  bad request / model retired / "User location is not supported"
    401  key missing, revoked, or blocked              <- most common cause
    403  account not entitled to the model
    404  model name no longer served by the provider
    429  rate limit (transient) or daily quota exhausted
    ---  connection error: the endpoint is unreachable (e.g. a FreeLLMAPI
         instance on localhost that does not exist inside Streamlit Cloud)
"""

from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# Windows consoles default to cp1252, and provider error bodies are often
# non-ASCII (Arabic/Russian/Chinese messages). Never crash on a print.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, OSError):  # pragma: no cover - non-reconfigurable stream
    pass

from src.config.settings import APIConfig  # noqa: E402
from src.core.llm import LLMClient, describe_provider_chain  # noqa: E402


def main(argv: list[str]) -> int:
    config = APIConfig()
    chain = describe_provider_chain(config)

    print("Provider chain for this configuration:")
    if not chain:
        print("  (empty) — catalog disabled and no provider key found")
        return 1
    for i, label in enumerate(chain, 1):
        print(f"  {i}. {label}")

    if "--list" in argv:
        return 0

    print("\nProbing each provider with a single 8-token request...\n")
    try:
        client = LLMClient(config)
    except ValueError as exc:
        print(str(exc))
        return 1

    results = client.probe_providers(include_keyless="--keyless" in argv)
    for row in results:
        status = row["status"] if row["status"] is not None else "---"
        if row.get("skipped"):
            print(f"[SKIP] {row['name']:<12} {row['model']:<34} {row['skipped']}")
            continue
        icon = "OK  " if row["ok"] else "FAIL"
        print(f"[{icon}] {row['name']:<12} {row['model']:<34} HTTP {status}")
        if not row["ok"] and row["detail"]:
            print(f"        url   : {row['url']}")
            print(f"        reason: {row['detail'][:300]}")

    healthy = [r for r in results if r["ok"]]
    probed = [r for r in results if not r.get("skipped")]
    if not probed:
        print(
            "\nNo keyed provider to probe — the chain is served entirely by the "
            "anonymous tiers.\nRe-run with --keyless to include them."
        )
        return 0
    print(
        f"\n{len(healthy)}/{len(probed)} provider(s) healthy"
        + ("" if healthy else " — the simulation cannot run until one works")
    )
    return 0 if healthy else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
