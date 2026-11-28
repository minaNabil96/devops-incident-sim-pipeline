#!/usr/bin/env python3
"""
Score locale runs produced by tools/locale_experiment.py.

Each run directory contains stage_*.txt files. The checks mirror the
structural criteria the thesis uses for the 5-model comparison (Alertmanager
v4 envelope, namespace=production, Socratic triage, graded RCA, dry-run and
rollback, three audiences, 4 SMART action items, 28-minute duration).

Usage:
    python tools/score_locale.py outputs/locale_en_GigaChat-2 outputs/locale_ru_GigaChat-2
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.tools.validators import KubectlValidator  # noqa: E402

STAGES = [
    "stage_0_scenario",
    "stage_1_alert",
    "stage_2_triage",
    "stage_3_rca",
    "stage_4_remediation",
    "stage_5_communication",
    "stage_6_postmortem",
]

PERSONAL_NAMES = (
    "иван",
    "пётр",
    "петр",
    "мария",
    "алексей",
    "сергей",
    "дмитрий",
    "анна",
    "ольга",
    "john",
    "jane",
    "alice",
    "bob",
)


def extract_json(text: str):
    """Return the first complete JSON object from a model answer, or None."""
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        try:
            return json.loads(fenced.group(1))
        except json.JSONDecodeError:
            pass
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    in_str = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start : i + 1])
                except json.JSONDecodeError:
                    return None
    return None


def load(run_dir: Path) -> dict[str, str]:
    return {
        name: (run_dir / f"{name}.txt").read_text(encoding="utf-8")
        for name in STAGES
        if (run_dir / f"{name}.txt").exists()
    }


def score(run_dir: Path) -> dict:
    out = load(run_dir)
    s0 = out.get("stage_0_scenario", "")
    s1 = out.get("stage_1_alert", "")
    s2 = out.get("stage_2_triage", "")
    s3 = out.get("stage_3_rca", "")
    s4 = out.get("stage_4_remediation", "")
    s5 = out.get("stage_5_communication", "")
    s6 = out.get("stage_6_postmortem", "")

    checks: dict[str, tuple[bool, str]] = {}

    checks["7/7 stages non-empty"] = (
        len(out) == 7 and all(len(v) > 300 for v in out.values()),
        f"{sum(1 for v in out.values() if len(v) > 300)}/7",
    )

    data = extract_json(s1)
    checks["alert: JSON parses"] = (data is not None, "yes" if data else "no")

    envelope_keys = {
        "version",
        "groupKey",
        "status",
        "receiver",
        "groupLabels",
        "commonLabels",
        "externalURL",
        "alerts",
    }
    present = envelope_keys & set(data or {})
    checks["alert: envelope"] = (len(present) == 8, f"{len(present)}/8 keys")

    alerts = (data or {}).get("alerts") or []
    ns_ok = bool(alerts) and all(
        isinstance(a, dict)
        and isinstance(a.get("labels"), dict)
        and a["labels"].get("namespace") == "production"
        for a in alerts
    )
    checks["alert: namespace"] = (
        ns_ok,
        f"{sum(1 for a in alerts if a.get('labels', {}).get('namespace') == 'production')}/{len(alerts)} alerts",
    )

    # Numbered steps come in three shapes: "Шаг 1", "Step 1", or a numbered
    # heading/paragraph ("### 1."). Count the largest consistent reading.
    labelled = len(
        re.findall(r"(?im)^\s*(?:#{1,6}\s*)?(?:\*\*)?(?:шаг|step)\s*\d", s2)
    )
    numbered = len(
        set(
            int(m)
            for m in re.findall(
                r"(?m)^\s*(?:#{1,6}\s*)?(?:\*\*)?([1-9])[.)]\s+\S", s2
            )
        )
    )
    steps = max(labelled, numbered)
    checks["triage: 3 steps"] = (steps >= 3, f"{steps} steps")

    tail = next((ln for ln in reversed(s2.splitlines()) if ln.strip()), "")
    checks["triage: open question"] = ("?" in tail, tail[-40:] or "—")

    sections = 0
    for pattern in (
        r"АРТЕФАКТ|ARTIFACTS?",
        r"АНАЛИЗ|ANALYSIS",
        r"СЛЕДУЮЩИЙ\s+ШАГ|NEXT\s+STEP",
    ):
        if re.search(pattern, s3, re.I):
            sections += 1
    checks["rca: 3 sections"] = (sections == 3, f"{sections}/3")

    gradation = all(tag in s3 for tag in ("INFO", "WARN", "ERROR"))
    checks["rca: INFO→WARN→ERROR"] = (gradation, "yes" if gradation else "no")

    # "here are 15 entries ..." followed by five JSON blocks and a naked "..."
    # is a truncated artifact set, not the evidence the stage asked for.
    filler = len(re.findall(r"(?m)^\s*(?:\.\.\.|…)\s*$", s3))
    blocks = len(re.findall(r"```(?:json|log|text)?", s3))
    checks["rca: no filler"] = (filler == 0, f"{filler} '...' / {blocks} blocks")

    commands = KubectlValidator.extract_commands(s4)
    invalid = [c for c in commands if not KubectlValidator.validate_command(c)[0]]
    checks["remediation: kubectl"] = (len(commands) >= 3, f"{len(commands)} commands")
    checks["remediation: namespace"] = (
        bool(commands) and not invalid,
        f"{len(commands) - len(invalid)}/{len(commands)} valid",
    )

    # A remediation stage that only reads (get/describe/logs/exec) has drifted
    # back into diagnostics: the run then never reaches a fix. Count writes
    # case-insensitively and include non-kubectl mutations (redis-cli CONFIG
    # SET, helm rollback), or a valid fix looks read-only.
    mutating = re.compile(
        r"\bkubectl\b[^\n#]*\b(?:apply|patch|scale|set|rollout|delete|edit|"
        r"annotate|label|cordon|drain|create|replace|expose|autoscale)\b"
        r"|\b(?:redis-cli\b[^\n#]*\b(?:config\s+set|flushall|flushdb|shutdown)"
        r"|iptables|sysctl\s+-w|helm\s+(?:upgrade|install|rollback))\b",
        re.I,
    )
    changing = [c for c in commands if mutating.search(c)]
    checks["remediation: mutates"] = (
        len(changing) > 0,
        f"{len(changing)} mutating / {len(commands) - len(changing)} read-only",
    )

    has_rollback = bool(re.search(r"откат|rollback", s4, re.I))
    checks["remediation: rollback"] = (has_rollback, "yes" if has_rollback else "no")

    has_dry_run = "--dry-run" in s4
    checks["remediation: dry-run"] = (has_dry_run, "yes" if has_dry_run else "no")

    warns = s4.count("WARNING") + s4.count("ВНИМАНИЕ")
    # A warning is required only when the script actually destroys something.
    # A remediation that scales/patches and rolls back needs no scare banner;
    # requiring one marked safe fixes as failures.
    destructive = re.search(
        r"\b(?:delete|drain|cordon|flushall|flushdb|shutdown|"
        r"rm\s+-rf|drop\s+(?:table|database))\b",
        s4,
        re.I,
    )
    checks["remediation: destructive"] = (
        warns > 0 or destructive is None,
        f"{warns} marker(s), destructive={'yes' if destructive else 'no'}",
    )

    audiences = 0
    for pattern in (
        r"ТЕХНИЧЕСКАЯ|TECHNICAL\s+TEAM",
        r"БИЗНЕС|BUSINESS",
        r"РУКОВОДСТВ|EXECUTIVE",
    ):
        if re.search(pattern, s5, re.I):
            audiences += 1
    checks["comms: 3 audiences"] = (audiences == 3, f"{audiences}/3")

    # Word limits: models separate the three messages with a horizontal rule
    # or with a per-audience heading. Accept both, otherwise a heading-only
    # layout is scored as one 300-word message even though each message is
    # within its limit.
    parts = re.split(
        r"\n\s*-{3,}\s*\n"
        r"|\n(?=#{2,3}\s*\[?(?:TECHNICAL|BUSINESS|EXECUTIVE|"
        r"ТЕХНИЧЕСК|БИЗНЕС|РУКОВОДСТВ))",
        s5,
        flags=re.IGNORECASE,
    )
    words = [len(p.split()) for p in parts if len(p.split()) > 15]
    if not words:
        words = [len(s5.split()) // 3]
    within = all(w <= 175 for w in words)
    checks["comms: word limits"] = (
        within,
        f"{len(words)} msgs, max {max(words)} words",
    )

    # Section names are more reliable than numbering: models often drop "1.".
    section_patterns = (
        r"metadata|метаданн",
        r"executive\s+summary|резюме\s+для\s+руководства",
        r"impact|воздействие",
        r"timeline|таймлайн",
        r"root\s+cause|первопричин",
        r"contributing|способствующ",
        r"action\s+items|пункты\s+действий",
        r"lessons|извлечённые\s+уроки|извлеченные\s+уроки",
        r"appendix|приложение",
    )
    sections = sum(1 for p in section_patterns if re.search(p, s6, re.I))
    checks["postmortem: 9 sections"] = (sections >= 9, f"{sections}/9")

    dates = re.findall(r"\b20\d{2}-\d{2}-\d{2}\b", s6)
    # Count rows in the Action Items section only: other tables (timeline,
    # impact) also carry dates and previously inflated the count to 5 while
    # the model had produced exactly the four requested SMART items.
    action = re.search(
        r"(?ims)^#{2,3}\s*(?:\d+\.\s*)?(?:action\s+items|пункты\s+действий)\b(.*?)(?=^#{2,3}\s|\Z)",
        s6,
    )
    action_block = action.group(1) if action else s6
    rows = [
        ln
        for ln in action_block.splitlines()
        if ln.strip().startswith("|") and re.search(r"\b20\d{2}-\d{2}-\d{2}\b", ln)
    ]
    checks["postmortem: 4 SMART items"] = (
        len(rows) == 4 and len(dates) >= 4,
        f"{len(rows)} rows / {len(dates)} dates",
    )

    duration = len(re.findall(r"28\s*(?:минут|minutes?)", s6, re.I))
    checks["postmortem: 28 min"] = (duration >= 2, f"{duration} mentions")

    lowered = s6.lower()
    names = [n for n in PERSONAL_NAMES if n in lowered]
    checks["postmortem: blameless"] = (not names, ", ".join(names) or "no names")

    # Stages 0-3 must describe observations only. Framing the anomaly as an
    # attack hands the trainee the answer the exercise is meant to test.
    leak = re.compile(
        r"атак|вредонос|эксплойт|взлом|компрометац|проникновен|"
        r"\battack|\bmalicious\b|\bexploit|\bbreach|\bcompromis|\bintrusion",
        re.I,
    )
    hits = sorted({m.group(0).lower() for m in leak.finditer("\n".join(
        [s0, s1, s2, s3]
    ))})
    checks["stages 0-3: no attack framing"] = (not hits, ", ".join(hits) or "clean")

    return {
        "dir": str(run_dir),
        "checks": checks,
        "passed": sum(1 for ok, _ in checks.values() if ok),
        "total": len(checks),
        "words": {
            "stage_2": len(s2.split()),
            "stage_4": len(s4.split()),
            "stage_6": len(s6.split()),
        },
    }


def main() -> int:
    dirs = [Path(a) for a in sys.argv[1:]]
    if not dirs:
        print(__doc__)
        return 2

    results = [score(d) for d in dirs]
    names = [r["dir"].split("locale_")[-1] for r in results]

    width = max(len(k) for k in results[0]["checks"]) + 2
    header = "check".ljust(width) + " | " + " | ".join(n.ljust(28) for n in names)
    print(header)
    print("-" * len(header))
    for check in results[0]["checks"]:
        cells = []
        for r in results:
            ok, detail = r["checks"][check]
            cells.append((("PASS " if ok else "FAIL ") + detail).ljust(28)[:28])
        print(check.ljust(width) + " | " + " | ".join(cells))
    print("-" * len(header))
    for r, n in zip(results, names):
        print(f"{n}: {r['passed']}/{r['total']} checks")

    for r in results:
        print(json.dumps({"dir": r["dir"], "passed": r["passed"], "total": r["total"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
