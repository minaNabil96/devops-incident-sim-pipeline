"""Tests for validation tools."""

from __future__ import annotations

from src.tools.validators import (
    AlertmanagerValidator,
    KubectlValidator,
    SMARTValidator,
    validate_stage_output,
)


class TestAlertmanagerValidator:
    """Test Alertmanager JSON validation."""

    def test_valid_alertmanager_json(self):
        """Valid Alertmanager JSON should pass."""
        valid_json = """
        {
            "version": "4",
            "groupKey": "{}:{alertname=\\"Test\\"}",
            "status": "firing",
            "receiver": "test-receiver",
            "groupLabels": {"alertname": "Test"},
            "commonLabels": {"namespace": "production"},
            "alerts": [{"labels": {"namespace": "production"}}]
        }
        """
        is_valid, errors = AlertmanagerValidator.validate(valid_json)
        assert is_valid, f"Errors: {errors}"

    def test_invalid_namespace(self):
        """Wrong namespace should fail."""
        invalid_json = """
        {
            "version": "4",
            "groupKey": "test",
            "status": "firing",
            "receiver": "test",
            "groupLabels": {},
            "commonLabels": {"namespace": "wrong"},
            "alerts": []
        }
        """
        is_valid, errors = AlertmanagerValidator.validate(invalid_json)
        assert not is_valid
        assert any("namespace" in e.lower() for e in errors)

    def test_invalid_json(self):
        """Malformed JSON should fail."""
        is_valid, errors = AlertmanagerValidator.validate("{ not valid json")
        assert not is_valid
        assert "Invalid JSON" in errors[0]

    def test_missing_field(self):
        """Missing required field should be reported."""
        payload = """
        {
            "version": "4",
            "groupKey": "test",
            "status": "firing",
            "receiver": "test"
        }
        """
        is_valid, errors = AlertmanagerValidator.validate(payload)
        assert not is_valid
        assert any("groupLabels" in e for e in errors)


class TestKubectlValidator:
    """Test kubectl command validation."""

    def test_valid_kubectl_command(self):
        """Valid kubectl command should pass."""
        is_valid, error = KubectlValidator.validate_command(
            "kubectl get pods --namespace=production"
        )
        assert is_valid, f"Error: {error}"

    def test_missing_namespace(self):
        """Command without namespace should fail."""
        is_valid, error = KubectlValidator.validate_command("kubectl get pods")
        assert not is_valid
        assert "namespace" in error.lower()

    def test_wrong_namespace(self):
        """Command with non-production namespace should fail."""
        is_valid, error = KubectlValidator.validate_command(
            "kubectl get pods --namespace=payments"
        )
        assert not is_valid
        assert "production" in error.lower()

    def test_non_kubectl_command(self):
        """Non-kubectl commands should fail."""
        is_valid, error = KubectlValidator.validate_command("ls -la")
        assert not is_valid
        assert "kubectl" in error.lower()

    def test_extract_commands(self):
        """Extract kubectl commands from markdown code blocks."""
        text = """
        ```bash
        kubectl get pods --namespace=production
        kubectl scale deployment app --replicas=6 --namespace=production
        ```
        """
        commands = KubectlValidator.extract_commands(text)
        assert len(commands) == 2
        assert all(c.startswith("kubectl") for c in commands)

    def test_global_flag_before_verb(self):
        """`kubectl --namespace production get pods` is legal kubectl syntax."""
        is_valid, error = KubectlValidator.validate_command(
            "kubectl --namespace production get pods"
        )
        assert is_valid, error

    def test_pipeline_uses_first_segment(self):
        """A pipe to xargs must not make the verb look like the shell tool."""
        is_valid, error = KubectlValidator.validate_command(
            'kubectl --namespace production get pods -o jsonpath="{.items[*]}" '
            "| xargs -I{} kubectl --namespace production exec {} -- cat /log"
        )
        assert is_valid, error

    def test_heredoc_apply_defers_namespace_to_manifest(self):
        """`kubectl apply -f <<EOF` carries its namespace in metadata."""
        is_valid, error = KubectlValidator.validate_command("kubectl apply -f <<EOF")
        assert is_valid, error

    def test_manifest_file_defers_namespace_to_the_file(self):
        """`-f file.yaml` carries the namespace inside the manifest."""
        for cmd in (
            "kubectl apply -f limit-traffic-policy.yaml",
            "kubectl delete -f limit-traffic-policy.yaml",
            "kubectl apply --filename=networkpolicy.yaml",
            "kubectl get -f limit-traffic-policy.yaml",
        ):
            is_valid, error = KubectlValidator.validate_command(cmd)
            assert is_valid, f"{cmd}: {error}"

    def test_plain_read_still_requires_namespace(self):
        is_valid, error = KubectlValidator.validate_command("kubectl get pods")
        assert not is_valid
        assert "namespace" in error.lower()

    def test_namespace_flag_before_verb_must_be_production(self):
        is_valid, error = KubectlValidator.validate_command(
            "kubectl --namespace payments get pods"
        )
        assert not is_valid
        assert "production" in error.lower()

    def test_extract_commands_joins_line_continuations(self):
        text = """
        ```bash
        kubectl --namespace production exec -it redis-0 -- \\
          cat /etc/redis/redis.conf | grep maxclients
        ```
        """
        commands = KubectlValidator.extract_commands(text)
        assert len(commands) == 1
        assert "cat /etc/redis/redis.conf" in commands[0]
        assert KubectlValidator.validate_command(commands[0])[0]


class TestSMARTValidator:
    """Test SMART action item validation."""

    def test_valid_smart_item(self):
        """Valid SMART item should pass."""
        item = {
            "id": "PCI-1",
            "description": "Implement circuit breaker for Redis",
            "owner": "Platform Team",
            "priority": "P0",
            "due_date": "2024-06-07",
        }
        is_valid, errors = SMARTValidator.validate_item(item)
        assert is_valid, f"Errors: {errors}"

    def test_missing_due_date(self):
        """Missing due date should fail."""
        item = {
            "id": "PCI-1",
            "description": "Implement circuit breaker",
            "owner": "Platform Team",
            "priority": "P0",
        }
        is_valid, errors = SMARTValidator.validate_item(item)
        assert not is_valid
        assert any("due_date" in e for e in errors)

    def test_parse_table(self):
        """Parse SMART items from a markdown table."""
        table = """
        | ID | Description | Owner | Priority | Due Date |
        |----|-------------|-------|----------|----------|
        | PCI-1 | Implement circuit breaker | Platform Team | P0 | 2024-06-07 |
        | PCI-2 | Deploy WAF rule | Security Team | P0 | 2024-06-14 |
        """
        items = SMARTValidator.parse_table(table)
        assert len(items) == 2
        assert items[0]["id"] == "PCI-1"
        assert items[0]["owner"] == "Platform Team"

    def test_parse_table_skips_every_table_header(self):
        """A post-mortem has several tables; only true data rows are items."""
        text = """
| Metric | Value |
|--------|-------|
| MTTR | 42 min |

### 7. Action Items

| ID | Description | Owner | Priority | Due Date |
|----|-------------|-------|----------|----------|
| PCI-1 | Implement circuit breaker | Platform Team | P0 | 2024-06-07 |
| PCI-2 | Deploy WAF rule | Security Team | P0 | 2024-06-14 |
"""
        items = SMARTValidator.parse_table(text)
        assert [item["id"] for item in items] == ["PCI-1", "PCI-2"]

    def test_parse_table_without_separator(self):
        """Header rows are skipped even when the separator line is missing."""
        text = """
| ID | Description | Owner | Priority | Due Date |
| PCI-1 | Implement circuit breaker | Platform Team | P0 | 2024-06-07 |
"""
        items = SMARTValidator.parse_table(text)
        assert len(items) == 1
        assert items[0]["id"] == "PCI-1"

    def test_action_verbs_cover_common_imperatives(self):
        """Items starting with normal task verbs are not flagged as vague."""
        for verb in ("Enhance", "Develop", "Refactor", "Introduce", "Automate"):
            item = {
                "id": "PCI-9",
                "description": f"{verb} the Redis cache layer",
                "owner": "Platform Team",
                "priority": "P1",
                "due_date": "2024-06-07",
            }
            is_valid, errors = SMARTValidator.validate_item(item)
            assert is_valid, f"{verb}: {errors}"

    def test_non_iso_due_date_still_fails(self):
        """A human date is not time-bound in the documented format."""
        item = {
            "id": "PCI-3",
            "description": "Implement circuit breaker",
            "owner": "Platform Team",
            "priority": "P1",
            "due_date": "Week 2",
        }
        is_valid, errors = SMARTValidator.validate_item(item)
        assert not is_valid
        assert any("YYYY-MM-DD" in e for e in errors)


class TestStageValidationDispatch:
    """The pipeline runs one validator per artifact-producing stage."""

    def test_alertmanager_accepts_fenced_json(self):
        """Models fence JSON; the fence is presentation, not payload."""
        text = """```json
        {
            "version": "4",
            "groupKey": "{}:{alertname=\\"Test\\"}",
            "status": "firing",
            "receiver": "test-receiver",
            "groupLabels": {"alertname": "Test"},
            "commonLabels": {"namespace": "production"},
            "externalURL": "https://alertmanager.internal",
            "alerts": [{"status": "firing", "labels": {"namespace": "production"}}]
        }
        ```"""
        is_valid, errors = AlertmanagerValidator.validate(text)
        assert is_valid, errors

    def test_dispatch_assigns_validators_by_stage(self):
        """Stages 1/4/6 are checked; every other stage is not."""
        alert_json = (
            '{"version":"4","groupKey":"k","status":"firing",'
            '"receiver":"r","groupLabels":{},'
            '"commonLabels":{"namespace":"production"},'
            '"alerts":[{"labels":{"namespace":"production"}}]}'
        )
        kubectl_text = "```bash\nkubectl get pods --namespace=production\n```"
        smart_text = """
| ID | Description | Owner | Priority | Due Date |
|----|-------------|-------|----------|----------|
| PCI-1 | Implement circuit breaker | Platform Team | P0 | 2024-06-07 |
"""
        assert validate_stage_output(1, alert_json)[0] == "AlertmanagerValidator"
        assert validate_stage_output(4, kubectl_text)[0] == "KubectlValidator"
        assert validate_stage_output(6, smart_text)[0] == "SMARTValidator"
        assert validate_stage_output(0, "anything") == ("", None, [])

    def test_dispatch_reports_failures_without_raising(self):
        """A non-conforming artifact yields errors, not an exception."""
        name, ok, errors = validate_stage_output(1, '{"alerts": []}')
        assert name == "AlertmanagerValidator"
        assert ok is False
        assert any("version" in error for error in errors)

        name, ok, errors = validate_stage_output(4, "no commands here")
        assert name == "KubectlValidator"
        assert ok is False
        assert errors

        name, ok, errors = validate_stage_output(6, "no table here")
        assert name == "SMARTValidator"
        assert ok is False
        assert errors