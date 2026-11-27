"""
Validation utilities for generated incident artifacts.

Provides schema validation for Alertmanager JSON, kubectl command syntax,
and SMART action item verification.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

# Models routinely wrap JSON in ```json ... ``` even when told not to; the
# fence is presentation, not payload, so it is stripped before parsing.
_FENCED_BLOCK = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.DOTALL)

# Markdown table separator: |----|:----:| etc. (the header sits above it).
_TABLE_SEPARATOR = re.compile(r"^:?-{2,}:?$")

# Column labels used to recognise a header row that was not preceded by a
# separator (models sometimes drop the separator line).
_TABLE_HEADER_CELLS = {
    "id",
    "description",
    "owner",
    "priority",
    "due date",
    "due_date",
}


def _strip_code_fences(text: str) -> str:
    """Return the payload of the first fenced block, or the text unchanged."""
    match = _FENCED_BLOCK.search(text)
    return (match.group(1) if match else text).strip()


class AlertmanagerValidator:
    """Validate Alertmanager v4 JSON schema compliance."""

    REQUIRED_FIELDS = {
        "version": str,
        "groupKey": str,
        "status": str,
        "receiver": str,
        "groupLabels": dict,
        "commonLabels": dict,
        "alerts": list,
    }

    @classmethod
    def validate(cls, json_str: str) -> tuple[bool, list[str]]:
        """
        Validate Alertmanager JSON structure.

        Returns:
            (is_valid, list_of_errors)
        """
        errors: list[str] = []

        try:
            data = json.loads(_strip_code_fences(json_str))
        except json.JSONDecodeError as e:
            return False, [f"Invalid JSON: {e}"]

        for field, expected_type in cls.REQUIRED_FIELDS.items():
            if field not in data:
                errors.append(f"Missing required field: {field}")
            elif not isinstance(data[field], expected_type):
                errors.append(
                    f"Field '{field}' has wrong type: "
                    f"expected {expected_type.__name__}, got {type(data[field]).__name__}"
                )

        # Validate namespace consistency. Alertmanager's commonLabels only
        # carries labels shared by every alert, so a valid artifact may keep
        # the namespace on each alert instead; accept either placement.
        namespace_ok = False
        common = data.get("commonLabels")
        if isinstance(common, dict) and common.get("namespace") == "production":
            namespace_ok = True

        alerts = data.get("alerts")
        if not namespace_ok and isinstance(alerts, list) and alerts:
            alert_labels = [
                alert.get("labels")
                for alert in alerts
                if isinstance(alert, dict) and isinstance(alert.get("labels"), dict)
            ]
            namespace_ok = bool(alert_labels) and all(
                labels.get("namespace") == "production" for labels in alert_labels
            )
        if not namespace_ok:
            errors.append(
                "Namespace must be 'production' in commonLabels or in every "
                "alert's labels"
            )

        # Validate alerts array
        if "alerts" in data and isinstance(data["alerts"], list):
            for i, alert in enumerate(data["alerts"]):
                if not isinstance(alert, dict) or "labels" not in alert:
                    errors.append(f"Alert {i} missing 'labels'")
                elif alert["labels"].get("namespace") != "production":
                    errors.append(f"Alert {i} has wrong namespace")

        return len(errors) == 0, errors


class KubectlValidator:
    """Validate kubectl command syntax."""

    VALID_COMMANDS = {
        "annotate", "api-resources", "api-versions", "apply", "attach",
        "auth", "autoscale", "certificate", "cluster-info", "completion",
        "config", "cordon", "cp", "create", "debug", "delete", "describe",
        "diff", "drain", "edit", "events", "exec", "explain", "expose",
        "get", "label", "logs", "patch", "port-forward", "proxy", "replace",
        "rollout", "run", "scale", "set", "taint", "top", "uncordon",
        "wait",
    }

    # Global flags that consume the following token as their value. They may
    # legally appear before the verb (`kubectl --namespace production get
    # pods`), which the old positional parser rejected as an unknown verb.
    GLOBAL_FLAGS_WITH_VALUE = {
        "--namespace", "-n", "--context", "--kubeconfig", "-o", "--output",
        "--cluster", "--user", "--request-timeout", "--token", "--as",
        "--as-group", "--cache-dir", "--certificate-authority",
        "--client-certificate", "--client-key", "--server", "-s",
    }

    @classmethod
    def validate_command(cls, cmd: str) -> tuple[bool, str]:
        """
        Validate a single kubectl command.

        Returns:
            (is_valid, error_message_or_empty)
        """
        cmd = cmd.strip()
        if not cmd.startswith("kubectl"):
            return False, "Command must start with 'kubectl'"

        # Only the first stage of a pipeline starts with kubectl; later
        # stages (`| xargs -I{} kubectl ...`) are arguments, not the verb.
        head = cmd.split("|", 1)[0].strip()
        tokens = head.split()
        if len(tokens) < 2:
            return False, "Command too short"

        # Walk past leading global flags to reach the real verb.
        index = 1
        while index < len(tokens):
            token = tokens[index]
            if token in cls.GLOBAL_FLAGS_WITH_VALUE:
                index += 2
                continue
            if token.startswith("-"):
                index += 1
                continue
            break

        if index >= len(tokens):
            return False, "Missing kubectl verb"

        verb = tokens[index]
        if verb not in cls.VALID_COMMANDS:
            return False, f"Unknown kubectl verb: {verb}"

        # A manifest-driven command (`-f file.yaml`, `-f -`, heredoc) takes
        # the namespace from the object metadata, so the command line
        # legitimately has no --namespace flag. Requiring one here flagged
        # valid `kubectl apply -f limit-traffic-policy.yaml` lines.
        if cls._namespace_from_manifest(verb, cmd):
            return True, ""

        match = re.search(r"(?<![\w-])(?:--namespace|-n)[= ]+([\w.-]+)", cmd)
        if not match:
            return False, "Missing --namespace or -n flag"

        namespace = match.group(1)
        if namespace != "production":
            return False, f"Namespace must be 'production', got '{namespace}'"

        return True, ""

    # Verbs whose target namespace lives in the manifest they are given.
    MANIFEST_VERBS = {"apply", "create", "replace", "delete", "get"}

    @classmethod
    def _namespace_from_manifest(cls, verb: str, cmd: str) -> bool:
        """True when the namespace comes from a manifest, not the CLI."""
        if verb not in cls.MANIFEST_VERBS:
            return False
        if "<<EOF" in cmd:
            return True
        match = re.search(r"(?<![\w-])(?:-f|--filename)(?:[= ]+)(\S+)", cmd)
        return bool(match)

    @classmethod
    def extract_commands(cls, text: str) -> list[str]:
        """Extract all kubectl commands from markdown code blocks."""
        pattern = r"```(?:bash)?\n(.*?)```"
        matches = re.findall(pattern, text, re.DOTALL)
        commands: list[str] = []
        for match in matches:
            # Join shell line continuations so a multi-line exec is one command.
            joined = re.sub(r"\\\s*\n\s*", " ", match)
            for line in joined.split("\n"):
                line = line.strip()
                if line.startswith("kubectl"):
                    commands.append(line)
        return commands


class SMARTValidator:
    """Validate SMART action item criteria."""

    # Imperative task verbs. The original list was too narrow and flagged
    # legitimate items ("Enhance…", "Develop…", "Refactor…"), which made the
    # validator unusable as a real gate.
    ACTION_VERBS = {
        "adopt",
        "add",
        "alert",
        "analyze",
        "audit",
        "automate",
        "build",
        "configure",
        "conduct",
        "create",
        "define",
        "deploy",
        "design",
        "develop",
        "document",
        "eliminate",
        "enable",
        "enhance",
        "establish",
        "evaluate",
        "expand",
        "extend",
        "fix",
        "harden",
        "implement",
        "improve",
        "instrument",
        "integrate",
        "introduce",
        "isolate",
        "migrate",
        "monitor",
        "optimize",
        "patch",
        "plan",
        "reduce",
        "refactor",
        "remove",
        "replace",
        "restrict",
        "review",
        "rotate",
        "run",
        "scale",
        "schedule",
        "test",
        "train",
        "tune",
        "update",
        "upgrade",
        "validate",
        "write",
    }

    @classmethod
    def validate_item(cls, item: dict[str, Any]) -> tuple[bool, list[str]]:
        """
        Validate a single SMART action item.

        Expected keys: id, description, owner, priority, due_date
        """
        errors: list[str] = []
        required = ["id", "description", "owner", "priority", "due_date"]

        for field in required:
            if field not in item or not item.get(field):
                errors.append(f"Missing field: {field}")

        # Check for actionable verb in description
        desc = str(item.get("description", "")).lower()
        if not any(word in desc for word in cls.ACTION_VERBS):
            errors.append("Description lacks actionable verb")

        # Check for time-bound (due_date format)
        due = str(item.get("due_date", ""))
        if due and not re.match(r"\d{4}-\d{2}-\d{2}", due):
            errors.append("Due date must be in YYYY-MM-DD format")

        return len(errors) == 0, errors

    @classmethod
    def parse_table(cls, text: str) -> list[dict[str, Any]]:
        """
        Parse SMART action items from markdown tables.

        A post-mortem can contain several tables; only the one with the
        ID/Description/Owner/Priority/Due Date columns yields items. Header
        and separator rows are skipped per table, not just for the first one
        (previously every subsequent table injected its header as data).
        """
        rows = [
            [cell.strip() for cell in line.strip().strip("|").split("|")]
            for line in text.splitlines()
            if line.strip().startswith("|")
        ]

        skip: set[int] = set()
        for index, cells in enumerate(rows):
            if not any(cells):
                continue
            if all(_TABLE_SEPARATOR.match(cell) for cell in cells if cell):
                skip.add(index)
                previous = index - 1
                if previous >= 0 and previous not in skip:
                    if any(
                        cell.lower() in _TABLE_HEADER_CELLS
                        for cell in rows[previous]
                    ):
                        skip.add(previous)

        items: list[dict[str, Any]] = []
        for index, cells in enumerate(rows):
            if index in skip or len(cells) < 5:
                continue
            # Fallback guard: a header row without a separator above it.
            if (
                cells[0].lower() == "id"
                and cells[1].lower().startswith("description")
            ):
                continue
            items.append(
                {
                    "id": cells[0],
                    "description": cells[1],
                    "owner": cells[2],
                    "priority": cells[3],
                    "due_date": cells[4],
                }
            )
        return items


# ---------------------------------------------------------------------------
# Stage dispatch: which validator runs after which pipeline stage
# ---------------------------------------------------------------------------
STAGE_VALIDATORS = {
    1: "AlertmanagerValidator",
    4: "KubectlValidator",
    6: "SMARTValidator",
}


def validate_stage_output(
    stage_index: int, text: str
) -> tuple[str, Optional[bool], list[str]]:
    """
    Run the validator attached to a pipeline stage.

    Returns ``(validator_name, is_valid, errors)``. Stages without a validator
    return ``("", None, [])``. The result is advisory: it is recorded and
    surfaced in the UI, but it never aborts a run.
    """
    if stage_index == 1:
        is_valid, errors = AlertmanagerValidator.validate(text)
        return "AlertmanagerValidator", is_valid, errors

    if stage_index == 4:
        commands = KubectlValidator.extract_commands(text)
        if not commands:
            return "KubectlValidator", False, ["no kubectl commands found"]
        errors = []
        for command in commands:
            ok, error = KubectlValidator.validate_command(command)
            if not ok:
                errors.append(f"{command}: {error}")
        return "KubectlValidator", not errors, errors

    if stage_index == 6:
        items = SMARTValidator.parse_table(text)
        if not items:
            return "SMARTValidator", False, ["no SMART action-item table found"]
        errors = []
        for item in items:
            ok, item_errors = SMARTValidator.validate_item(item)
            if not ok:
                errors.append(f"{item.get('id', '?')}: {'; '.join(item_errors)}")
        return "SMARTValidator", not errors, errors

    return "", None, []
