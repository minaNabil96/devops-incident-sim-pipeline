#!/usr/bin/env python3
"""
A/B experiment: English vs Russian prompt chain, one model, same scenario.

Runs the exact 7-stage SecureBank Pro scenario twice - once with the shipped
English templates (src/prompts/*.j2) and once with the Russian translations
(src/prompts/ru/*.j2) - against a single GigaChat model, and saves every
prompt and output for scoring.

Usage:
    python tools/locale_experiment.py --locale en --provider tokenrouter
    python tools/locale_experiment.py --locale ru --provider tokenrouter
    python tools/locale_experiment.py --locale en --provider gigachat --model GigaChat-2

The provider chain is cut down to GigaChat only, so a locale run can never
silently fall back to a different model and invalidate the comparison.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

os.environ["ENABLE_GEMINI"] = "false"

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from jinja2 import Environment, FileSystemLoader  # noqa: E402

from src.config.settings import SimulationDefaults  # noqa: E402
from src.core.llm import LLMClient  # noqa: E402
from src.pipeline import DEFAULT_HIDDEN_CAUSE, SREIncidentPipeline  # noqa: E402

STAGE_NAMES = SREIncidentPipeline.STAGE_NAMES

# Display-facing parameters localized for the Russian run. Control values that
# the templates compare against (teaching_mode, audience_type, risk_tolerance,
# include_rollback, clue_visibility, blameless_mode) stay in English.
RU_PARAMS = {
    "application_type": "банковская платформа",
    "business_context": "обычные часы",
    "incident_trigger": "высокая доля ошибок",
    "impact_duration": "28 минут",
    "engineer_level": "уровень middle",
    "evidence_type": "логи и метрики",
}


def build_env(locale: str) -> Environment:
    directory = _ROOT / "src" / "prompts" / ("ru" if locale == "ru" else "")
    return Environment(
        loader=FileSystemLoader(str(directory)),
        autoescape=False,
        trim_blocks=True,
        lstrip_blocks=True,
    )


# Trainer-side answer key appended to the remediation prompt. Stage 3 is
# forbidden to name the cause (the trainee must find it), so stage 4 otherwise
# inherits suspicion only and drifts back into diagnostics.
CAUSE_KEY = {
    "en": (
        "\nCONFIRMED ROOT CAUSE (trainer answer key - the trainee does not see "
        "this stage, so use it as established fact): {cause}\n"
        "Do NOT investigate further. Every command below must change the system.\n"
    ),
    "ru": (
        "\nПОДТВЕРЖДЁННАЯ ПЕРВОПРИЧИНА (ключ преподавателя — обучаемый этот этап "
        "не видит, считай её установленным фактом): {cause}\n"
        "НЕ проводи повторное расследование. Каждая команда ниже должна менять систему.\n"
    ),
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--locale", choices=["en", "ru"], required=True)
    parser.add_argument("--provider", default="gigachat")
    parser.add_argument("--model", default="")
    parser.add_argument("--out", default="")
    parser.add_argument(
        "--cause-to-stage4",
        action="store_true",
        help="append the trainer answer key to the remediation prompt",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="reuse stage_*.txt already in the output dir instead of regenerating them",
    )
    args = parser.parse_args()

    params = SimulationDefaults().model_dump()
    params["hidden_cause"] = DEFAULT_HIDDEN_CAUSE
    params["application_name"] = "SecureBank Pro"
    params["service_name"] = "payment-gateway-service"
    if args.locale == "ru":
        params.update(RU_PARAMS)

    env = build_env(args.locale)
    client = LLMClient()
    target = [p for p in client._providers if p.name == args.provider]  # noqa: SLF001
    if not target:
        print(f"Provider {args.provider!r} is not configured.")
        return 2
    provider = target[0]
    model = args.model or provider.model
    provider.model = model
    client._providers = [provider]  # noqa: SLF001 - single-model comparison

    tag = args.out or f"locale_{args.locale}_{model.replace('/', '-')}"
    out_dir = _ROOT / "outputs" / tag
    out_dir.mkdir(parents=True, exist_ok=True)

    context: dict[str, str] = {}
    stages: list[dict] = []
    started = time.time()

    for index, stage_name in enumerate(STAGE_NAMES):
        prior = {
            f"output_stage_{j}": context.get(f"output_stage_{j}", "")
            for j in range(index)
        }
        prompt = env.get_template(f"{stage_name}.j2").render(**{**prior, **params})

        if args.cause_to_stage4 and index == 4:
            prompt += CAUSE_KEY[args.locale].format(cause=params["hidden_cause"])

        (out_dir / f"{stage_name}.prompt.txt").write_text(prompt, encoding="utf-8")

        saved = out_dir / f"{stage_name}.txt"
        if args.resume and saved.exists() and saved.stat().st_size > 0:
            content = saved.read_text(encoding="utf-8")
            context[f"output_stage_{index}"] = content
            stages.append(
                {
                    "stage": index,
                    "name": stage_name,
                    "tokens": 0,
                    "seconds": 0.0,
                    "chars": len(content),
                    "prompt_chars": len(prompt),
                    "reused": True,
                }
            )
            print(
                f"[{args.locale}] stage {index} {stage_name}: reused "
                f"{len(content):,} chars from disk",
                flush=True,
            )
            continue

        t0 = time.time()
        response = client.generate(
            prompt, max_new_tokens=SREIncidentPipeline.TOKEN_BUDGETS[index]
        )
        elapsed = time.time() - t0
        content = response.content
        context[f"output_stage_{index}"] = content

        (out_dir / f"{stage_name}.txt").write_text(content, encoding="utf-8")
        stages.append(
            {
                "stage": index,
                "name": stage_name,
                "tokens": response.tokens_used,
                "seconds": round(elapsed, 1),
                "chars": len(content),
                "prompt_chars": len(prompt),
            }
        )
        print(
            f"[{args.locale}] stage {index} {stage_name}: "
            f"{response.tokens_used} tokens, {elapsed:.1f}s, {len(content):,} chars",
            flush=True,
        )

    total = {
        "locale": args.locale,
        "model": model,
        "stages": stages,
        "tokens": sum(s["tokens"] for s in stages),
        "seconds": round(time.time() - started, 1),
        "chars": sum(s["chars"] for s in stages),
    }
    (out_dir / "run.json").write_text(
        json.dumps(total, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"[{args.locale}] TOTAL: {total['tokens']} tokens, "
        f"{total['seconds']}s, {total['chars']:,} chars -> {out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
