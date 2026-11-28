"""
Streamlit Frontend for the DevOps Incident Simulation Pipeline.

Provides an interactive UI for trainees to:
1. Configure incident parameters
2. Trigger simulations
3. Watch real-time agent execution
4. View generated reports
"""

from __future__ import annotations

import html
import json
import sys
from pathlib import Path

# Build marker: bump when shipping deploy-relevant changes. Visible in the
# sidebar so it is immediately obvious whether the deployed code is current.
APP_BUILD = (
    "profile-chains v5 — cloud: Gemini 3.5 Flash-Lite → 3.1 Flash-Lite → "
    "3.8 Flash → GigaChat RU → keyless; local: Polza.AI DeepSeek V4.1 Flash "
    "1017; post-stage schema validators"
)

# Ensure the project root is importable regardless of launch directory
# (Streamlit / standalone script runs insert their own dir into sys.path).
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from datetime import datetime
from typing import Any

import streamlit as st
import streamlit.components.v1 as stc

from src.config.settings import SimulationDefaults
from src.pipeline import (
    DEFAULT_HIDDEN_CAUSE,
    PipelineResult,
    StageResult,
    SREIncidentPipeline,
)

# ---------------------------------------------------------------------------
# Page configuration
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="DevOps Incident Simulator",
    page_icon="🚨",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ---------------------------------------------------------------------------
# Custom styling
# ---------------------------------------------------------------------------
st.markdown(
    """
    <style>
        .stage-complete { color: #00C853; font-weight: bold; }
        .stage-running  { color: #FF6F00; font-weight: bold; }
        .stage-pending  { color: #9E9E9E; }
        .metric-card    { border: 1px solid #31333F; border-radius: 8px;
                          padding: 12px; background: #0E1117; }
    </style>
    """,
    unsafe_allow_html=True,
)


# ---------------------------------------------------------------------------
# Session state
# ---------------------------------------------------------------------------
def init_session_state() -> None:
    """Initialize Streamlit session state."""
    st.session_state.setdefault("pipeline", None)
    st.session_state.setdefault("pipeline_result", None)  # finalized PipelineResult
    st.session_state.setdefault("is_running", False)
    st.session_state.setdefault("current_stage", -1)
    st.session_state.setdefault("stage_outputs", {})
    st.session_state.setdefault("stage_results", [])  # ordered StageResult list
    st.session_state.setdefault("start_ts", None)
    st.session_state.setdefault("run_params", None)
    st.session_state.setdefault("run_params_ready", False)
    st.session_state.setdefault("run_error", None)
    st.session_state.setdefault("provider_probe", None)


# ---------------------------------------------------------------------------
# Sidebar: provider health check
# ---------------------------------------------------------------------------
def render_provider_diagnostics() -> None:
    """
    On-demand provider health check.

    A deployed app hides its server logs, so "the simulation failed" is hard
    to diagnose. One tiny request per provider exposes the real reason: a bad
    key (401), a geo/entitlement block (400/403), or an exhausted quota (429).
    """
    with st.sidebar.expander("🔌 Provider diagnostics"):
        st.caption(
            "Sends one tiny request to every configured provider and reports "
            "the exact reason each one failed. Anonymous tiers are not probed."
        )
        st.caption(
            "Tip: a free `GROQ_API_KEY` (200K tokens/day) is the most reliable "
            "tier — add it under Settings → Secrets. **In Russia**, use "
            "`GIGACHAT_AUTHORIZATION_KEY` instead (Sber freemium: 365M tokens "
            "for 12 months, no card, no VPN)."
        )
        if st.button("Test providers", use_container_width=True, key="probe_btn"):
            try:
                from src.core.llm import LLMClient

                with st.spinner("Probing providers…"):
                    st.session_state.provider_probe = LLMClient().probe_providers()
            except Exception as exc:  # noqa: BLE001 - never break the sidebar
                st.session_state.provider_probe = [
                    {
                        "name": "configuration",
                        "model": "-",
                        "ok": False,
                        "status": None,
                        "detail": f"{type(exc).__name__}: {exc}",
                    }
                ]

        probe = st.session_state.get("provider_probe")
        if not probe:
            return
        for row in probe:
            if row.get("skipped"):
                st.markdown(
                    f"➖ **{row['name']}** · `{row['model']}`  \n"
                    f"<small>{html.escape(row['skipped'])}</small>",
                    unsafe_allow_html=True,
                )
                continue
            icon = "✅" if row.get("ok") else "❌"
            line = f"{icon} **{row['name']}** · `{row['model']}`"
            if not row.get("ok"):
                status = row.get("status")
                prefix = f"HTTP {status}: " if status else ""
                detail = (row.get("detail") or "").replace("\n", " ")[:180]
                # Provider bodies are untrusted text: escape before injecting HTML.
                line += (
                    f"  \n<small>{html.escape(prefix + detail)}</small>"
                )
            st.markdown(line, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Sidebar: parameter configuration
# ---------------------------------------------------------------------------
def render_sidebar() -> dict[str, Any]:
    """Render the parameter configuration sidebar."""
    st.sidebar.title("⚙️ Simulation Parameters")
    d = SimulationDefaults()

    with st.sidebar.expander("🏢 Application Context", expanded=True):
        application_type = st.text_input("Application Type", d.application_type)
        application_name = st.text_input("Application Name", d.application_name)
        service_name = st.text_input("Service Name", d.service_name)
        tech_stack = st.text_area("Tech Stack", d.tech_stack, height=80)

    with st.sidebar.expander("🔥 Incident Configuration"):
        hidden_cause = st.text_area(
            "Hidden Root Cause",
            DEFAULT_HIDDEN_CAUSE,
            height=110,
            help="The actual cause that trainees must discover",
        )
        severity_level = st.selectbox(
            "Severity", ["critical", "high", "medium", "low"], index=0
        )
        incident_trigger = st.text_input("Trigger", d.incident_trigger)
        impact_duration = st.text_input("Impact Duration", d.impact_duration)

    with st.sidebar.expander("👤 Trainee Profile"):
        engineer_level = st.selectbox(
            "Engineer Level", ["junior", "mid-level", "senior"], index=1
        )
        teaching_mode = st.selectbox(
            "Teaching Mode", ["socratic", "guided", "direct"], index=0
        )

    with st.sidebar.expander("📊 Output Configuration"):
        evidence_lines = st.slider("Evidence Lines", 10, 30, int(d.evidence_lines))
        action_items_count = st.slider("Action Items", 2, 8, d.action_items_count)
        blameless_mode = st.selectbox(
            "Blameless Mode", ["strict", "moderate"], index=0
        )

    st.sidebar.markdown("---")
    st.sidebar.markdown(
        "<div style='font-size:0.85rem;color:#9E9E9E;line-height:1.5;'>"
        "👤 <b>Ханна М. Н.</b><br>"
        "🎓 СПбГЭТУ «ЛЭТИ» (SPbETU)<br>"
        "<span style='font-size:0.78rem;'>Производственная практика · 2026</span>"
        "</div>",
        unsafe_allow_html=True,
    )

    # Deployment diagnostic: makes it obvious whether the running app has the
    # latest code (and which providers are configured) without reading logs.
    try:
        from src.core.llm import describe_provider_chain

        _labels = describe_provider_chain()
        _chain = " → ".join(_labels) or "⚠️ no provider configured"
        st.sidebar.caption(f"⚙️ Build: {APP_BUILD}")
        st.sidebar.caption(f"LLM chain: {_chain}")

        # Be explicit about the known limitation before the run starts: the
        # anonymous tiers have small per-IP quotas and prompt caps, so late
        # stages may fail even though early stages succeeded.
        if _labels and all("(keyless" in label for label in _labels):
            st.sidebar.warning(
                "Only anonymous free tiers are configured. They need no account "
                "but are rate-limited per IP and cap the prompt size, so a full "
                "run may stop at a late stage. Add a free `GROQ_API_KEY` (or "
                "`GIGACHAT_AUTHORIZATION_KEY` in Russia) under **Settings → "
                "Secrets** for a guaranteed chain.",
                icon="⚠️",
            )
    except Exception:  # noqa: BLE001 - diagnostics must never break the app
        st.sidebar.caption(f"⚙️ Build: {APP_BUILD}")

    render_provider_diagnostics()

    return {
        **d.model_dump(),
        **{
            "application_type": application_type,
            "application_name": application_name,
            "service_name": service_name,
            "tech_stack": tech_stack,
            "hidden_cause": hidden_cause,
            "severity_level": severity_level,
            "incident_trigger": incident_trigger,
            "impact_duration": impact_duration,
            "engineer_level": engineer_level,
            "teaching_mode": teaching_mode,
            "evidence_lines": str(evidence_lines),
            "action_items_count": action_items_count,
            "blameless_mode": blameless_mode,
        },
    }


# ---------------------------------------------------------------------------
# Progress + execution callback
# ---------------------------------------------------------------------------
STAGE_ICONS = [
    ("Stage 0", "🏗️", "Scenario"),
    ("Stage 1", "🚨", "Alert"),
    ("Stage 2", "🔍", "Triage"),
    ("Stage 3", "📊", "RCA"),
    ("Stage 4", "🔧", "Remediation"),
    ("Stage 5", "📢", "Communication"),
    ("Stage 6", "📝", "Post-mortem"),
]

STAGE_COUNT = len(STAGE_ICONS)


def render_stage_progress() -> None:
    """Render the 7-stage progress indicator (incl. live timing)."""
    cols = st.columns(STAGE_COUNT)
    for i, (_, icon, name) in enumerate(STAGE_ICONS):
        with cols[i]:
            status = ""
            done = i < st.session_state.current_stage
            running = i == st.session_state.current_stage
            if done:
                # show per-stage duration if available
                sr = _stage_result(i)
                label = f"{_duration_seconds(sr)}"
                st.markdown(
                    f"<p class='stage-complete'>{icon}{name}<br>"
                    f"<small>&#9200; {label}</small></p>",
                    unsafe_allow_html=True,
                )
            elif running:
                st.markdown(
                    f"<p class='stage-running'>{icon} {name}<br>"
                    f"<small>&#9203; running…</small></p>",
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(
                    f"<p class='stage-pending'>{icon} {name}</p>",
                    unsafe_allow_html=True,
                )


def _duration_seconds(sr: StageResult | None) -> str:
    if sr is None:
        return "--"
    return f"{sr.execution_time_s:.0f}s"


def _stage_result(i: int) -> StageResult | None:
    results = st.session_state.stage_results
    for sr in results:
        if sr.stage_index == i:
            return sr
    return None


def _elapsed() -> str:
    if not st.session_state.start_ts:
        return "0s"
    return f"{(datetime.now() - st.session_state.start_ts).total_seconds():.0f}s"


@st.cache_data(show_spinner=False)
def _render_pdf(markdown: str) -> bytes | None:
    """
    Render the consolidated report to PDF bytes (cached by content).

    Returns None if PDF generation fails, so a rendering edge case never
    takes down the whole results page — the Markdown download stays available.
    """
    try:
        from src.core.pdf import markdown_to_pdf

        return markdown_to_pdf(markdown)
    except Exception:  # noqa: BLE001 - PDF is best-effort, MD is the source of truth
        return None


def _copy_button(label: str, text: str) -> None:
    """Render a copy-to-clipboard button driven by a small embedded JS snippet."""
    payload = json.dumps(text)  # JS-safe string literal
    label_js = json.dumps(label)
    js = (
        "function _copy(){"
        "  var ta=document.createElement('textarea');"
        "  ta.value=" + payload + ";"
        "  ta.style.position='fixed';ta.style.opacity='0';"
        "  document.body.appendChild(ta);"
        "  ta.focus();ta.select();"
        "  var ok=false;"
        "  try{ok=document.execCommand('copy');}catch(e){}"
        "  var btn=document.getElementById('_cbbtn');"
        "  if(ok){btn.textContent='\u2713 Copied';}"
        "  else if(navigator.clipboard&&window.isSecureContext){"
        "    navigator.clipboard.writeText(" + payload + ").then(function(){btn.textContent='\u2713 Copied';});"
        "  }else{btn.textContent='Copy failed, use the code box below';}"
        "  document.body.removeChild(ta);"
        "  setTimeout(function(){btn.textContent=" + label_js + ";},2500);"
        "}"
    )
    stc.html(
        "<style>"
        "#_cbbtn{width:100%;height:100%;padding:7px 12px;border:none;border-radius:8px;"
        "background:#FF4B4B;color:#fff;cursor:pointer;font-family:inherit;font-size:0.9rem;}"
        "</style>"
        "<script>" + js + "</script>"
        "<button id='_cbbtn' onclick='_copy()'>" + label + "</button>",
        height=56,
        scrolling=False,
    )


def start_run(params: dict[str, Any]) -> None:
    """Kick off a phase-by-phase simulation run."""
    st.session_state.pipeline = SREIncidentPipeline()
    st.session_state.stage_results = []
    st.session_state.current_stage = 0
    st.session_state.is_running = True
    st.session_state.start_ts = datetime.now()
    st.session_state.run_params = params
    st.session_state.run_params_ready = True
    st.session_state.run_error = None


def advance_pipeline() -> None:
    """
    Execute exactly one stage per script rerun, then rerun so the browser
    receives the accumulated output before the next stage begins.
    """
    if not st.session_state.get("run_params_ready"):
        return
    pipe = st.session_state.pipeline
    idx = st.session_state.current_stage

    # Nothing left to run -> finalize
    if idx >= STAGE_COUNT:
        _finalize_and_rerun(pipe)
        return

    params = st.session_state.run_params
    try:
        with st.spinner(f"Running {STAGE_ICONS[idx][2]} stage…"):
            stage_result = pipe.run_stage(idx, params)
    except Exception as exc:  # noqa: BLE001 - surface a readable failure in the UI
        st.session_state.run_error = f"{type(exc).__name__}: {exc}"
        st.session_state.run_params_ready = False
        st.session_state.is_running = False
        st.rerun()
        return

    st.session_state.stage_results.append(stage_result)
    st.session_state.current_stage = idx + 1
    st.session_state.is_running = idx + 1 < STAGE_COUNT
    st.rerun()


def _finalize_and_rerun(pipe: SREIncidentPipeline) -> None:
    """Consolidate the report, store PipelineResult, and stop the runner."""
    report = pipe._consolidate_report()  # noqa: SLF001 - internal helper
    results = st.session_state.stage_results
    total_tokens = sum(sr.token_count for sr in results)
    total_time = 0.0
    if st.session_state.start_ts:
        total_time = (datetime.now() - st.session_state.start_ts).total_seconds()

    pr = PipelineResult(
        stages=results,
        total_time_s=total_time,
        total_tokens=total_tokens,
        consolidated_report=report,
    )
    st.session_state.pipeline_result = pr
    st.session_state.run_params_ready = False
    st.session_state.is_running = False
    st.session_state.current_stage = STAGE_COUNT
    st.rerun()


# ---------------------------------------------------------------------------
# Results rendering
# ---------------------------------------------------------------------------
def render_results() -> None:
    """Render the simulation results dashboard (incremental, phase by phase)."""
    result = st.session_state.pipeline_result
    results = st.session_state.stage_results

    # Live metrics while running
    total_tokens = sum(sr.token_count for sr in results)
    done = len(results)
    mcol1, mcol2, mcol3 = st.columns(3)
    mcol1.metric("Elapsed", _elapsed())
    mcol2.metric("Stages Completed", f"{done}/{STAGE_COUNT}")
    mcol3.metric("Tokens Used", total_tokens)

    st.markdown("---")

    # Phase-by-phase stage outputs (appear as each stage completes)
    if results:
        for sr in results:
            icon = STAGE_ICONS[sr.stage_index][1]
            short = sr.stage_name.replace("stage_", "").replace("_", " ").title()
            # Schema verdict from the post-generation validator (stages 1/4/6).
            badge = ""
            if sr.validation_ok is True:
                badge = " · ✅ schema OK"
            elif sr.validation_ok is False:
                badge = f" · ⚠️ {len(sr.validation_errors)} schema issue(s)"
            with st.expander(
                f"{icon} {short} — {_duration_seconds(sr)} · {sr.token_count} tokens{badge}",
                expanded=sr.stage_index == len(results) - 1,
            ):
                st.markdown(sr.output)
                if sr.validation_ok is False and sr.validator_name:
                    st.warning(
                        f"**{sr.validator_name}** flagged "
                        f"{len(sr.validation_errors)} issue(s) in this artifact. "
                        "The run continues — the text above is still usable.",
                        icon="⚠️",
                    )
                    st.caption(
                        "\n".join(f"- `{err}`" for err in sr.validation_errors[:6])
                    )

    # Final consolidated report + export once finished
    if result is not None and not st.session_state.is_running:
        st.markdown("---")
        st.subheader("📄 Consolidated Report")
        md_text = result.consolidated_report
        pdf_bytes = _render_pdf(md_text)

        with st.expander("Report Export", expanded=True):
            c1, c2, c3 = st.columns(3)
            with c1:
                st.download_button(
                    "⬇️ Download Report (.md)",
                    md_text,
                    file_name="incident_simulation_report.md",
                    mime="text/markdown",
                    use_container_width=True,
                )
            with c2:
                if pdf_bytes is not None:
                    st.download_button(
                        "⬇️ Download Report (.pdf)",
                        pdf_bytes,
                        file_name="incident_simulation_report.pdf",
                        mime="application/pdf",
                        use_container_width=True,
                        help="Export the consolidated report as a printable PDF.",
                    )
                else:
                    st.button(
                        "⬇️ PDF unavailable",
                        use_container_width=True,
                        disabled=True,
                        help="PDF rendering failed for this report; use the Markdown download instead.",
                    )
            with c3:
                _copy_button("📋 Copy Full Output", md_text)
        with st.expander("Full Markdown Report", expanded=False):
            st.code(md_text, language="markdown", wrap_lines=True)


def render_main_content(params: dict[str, Any]) -> None:
    """Render the main content area (phase-by-stage streaming runner)."""
    st.title("🚨 DevOps Incident Simulation Pipeline")
    st.caption(
        "**7-Stage Multi-Agent System** | Academic Compliance: SPbETU 2026 (ЛЭТИ)  \n"
        "Автор: **Ханна М. Н.** · СПбГЭТУ «ЛЭТИ»"
    )

    render_stage_progress()

    if st.session_state.get("run_error"):
        st.error("❌ Simulation stopped — the LLM request failed.")
        st.code(st.session_state.run_error, language="text")
        try:
            from src.core.llm import describe_provider_chain

            _chain = " → ".join(describe_provider_chain()) or "none configured"
        except Exception:  # noqa: BLE001
            _chain = "?"
        st.caption(f"Build: {APP_BUILD} · LLM chain: {_chain}")
        st.caption(
            "The message above lists every provider that was tried and why each "
            "failed. Open **🔌 Provider diagnostics** in the sidebar to test each "
            "provider individually. Common causes: Gemini daily quota exhausted "
            "(resets at 00:00 UTC), Gemini unavailable in this region, an expired "
            "agentrouter/orcarouter key (HTTP 401), or the shared keyless tiers "
            "being rate-limited. Late stages also outgrow the anonymous prompt "
            "caps (Pollinations: 16K characters). Adding a free GROQ_API_KEY "
            "under **Settings → Secrets** (200K tokens/day) is the most "
            "reliable fix; in Russia use GIGACHAT_AUTHORIZATION_KEY (Sber "
            "freemium: 365M tokens / 12 months, no card) instead."
        )

    if st.session_state.is_running:
        st.info(
            f"⏳ Simulation in progress — stages appear below as they complete. "
            f"Elapsed: {_elapsed()}"
        )
    else:
        col1, col2, col3 = st.columns([1, 1, 2])
        with col1:
            if st.button("▶️ Start Simulation", use_container_width=True):
                start_run(params)
                st.rerun()
        with col2:
            if st.button("🔄 Reset", use_container_width=True):
                st.session_state.pipeline_result = None
                st.session_state.stage_results = []
                st.session_state.current_stage = -1
                st.session_state.is_running = False
                st.session_state.run_params_ready = False
                st.session_state.run_error = None
                st.rerun()
        with col3:
            if st.session_state.pipeline_result:
                st.caption("✅ Completed — report available below.")

    st.markdown("---")
    render_results()


def main() -> None:
    """Main application entry point."""
    init_session_state()

    params = render_sidebar()

    # Auto-advance one stage per rerun while a run is active (or pending
    # finalization).  AdvanceP handles finalization and clears run_params_ready.
    st.session_state.setdefault("run_params_ready", False)
    if st.session_state.run_params_ready:
        render_main_content(params)
        advance_pipeline()
        return

    render_main_content(params)


if __name__ == "__main__":
    main()