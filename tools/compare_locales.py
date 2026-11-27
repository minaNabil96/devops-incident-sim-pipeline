#!/usr/bin/env python3
"""
Aggregate the locale A/B over several samples per language.

A single GigaChat run is noisy: the same prompt can yield nine post-mortem
sections once and eight the next time. This tool scores every
outputs/locale_{en,ru}_* directory with tools/score_locale.py and reports the
per-check pass rate per language, so a difference has to survive re-runs.

Usage:
    python tools/compare_locales.py            # all outputs/locale_* dirs
    python tools/compare_locales.py --globs "outputs/locale_en_*" "outputs/locale_ru_*"
"""

from __future__ import annotations

import re
import statistics
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tools.score_locale import score  # noqa: E402


def locale_of(path: Path) -> str:
    match = re.match(r"locale_(en|ru)_", path.name)
    return match.group(1) if match else "?"


def main() -> int:
    args = sys.argv[1:]
    if args:
        patterns = args
    else:
        patterns = ["outputs/locale_*"]

    dirs: list[Path] = []
    for pattern in patterns:
        dirs.extend(sorted(p for p in _ROOT.glob(pattern) if p.is_dir()))
    dirs = [d for d in dirs if (d / "run.json").exists()]
    if not dirs:
        print("No completed runs found.")
        return 2

    results = [(locale_of(d), d.name, score(d)) for d in dirs]
    locales = sorted({r[0] for r in results})
    checks = list(results[0][2]["checks"])

    width = max(len(c) for c in checks) + 2
    header = "check".ljust(width) + " | " + " | ".join(
        f"{loc} (n={sum(1 for r in results if r[0] == loc)})".ljust(14)
        for loc in locales
    )
    print(header)
    print("-" * len(header))
    for check in checks:
        cells = []
        for loc in locales:
            subset = [r[2] for r in results if r[0] == loc]
            hits = sum(1 for s in subset if s["checks"][check][0])
            cells.append(f"{hits}/{len(subset)}".ljust(14))
        print(check.ljust(width) + " | " + " | ".join(cells))

    print("-" * len(header))
    for loc in locales:
        subset = [r[2] for r in results if r[0] == loc]
        passed = sum(s["passed"] for s in subset)
        possible = sum(s["total"] for s in subset)
        mean = statistics.mean(s["passed"] for s in subset) if subset else 0
        print(
            f"{loc}: {passed}/{possible} checks over {len(subset)} run(s), "
            f"mean {mean:.1f}/{subset[0]['total']}"
        )

    print("\nper-run totals")
    for loc, name, s in results:
        print(f"  {name}: {s['passed']}/{s['total']}  words {s['words']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
