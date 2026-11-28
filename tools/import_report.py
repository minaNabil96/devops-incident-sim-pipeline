#!/usr/bin/env python3
"""
Split a Streamlit report export (.md) back into per-stage files for scoring.

The deployed app only offers a downloadable report, not the individual stage
files the A/B harness writes. This reconstructs them so the same 22-checks
scorer can be used on a cloud run:

    python tools/import_report.py --report "C:/Users/me/Downloads/incident_simulation_report.md" --out gemini35lite

Writes outputs/locale_en_<out>/stage_N_*.txt (and a minimal run.json), then
prints the command to score it.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.pipeline import SREIncidentPipeline  # noqa: E402

STAGE_NAMES = SREIncidentPipeline.STAGE_NAMES
HEADING = re.compile(r"^##\s+Stage\s+(\d+)\s*:\s*(.+?)\s*$", re.MULTILINE)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", required=True)
    parser.add_argument("--out", required=True, help="tag appended after locale_en_")
    parser.add_argument("--locale", default="en", choices=["en", "ru"])
    args = parser.parse_args()

    text = Path(args.report).read_text(encoding="utf-8")
    matches = list(HEADING.finditer(text))
    if len(matches) != len(STAGE_NAMES):
        print(f"expected {len(STAGE_NAMES)} stage headings, found {len(matches)}")
        return 2

    out_dir = _ROOT / "outputs" / f"locale_{args.locale}_{args.out}"
    out_dir.mkdir(parents=True, exist_ok=True)

    stages = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[match.end() : end].strip()
        # The report joins stages with a horizontal rule; it is not model
        # output, and leaving it in hides a closing Socratic question behind
        # a "---" (the triage check reads the last line).
        body = re.sub(r"(?:\s*\n?---\s*)+$", "", body).strip()
        name = STAGE_NAMES[index]
        (out_dir / f"{name}.txt").write_text(body, encoding="utf-8")
        stages.append(
            {
                "stage": index,
                "name": name,
                "tokens": 0,
                "seconds": 0.0,
                "chars": len(body),
            }
        )
        print(f"stage {index} {name}: {len(body):,} chars")

    (out_dir / "run.json").write_text(
        json.dumps(
            {
                "locale": args.locale,
                "model": f"imported:{Path(args.report).name}",
                "stages": stages,
                "chars": sum(s["chars"] for s in stages),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\n-> {out_dir}")
    print(f"score: python tools/score_locale.py {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
