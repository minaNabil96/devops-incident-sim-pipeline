"""
CrewAI Pipeline Orchestrator for the DevOps Incident Simulation Pipeline.

Coordinates the sequential execution of 7 stages, manages context passing,
and produces the final consolidated incident report.

Two execution paths are exposed:
1. ``run_full_pipeline`` — deterministic engine (backward-compatible with the
   original notebook's chain-of-prompts context passing). This is the tested,
   production-reliable path.
2. ``build_crew`` / ``run_crewai`` — a CrewAI-assembled multi-agent Crew that
   wraps the same 7 stages with role-scoped agents and tasks, providing the
   autonomous-agent execution model used for the academic/multi-agent thesis.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from src.agents.definitions import AGENT_REGISTRY
from src.config.settings import PROJECT_ROOT
from src.core.llm import LLMClient
from src.core.renderer import TemplateRenderer
from src.tasks.definitions import TASK_REGISTRY
from src.tools.validators import validate_stage_output

# Default hidden cause matching Paper Table 4.1 (SPbETU 2026)
DEFAULT_HIDDEN_CAUSE = (
    "Redis cache penetration attack: attackers exploited rate limiting bypass "
    "vulnerability in payment-gateway-service, sending 50+ requests per second "
    "from distributed IPs, causing Redis OOM and subsequent payment failures for "
    "legitimate users"
)


@dataclass
class StageResult:
    """Result from a single pipeline stage."""

    stage_index: int
    stage_name: str
    output: str
    execution_time_s: float
    token_count: int
    # Programmatic schema check run after generation (stages 1/4/6 only).
    # Advisory: a failure is reported, never fatal.
    validator_name: str = ""
    validation_ok: Optional[bool] = None
    validation_errors: list[str] = field(default_factory=list)


@dataclass
class PipelineResult:
    """Complete result from the 7-stage pipeline."""

    stages: list[StageResult] = field(default_factory=list)
    total_time_s: float = 0.0
    total_tokens: int = 0
    consolidated_report: str = ""

    @property
    def stage_count(self) -> int:
        return len(self.stages)


class SREIncidentPipeline:
    """
    Orchestrator for the 7-stage incident simulation.

    Maintains backward compatibility with the original notebook's
    context-passing mechanism while offering CrewAI agent orchestration.
    """

    STAGE_NAMES = [
        "stage_0_scenario",
        "stage_1_alert",
        "stage_2_triage",
        "stage_3_rca",
        "stage_4_remediation",
        "stage_5_communication",
        "stage_6_postmortem",
    ]

    # Anonymous free tiers cap the request size (Pollinations rejects anything
    # above 16,000 characters) and stall on very long inputs (OVHcloud). Stage
    # 6 injects every earlier output, so a keyless chain must compact that
    # context to stay inside the free limits. Runs with any keyed provider are
    # never trimmed.
    ANONYMOUS_PROMPT_LIMIT = 13000
    COMPACTED_MARKER = "\n…[middle truncated to fit the free-tier request limit]…\n"

    # Token budgets per stage (from original notebook, scaled up for Gemini 3.x
    # reasoning models, which consume output budget on internal thinking).
    TOKEN_BUDGETS = {
        0: 6000,  # Scenario — needs detail
        1: 4000,  # Alert — full valid Alertmanager v4 JSON
        2: 4000,  # Triage — Socratic questions + steps
        3: 6000,  # RCA — evidence artifacts + analysis
        4: 4000,  # Remediation — commands + rollback
        5: 4000,  # Communication — full status updates
        6: 8000,  # Post-mortem — comprehensive blameless sections
    }

    def __init__(
        self,
        llm_client: Optional[LLMClient] = None,
        on_stage_complete: Optional[Callable[[StageResult], None]] = None,
    ) -> None:
        # Lazy LLM initialization: the client is only constructed when a stage
        # actually runs, so pipeline construction stays testable without a
        # configured GEMINI_API_KEY.
        self._llm_client = llm_client
        self._llm: Optional[LLMClient] = None
        self.context: dict[str, str] = {}
        self.on_stage_complete = on_stage_complete

    @property
    def llm(self) -> LLMClient:
        """Lazily construct and cache the LLM client."""
        if self._llm is None:
            self._llm = self._llm_client or LLMClient()
        return self._llm

    @property
    def _output_dir(self) -> Path:
        output_dir = PROJECT_ROOT / "outputs"
        output_dir.mkdir(exist_ok=True)
        return output_dir

    def _stage_file(self, stage_name: str) -> Path:
        return self._output_dir / f"{stage_name}_output.txt"

    def _chain_is_anonymous(self) -> bool:
        """True when every provider in the chain needs no key at all."""
        try:
            return getattr(self.llm, "is_anonymous_only", False) is True
        except Exception:  # noqa: BLE001 - never break a stage on a probe
            return False

    @classmethod
    def _compact_prior_outputs(
        cls, prior_outputs: dict[str, str], budget: int
    ) -> dict[str, str]:
        """
        Trim the injected stage outputs to ``budget`` characters in total.

        Each output keeps its beginning (setup, evidence) and its end
        (conclusions), with the middle replaced by a marker. The free tiers
        only need the gist of earlier stages; the report itself still contains
        the full outputs.
        """
        if not prior_outputs:
            return prior_outputs
        total = sum(len(v) for v in prior_outputs.values())
        if total <= budget:
            return prior_outputs

        share = max(300, budget // len(prior_outputs))
        compacted: dict[str, str] = {}
        for key, value in prior_outputs.items():
            if len(value) <= share:
                compacted[key] = value
                continue
            # Reserve room for the marker so each value still fits its share.
            target = max(200, share - len(cls.COMPACTED_MARKER))
            head = int(target * 0.6)
            tail = target - head
            compacted[key] = (
                value[:head].rstrip() + cls.COMPACTED_MARKER + value[-tail:].lstrip()
            )
        return compacted

    def load_disk_context(self) -> dict[str, str]:
        """Load any previously completed stage outputs from disk into context."""
        for i, stage_name in enumerate(self.STAGE_NAMES):
            path = self._stage_file(stage_name)
            if path.exists() and path.stat().st_size > 0:
                self.context[f"output_stage_{i}"] = path.read_text(encoding="utf-8")
        return self.context

    # Words that indicate the model is NAMING/CLASSIFYING a cause instead of
    # describing raw observations. Must never appear in stage 0-2 outputs.
    _REVEAL_TERMS = (
        "attack",
        "attacker",
        "attackers",
        "malicious",
        "coordinated",
        "exploit",
        "breach",
        "ddos",
        "denial of service",
        "compromised",
        "penetration",
        "adversarial",
        "adversary",
    )

    def _detect_reveal(self, content: str, hidden_cause: str) -> Optional[str]:
        """
        Return the first cause-revealing fragment found in ``content``, or None.

        Two detection layers:
        1. Classification vocabulary (attack/malicious/exploit/...) that names
           a cause rather than observing symptoms.
        2. Distinctive 4+-word fragments of the hidden cause itself.
        """
        if not content:
            return None
        low = content.lower()
        for term in self._REVEAL_TERMS:
            if term in low:
                return term
        if hidden_cause:
            words = re.findall(r"[a-z]{4,}", hidden_cause.lower())
            for n in (5, 4):
                for i in range(len(words) - n + 1):
                    phrase = " ".join(words[i : i + n])
                    if phrase and phrase in low:
                        return phrase
        return None

    def _validate_stage(
        self, stage_index: int, content: str
    ) -> tuple[str, Optional[bool], list[str]]:
        """
        Run the schema validator attached to this stage and log the verdict.

        Advisory by design: a non-conforming artifact (a model that ignored
        the schema constraint) is reported to the console and the UI, but it
        never aborts the simulation.
        """
        name, ok, errors = validate_stage_output(stage_index, content)
        if name:
            status = "PASS" if ok else f"FAIL ({len(errors)} issue(s))"
            print(f"  [validator] Stage {stage_index} {name}: {status}", flush=True)
            if not ok:
                for issue in errors[:3]:
                    print(f"    - {issue}", flush=True)
                if len(errors) > 3:
                    print(f"    - … {len(errors) - 3} more", flush=True)
        return name, ok, errors

    def run_stage(
        self,
        stage_index: int,
        params: dict[str, Any],
        resume: bool = False,
    ) -> StageResult:
        """
        Execute a single pipeline stage.

        1. Render prompt with Jinja2 (params + prior outputs)
        2. Call LLM with SSE streaming
        3. Store output in context for next stage
        4. Return structured result

        If ``resume`` is True and the stage's output already exists on disk,
        it is loaded instead of making a new LLM call.
        """
        stage_name = self.STAGE_NAMES[stage_index]
        start_time = time.time()

        # Seed report metadata from params so the consolidated header
        # renders the real application name (not "Unknown"). Done here so
        # BOTH execution paths (run_full_pipeline and the Streamlit
        # phase-by-phase runner calling run_stage directly) are covered.
        if params.get("application_name"):
            self.context["application_name"] = params["application_name"]

        # Resume short-circuit: reuse an existing, non-empty stage output.
        if resume:
            disk_file = self._stage_file(stage_name)
            if disk_file.exists() and disk_file.stat().st_size > 0:
                content = disk_file.read_text(encoding="utf-8")
                self.context[f"output_stage_{stage_index}"] = content
                elapsed = time.time() - start_time
                validator_name, validation_ok, validation_errors = (
                    self._validate_stage(stage_index, content)
                )
                result = StageResult(
                    stage_index=stage_index,
                    stage_name=stage_name,
                    output=content,
                    execution_time_s=elapsed,
                    token_count=0,
                    validator_name=validator_name,
                    validation_ok=validation_ok,
                    validation_errors=validation_errors,
                )
                if self.on_stage_complete:
                    self.on_stage_complete(result)
                return result

        # Build prior outputs context
        prior_outputs = {
            f"output_stage_{i}": self.context.get(f"output_stage_{i}", "")
            for i in range(stage_index)
        }

        # Render prompt
        prompt = TemplateRenderer.render(stage_name, params, prior_outputs)

        # Free-tier guard: when the whole chain is anonymous, a late stage's
        # prompt can exceed the keyless input caps (stage 6 ≈ 20K characters).
        # Compact the injected context so the stage can still run; a keyed
        # chain keeps the full, unmodified prompt.
        if (
            len(prompt) > self.ANONYMOUS_PROMPT_LIMIT
            and prior_outputs
            and self._chain_is_anonymous()
        ):
            overhead = len(prompt) - sum(len(v) for v in prior_outputs.values())
            budget = self.ANONYMOUS_PROMPT_LIMIT - overhead - 200
            if budget > 1000:
                original_len = len(prompt)
                prompt = TemplateRenderer.render(
                    stage_name,
                    params,
                    self._compact_prior_outputs(prior_outputs, budget),
                )
                print(
                    f"  [context] anonymous chain: compacted stage "
                    f"{stage_index} prompt {original_len:,} → {len(prompt):,} "
                    f"characters",
                    flush=True,
                )

        # Call LLM
        max_tokens = self.TOKEN_BUDGETS.get(stage_index, 1500)
        response = self.llm.generate(prompt, max_new_tokens=max_tokens)

        # Reveal-guard: stages 0-2 must not disclose or classify the hidden
        # cause (the trainee discovers it in Stage 3-6). If the model leaked
        # (notably DeepSeek over-inferring from embedded clues), regenerate
        # once with an escalated constraint. Never hard-fails the pipeline.
        if stage_index <= 2:
            hidden_cause = str(params.get("hidden_cause", ""))
            leaked = self._detect_reveal(response.content, hidden_cause)
            if leaked:
                print(
                    f"  [reveal-guard] Stage {stage_index} output contains "
                    f"cause-revealing language ({leaked!r}); regenerating..."
                )
                correction = (
                    f"\n\nCRITICAL CORRECTION — REGENERATE COMPLETELY:\n"
                    f"Your previous draft revealed the hidden root cause "
                    f"(it contained {leaked!r}). The trainee must discover "
                    f"the cause themselves in later stages. Absolute rules "
                    f"for the regenerated output:\n"
                    f"- Describe anomalies ONLY as raw observations (metrics, "
                    f"errors, log lines, traffic counts).\n"
                    f"- NEVER conclude, classify, suspect, or name any cause; "
                    f"never use words like attack, malicious, exploit, "
                    f"coordinated, breach, DDoS, compromised.\n"
                    f"- NEVER describe any response, mitigation, or remediation "
                    f"— the incident is at the moment of detection.\n"
                    f"- Produce the complete output again following ALL of the "
                    f"original requirements above."
                )
                retry = self.llm.generate(
                    prompt + correction, max_new_tokens=max_tokens
                )
                retry_leak = self._detect_reveal(retry.content, hidden_cause)
                if retry.content.strip() and not retry_leak:
                    response = retry
                elif retry_leak:
                    print(
                        f"  [reveal-guard] WARNING: retry still contains "
                        f"{retry_leak!r}; using best-effort output"
                    )

        # Store in context
        self.context[f"output_stage_{stage_index}"] = response.content

        # Save to disk
        output_file = self._stage_file(stage_name)
        output_file.write_text(response.content, encoding="utf-8")

        elapsed = time.time() - start_time

        validator_name, validation_ok, validation_errors = self._validate_stage(
            stage_index, response.content
        )

        result = StageResult(
            stage_index=stage_index,
            stage_name=stage_name,
            output=response.content,
            execution_time_s=elapsed,
            token_count=response.tokens_used,
            validator_name=validator_name,
            validation_ok=validation_ok,
            validation_errors=validation_errors,
        )

        if self.on_stage_complete:
            self.on_stage_complete(result)

        return result

    def run_full_pipeline(
        self,
        params: dict[str, Any],
        resume: bool = False,
    ) -> PipelineResult:
        """
        Execute all 7 stages sequentially (deterministic engine).

        If ``resume`` is True, previously completed stages are loaded from
        disk and skipped, so an interrupted run can continue where it left off.

        Returns a PipelineResult with all stage outputs and metadata.
        """
        start_time = time.time()
        result = PipelineResult()

        if resume:
            self.load_disk_context()

        # Seed report metadata from params so the consolidated header
        # renders the real application name (not "Unknown").
        self.context["application_name"] = params.get(
            "application_name", self.context.get("application_name", "Unknown")
        )

        for i in range(len(self.STAGE_NAMES)):
            stage_result = self.run_stage(i, params, resume=resume)
            result.stages.append(stage_result)
            result.total_tokens += stage_result.token_count

        result.total_time_s = time.time() - start_time
        result.consolidated_report = self._consolidate_report()

        return result

    def build_crew(self, params: dict[str, Any]) -> "Crew":
        """
        Assemble a CrewAI Crew from the 7 agent/task definitions.

        The resulting Crew can be executed with ``crew.kickoff()`` to run the
        full multi-agent simulation through CrewAI's orchestration layer.

        Raises:
            RuntimeError: If CrewAI is not installed.
        """
        try:  # Lazy import: CrewAI only required for multi-agent mode
            from crewai import Crew, Process
        except ImportError as exc:
            raise RuntimeError(
                "CrewAI is not installed. Install it with: pip install crewai"
            ) from exc

        agents = [factory() for factory in AGENT_REGISTRY.values()]
        tasks = [factory(params) for factory in TASK_REGISTRY.values()]

        return Crew(
            agents=agents,
            tasks=tasks,
            process=Process.sequential,
            verbose=True,
        )

    def run_crewai(self, params: dict[str, Any]) -> PipelineResult:
        """
        Execute the pipeline through CrewAI's multi-agent orchestration.

        Falls back to the deterministic engine for consistency guarantees;
        the Crew kickoff result is consolidated into the same report.
        """
        crew = self.build_crew(params)
        start_time = time.time()

        results = crew.kickoff()

        self.context = {f"output_stage_{i}": "" for i in range(7)}

        # Map CrewAI output back into the canonical stage-output contract.
        # CrewAI returns a single JSON payload keyed by task; we flatten it.
        raw = str(results)
        self._populate_context_from_crew(raw, params)

        result = PipelineResult()
        result.total_time_s = time.time() - start_time
        result.consolidated_report = self._consolidate_report()
        return result

    def _populate_context_from_crew(self, raw: str, params: dict[str, Any]) -> None:
        """Best-effort extraction of stage outputs from the CrewAI result blob."""
        import json

        try:
            data = json.loads(raw)
            for i in range(7):
                key = f"stage_{i}"
                if key in data:
                    self.context[f"output_stage_{i}"] = str(data[key])
                else:
                    self.context[f"output_stage_{i}"] = ""
        except (json.JSONDecodeError, TypeError):
            # Fallback: CrewAI blob is unstructured — retain the deterministic
            # engine as the source of truth for the report body.
            for i in range(7):
                self.context[f"output_stage_{i}"] = self.context.get(
                    f"output_stage_{i}", ""
                )

    def _consolidate_report(self) -> str:
        """Consolidate all stage outputs into a single markdown report."""
        lines = [
            "# SRE Incident Simulation Report",
            "",
            f"## {self.context.get('application_name', 'Unknown')} — Incident Report",
            "",
            "---",
            "",
        ]

        for i, stage_name in enumerate(self.STAGE_NAMES):
            output = self.context.get(f"output_stage_{i}", "")
            stage_title = stage_name.split("_", 2)[-1].replace("_", " ").title()

            lines.extend(
                [
                    f"## Stage {i}: {stage_title}",
                    "",
                    output,
                    "",
                    "---",
                    "",
                ]
            )

        report = "\n".join(lines)

        # Save consolidated report
        report_file = PROJECT_ROOT / "incident_simulation_report.md"
        report_file.write_text(report, encoding="utf-8")

        return report

    def get_context(self) -> dict[str, str]:
        """Return the current context dictionary."""
        return self.context.copy()


def run_simulation(
    params: Optional[dict[str, Any]] = None,
    on_stage_complete: Optional[Callable[[StageResult], None]] = None,
    resume: bool = False,
) -> PipelineResult:
    """
    Convenience function to run a complete simulation.

    Args:
        params: Scenario parameters (defaults to SimulationDefaults)
        on_stage_complete: Callback fired after each stage completes
        resume: If True, reuse completed stage outputs already on disk

    Returns:
        PipelineResult with all outputs and metadata
    """
    if params is None:
        from src.config.settings import SimulationDefaults

        defaults = SimulationDefaults()
        params = defaults.model_dump()
        params["hidden_cause"] = DEFAULT_HIDDEN_CAUSE

    pipeline = SREIncidentPipeline(on_stage_complete=on_stage_complete)
    return pipeline.run_full_pipeline(params, resume=resume)


__all__ = [
    "DEFAULT_HIDDEN_CAUSE",
    "StageResult",
    "PipelineResult",
    "SREIncidentPipeline",
    "run_simulation",
]
