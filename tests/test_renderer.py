"""Tests for the LLM client and template renderer."""

from __future__ import annotations

from unittest.mock import patch

from src.core.renderer import TemplateRenderer


class TestTemplateRenderer:
    """Test the Jinja2 template renderer."""

    def test_all_templates_present(self):
        """All 7 templates must exist on disk."""
        missing = TemplateRenderer.validate_templates()
        assert missing == [], f"Missing templates: {missing}"

    def test_render_stage_0(self, simulation_params):
        """Stage 0 renders with scenario parameters."""
        output = TemplateRenderer.render("stage_0_scenario", simulation_params, {})
        assert "Scenario Architect" in output
        assert simulation_params["application_name"] in output
        assert simulation_params["hidden_cause"] in output

    def test_render_stage_1_includes_context(self, simulation_params):
        """Stage 1 renders with prior stage output injected."""
        prior = {"output_stage_0": "# SecureBank Pro Scenario"}
        output = TemplateRenderer.render("stage_1_alert", simulation_params, prior)
        assert "# SecureBank Pro Scenario" in output
        assert "Alertmanager" in output

    def test_render_missing_template(self):
        """Missing template raises TemplateNotFound."""
        import pytest
        from jinja2 import TemplateNotFound

        with pytest.raises(TemplateNotFound):
            TemplateRenderer.render("does_not_exist", {}, {})

    @patch("src.core.llm.re.sub")
    def test_strip_reasoning(self, mock_sub):
        """The reasoning sanitizer is applied to LLM output."""
        from src.core.llm import LLMClient

        LLMClient._strip_reasoning("<think>internal</think>visible")
        mock_sub.assert_called_once()


class TestRussianTemplates:
    """The ru/ prompt set must render cleanly before it can be compared."""

    STAGES = [
        "stage_0_scenario",
        "stage_1_alert",
        "stage_2_triage",
        "stage_3_rca",
        "stage_4_remediation",
        "stage_5_communication",
        "stage_6_postmortem",
    ]

    def test_all_russian_templates_render(self, simulation_params):
        """Every ru/ template renders with the default parameters."""
        for index, name in enumerate(self.STAGES):
            prior = {
                f"output_stage_{i}": f"выход этапа {i}" for i in range(index)
            }
            output = TemplateRenderer.render(f"ru/{name}", simulation_params, prior)
            assert len(output) > 500, f"{name} rendered only {len(output)} chars"
            assert "{{" not in output and "{%" not in output, name

    def test_control_parameters_are_localised(self, simulation_params):
        """English control values must not leak into a Russian prompt."""
        prior = {f"output_stage_{i}": "x" for i in range(5)}
        output = TemplateRenderer.render(
            "ru/stage_5_communication", simulation_params, prior
        )
        assert "сократический" not in output  # triage-only wording
        assert "ТЕХНИЧЕСКАЯ КОМАНДА" in output
        assert "БИЗНЕС-ЗАКАЗЧИКИ" in output
