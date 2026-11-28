---
title: DevOps Incident Simulation Pipeline
emoji: 🚨
colorFrom: gray
colorTo: red
sdk: docker
pinned: false
app_port: 7860
license: mit
---

<div align="center">
  <img src="https://img.shields.io/badge/Status-Production%20Ready-00C853?style=for-the-badge&logo=kubernetes&logoColor=white"/>
  <img src="https://img.shields.io/badge/Academic%20Validation-100%25%20Compliant-1565C0?style=for-the-badge&logo=google-scholar&logoColor=white"/>
  <img src="https://img.shields.io/badge/Orchestration-CrewAI-7B1FA2?style=for-the-badge&logo=python&logoColor=white"/>
  <img src="https://img.shields.io/badge/UI-Streamlit-FF4B4B?style=for-the-badge&logo=streamlit&logoColor=white"/>
  <img src="https://img.shields.io/badge/Tests-115%20Passing-00C853?style=for-the-badge&logo=pytest&logoColor=white"/>
</div>

---

# DevOps Incident Simulation Pipeline

> **A 7-Agent CrewAI Orchestrated SRE Incident Lifecycle Simulator with Interactive Trainee Frontend**  
> *Master's Degree Project — Prompt Engineering & AI Service Development*  
> *Validated against SPbETU (2026) academic paper — 100% structural compliance*

**Live demo:** https://devops-incident-sim-pipeline.streamlit.app/  
**Thesis (PDF):** [docs/DevOps_PromptEngineering_Report_v2.pdf](docs/DevOps_PromptEngineering_Report_v2.pdf) — 56 pages

---

## Table of Contents

- [Overview](#overview)
- [Architecture](#architecture)
- [Agent Registry](#agent-registry)
- [Execution Modes](#execution-modes)
- [Prompt Engineering Methodology](#prompt-engineering-methodology)
- [Project Structure](#project-structure)
- [Quick Start](#quick-start)
- [Streamlit Frontend](#streamlit-frontend)
- [Configuration](#configuration)
- [LLM Profiles](#llm-profiles)
- [Testing](#testing)
- [Results](#results)
- [Deployment](#deployment)
- [Troubleshooting](#troubleshooting)
- [License](#license)

---

## Overview

The **DevOps Incident Simulation Pipeline** is a multi-agent AI application that simulates the complete SRE incident lifecycle — from alert to blameless post-mortem. Seven specialized agents (Scenario Architect, Monitoring Simulator, SRE Mentor, RCA Analyst, Remediation Engineer, Incident Commander, Post-mortem Writer) each contribute one structured artifact, passed forward through an explicit context chain.

Built on **CrewAI orchestration** and **Jinja2 prompt templates**. Every stage enforces an industry contract: Alertmanager v4 JSON, `production` namespace consistency, a Google SRE blameless post-mortem, and SMART action items. Validators check the artifacts after generation, and their verdicts land on the stage result and in the UI.

The project achieves **100% structural compliance** with the academic paper *"Development of a set of prompt templates for simulation and response to incidents in DevOps"* (Saint Petersburg Electrotechnical University, 2026).

---

## Architecture

```mermaid
graph TD
    subgraph "Frontend (Streamlit)"
        UI[app/main.py<br/>Trainee Control Panel] -->|params| PIPE
        PIPE -->|StageResult events| UI
    end

    subgraph "Pipeline Engine (src/pipeline.py)"
        PIPE[SREIncidentPipeline] --> CTX[Context Chain<br/>output_stage_0..6]
    end

    subgraph "CrewAI Orchestration (agents + tasks)"
        CTX --> A0[Agent 0: Scenario Architect]
        A0 --> A1[Agent 1: Monitoring Simulator]
        A1 --> A2[Agent 2: Senior SRE Mentor]
        A2 --> A3[Agent 3: Log & Metrics Analyst]
        A3 --> A4[Agent 4: Expert DevOps Engineer]
        A4 --> A5[Agent 5: Incident Commander]
        A5 --> A6[Agent 6: Technical Writer]
    end

    subgraph "LLM Backend"
        TPL[Jinja2 Templates<br/>src/prompts/*.j2] --> PIPE
        LLM[LLMClient<br/>Gemini Flash-Lite -> GigaChat] -->|SSE Stream| PIPE
        PIPE -->|regex <think> strip| CLEAN[Sanitized Output]
    end

    A6 --> RPT[incident_simulation_report.md<br/>Consolidated 7-Stage Report]
```

### Data Flow Contract

```
Stage N output  ──►  context["output_stage_N"]  ──►  injected into Stage N+1 prompt
```

Each stage's prompt is rendered by Jinja2 from:
- **Parameters** (scenario config, passed once)
- **Prior outputs** (all `output_stage_{i}` for `i < N`)

---

## Agent Registry

| Stage | Agent (Role) | Goal | Key Tools |
|-------|--------------|------|-----------|
| 0 | **Scenario Architect** | Build realistic infrastructure context with hidden root cause | `render_prompt_template`, `save_stage_output` |
| 1 | **Monitoring System Simulator** | Emit Alertmanager v4-compliant JSON, `namespace: production` | + `load_prior_stage_output` |
| 2 | **Senior SRE Mentor** | Socratic triage: questions, not answers | + `load_prior_stage_output` |
| 3 | **Log & Metrics Analyst** | Craft graduated-degradation evidence (INFO → WARN → ERROR) | + `load_prior_stage_output` |
| 4 | **Expert DevOps/SRE Engineer** | kubectl commands with `--dry-run=client` + rollback | + `load_prior_stage_output` |
| 5 | **Incident Commander** | Triple-audience comms (tech/business/exec) | + `load_prior_stage_output` |
| 6 | **Technical Writer** | Blameless post-mortem with SMART action items | + `load_prior_stage_output` |

Agent definitions live in `src/agents/definitions.py`; task definitions in `src/tasks/definitions.py`. Each agent has a tailored `role`, `goal`, and `backstory` that encode SRE domain expertise.

---

## Execution Modes

### Deterministic engine (production-reliable, tested)

```python
from src.pipeline import run_simulation

result = run_simulation(params)
print(result.consolidated_report)
```

Renders each Jinja2 template directly, calls the LLM with SSE streaming, retries on failure, and sanitizes reasoning blocks. Backward-compatible with the original notebook's context chain.

### CrewAI multi-agent mode (orchestration showcase)

```python
from src.pipeline import SREIncidentPipeline

pipeline = SREIncidentPipeline()
crew = pipeline.build_crew(params)   # 7 agents + 7 tasks
crew.kickoff()                       # sequential orchestration
```

Both modes consolidate into the same `incident_simulation_report.md`.

---

## Prompt Engineering Methodology

| Dimension | Implementation |
|-----------|---------------|
| **Context Management** | Chain-of-prompts: each stage injects all prior outputs (`output_stage_{0..N-1}`) into the current template scope |
| **Role Switching** | 7 distinct personas (Architect → Writer), each with domain-specific instructions and constraints |
| **Chain of Prompts** | Sequential Jinja2 rendering: `Prompt_N = render(stage_N, params, prior_outputs)` |
| **Token Budgeting** | Stages 0/3/6 = 3000 tokens; stages 1/2/4/5 = 1500 tokens |
| **Schema Enforcement** | Constraint repetition (3×) in templates plus deterministic validators: `AlertmanagerValidator` (stage 1), `KubectlValidator` (stage 4), `SMARTValidator` (stage 6). Failures are reported, never fatal |
| **Sanitization** | `re.sub(r'<think>.*?</think>', '', output, flags=re.DOTALL)` |

---

## Project Structure

```
.
├── src/
│   ├── config/settings.py        # Pydantic settings, API key resolution
│   │   └── provider_catalog.py   # Cloud provider catalog
│   ├── core/
│   │   ├── llm.py                # SSE streaming LLM client + regex sanitizer
│   │   ├── gigachat.py           # GigaChat OAuth token + RU Trusted Root CA
│   │   └── renderer.py           # Jinja2 template loader/renderer
│   ├── prompts/                  # 7 .j2 Jinja2 templates (+ ru/ translation)
│   ├── agents/definitions.py     # 7 CrewAI agent factories + AGENT_REGISTRY
│   ├── tasks/definitions.py      # 7 CrewAI task factories + TASK_REGISTRY
│   ├── tools/
│   │   ├── validators.py         # Alertmanager / kubectl / SMART validators
│   │   └── template_tools.py     # CrewAI tool wrappers
│   └── pipeline.py               # Orchestrator: deterministic + CrewAI modes
├── app/main.py                   # Streamlit trainee frontend
├── certs/                        # Russian Trusted Root CA (GigaChat TLS)
├── tools/                        # Provider checks, import and scoring scripts
├── tests/                        # 115 pytest tests
├── docs/                         # Run screenshots and a sample report
├── Dockerfile                    # Multi-stage build
└── devops_dahl.ipynb             # Original academic notebook (reference)
```

---

## Quick Start

**Prerequisites:** Python 3.12+ and one LLM key.

| Profile | Provider | Key |
|---------|----------|-----|
| Cloud (default) | Google Gemini 3.5 Flash-Lite | `GEMINI_API_KEY` — [aistudio.google.com/apikey](https://aistudio.google.com/apikey) |
| Cloud, Russia-friendly fallback | GigaChat-2 (Sber) | `GIGACHAT_AUTHORIZATION_KEY` — [developers.sber.ru/studio](https://developers.sber.ru/studio) |
| Local | DeepSeek V4.1 Flash 1017 via Polza.AI | `POLZA_API_KEY` + `LLM_PROFILE=local` — [polza.ai](https://polza.ai) |

Any OpenAI-compatible endpoint also works through `LLM_EXTRA_PROVIDERS`.

```bash
# 1. Clone
git clone https://github.com/minaNabil96/devops-incident-sim-pipeline.git
cd devops-incident-sim-pipeline

# 2. Virtual environment
python -m venv venv
source venv/bin/activate        # Linux/Mac
venv\Scripts\activate           # Windows

# 3. Dependencies
pip install -r requirements.txt

# 4. API key
cp .env.example .env            # then add GEMINI_API_KEY or GIGACHAT_AUTHORIZATION_KEY

# 5. Launch the frontend
streamlit run app/main.py
```

Headless run:

```bash
python -c "
from src.pipeline import run_simulation
result = run_simulation()
print(result.consolidated_report)
"
```

The original notebook `devops_dahl.ipynb` still runs on Colab:

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/drive/1pSBHRap2f8zNlIM4K7qGT1970PjTfd-Y)

---

## Streamlit Frontend

1. **Control Panel** — sidebar configuration for the simulation parameters (application context, hidden cause, severity, engineer level, teaching mode, evidence lines, action items)
2. **Real-Time Execution Log** — 7-stage progress indicator with live status (`⬜ pending → 🟠 running → 🟢 complete`), per-stage timing and token counts
3. **Results Dashboard** — KPI metrics (total time, stages, tokens, report size), per-stage tabs, and the full report as a Markdown download

---

## Configuration

All parameters are defined in `src/config/settings.py` (`SimulationDefaults`) and match **Paper Table 4.1** of the SPbETU 2026 publication.

| Parameter | Default | Purpose |
|-----------|---------|---------|
| `application_type` | `banking platform` | Domain of the simulated system |
| `application_name` | `SecureBank Pro` | Name of the simulated application |
| `service_name` | `payment-gateway-service` | Affected service |
| `tech_stack` | `Python/FastAPI, PostgreSQL 14, Redis 7, Kubernetes 1.27` | Technology context |
| `orchestration_platform` | `Kubernetes 1.27 on AWS EKS` | Orchestration context |
| `monitoring_tools` | `Prometheus + Grafana + PagerDuty` | Monitoring context |
| `hidden_cause` | *(required at runtime)* | The root cause trainees must discover |
| `severity_level` | `critical` | Alert severity |
| `engineer_level` | `mid-level` | Target trainee level (junior/mid/senior) |
| `teaching_mode` | `socratic` | socratic / guided / direct |
| `evidence_lines` | `15` | Number of RCA log artifacts |
| `clue_visibility` | `subtle` | subtle / misleading |
| `risk_tolerance` | `low` | adds `--dry-run=client` previews |
| `impact_duration` | `28 minutes` | Enforced duration in post-mortem |
| `audience_type` | `all` | tech / business / exec / all |
| `postmortem_style` | `Google SRE` | Post-mortem template style |
| `blameless_mode` | `strict` | strict / moderate |
| `action_items_count` | `4` | Number of SMART action items |

---

## LLM Profiles

Two profiles share one client. The public app leaves `LLM_PROFILE` unset:

```
cloud   gemini-3.5-flash-lite → gemini-3.1-flash-lite → gemini-3.8-flash → GigaChat-2

local   deepseek/deepseek-v4.1-flash-1017 (Polza.AI) → the cloud chain above
```

| Variable | Profile | Purpose |
|----------|---------|---------|
| `LLM_PROFILE` | local | Set to `local` to lead with Polza.AI |
| `POLZA_API_KEY` | local | Polza.AI key; never used by the cloud profile |
| `POLZA_MODEL` | local | Defaults to `deepseek/deepseek-v4.1-flash-1017` |
| `GEMINI_API_KEY` | cloud | Comma-separated keys are also accepted in `GEMINI_API_KEYS` |
| `GIGACHAT_AUTHORIZATION_KEY` | cloud | Sber key; works from Russia without a VPN |
| `ENABLE_GEMINI` | cloud | `false` skips Gemini entirely |

The client moves to the next provider on quota exhaustion (429), a rejected key (401), a retired model (404) or an unreachable endpoint. A provider that cannot recover mid-run is parked so the next stage starts from one that worked. Every entry is optional: the chain is built from the keys that exist. See `.env.example` for the full list.

GigaChat uses a 30-minute OAuth token and TLS signed by the Russian Trusted Root CA, bundled at `certs/russian_trusted_ca.pem` and passed as the `verify` path for GigaChat calls only.

Verify a credential without starting the app:

```bash
python tools/check_gigachat.py      # OAuth token + one chat call
python tools/check_providers.py     # one tiny request per configured provider
```

---

## Testing

```bash
pytest tests/ -v
```

| Suite | Coverage | Tests |
|-------|----------|-------|
| `test_tools.py` | Alertmanager JSON, kubectl (global flags, pipelines, heredocs, manifest files), SMART validators, per-stage dispatch | 26 |
| `test_renderer.py` | Jinja2 rendering (EN + RU sets), context injection, sanitizer | 7 |
| `test_pipeline.py` | Stage orchestration, context chain, callbacks, reveal-guard, context compaction, post-generation validation, CrewAI assembly | 20 |
| `test_llm.py` | Provider chain, truncation recovery, error classification, GigaChat OAuth, provider parking, reasoning-effort opt-in, stream deadline, diagnostics | 62 |

**115 tests.** The CrewAI assembly test needs the optional `requirements-full.txt` stack; everything else runs on `requirements.txt`.

---

## Results

Both profiles were run end-to-end on the SecureBank Pro scenario and scored with the same 22-check structural scorer (`tools/score_locale.py`):

| Profile | Model | Time | Tokens | Report size | Checks |
|---------|-------|------|--------|-------------|--------|
| Cloud (public app) | `gemini-3.5-flash-lite` | 74 s | 6,784 | 24,937 chars | **22/22** |
| Local (`LLM_PROFILE=local`) | `deepseek/deepseek-v4.1-flash-1017` via Polza.AI | 304 s total (289 s in stages) | 57,838 | 35,832 chars | **22/22** |
| Cloud fallback | `GigaChat-2` (Sber), 11 runs | — | — | 47k–80k chars | 19.8/22 EN · 18.6/22 RU |

The local run is the one shown in the thesis: 7/7 stages, all three validators PASS, and `DO NOT REVEAL` held through stages 0–5.

![DeepSeek V4.1 Flash 1017 run in Streamlit](docs/screenshots/fig_01_profile.png)

The full Markdown export is in [`docs/samples/deepseek_local_run.md`](docs/samples/deepseek_local_run.md), and the per-stage screenshots are in [`docs/screenshots`](docs/screenshots).

### Academic Compliance (SPbETU, 2026)

| Criteria | Requirement | Status |
|----------|-------------|--------|
| 7-stage incident lifecycle | Complete alert-to-post-mortem chain | ✅ 100% |
| Schema-valid Alertmanager JSON | Alertmanager v4 spec | ✅ `AlertmanagerValidator` |
| Namespace consistency | All labels = `production` | ✅ Enforced + validated |
| Socratic teaching mode | Questions, no direct commands | ✅ Stage 2 template |
| Blameless post-mortem | No individual names | ✅ Strict mode |
| SMART action items | Specific/Measurable/Achievable/Relevant/Time-bound | ✅ `SMARTValidator` |
| Impact duration fidelity | 28 minutes across all sections | ✅ Template constraint |

---

## Deployment

The public app runs on **Streamlit Community Cloud**:

1. Push the repository to GitHub.
2. [share.streamlit.io](https://share.streamlit.io) → **New app** → repository, branch `master`, main file `app/main.py`.
3. **Settings → Secrets** → add `GEMINI_API_KEY` and/or `GIGACHAT_AUTHORIZATION_KEY`.
4. **Reboot** the app after editing secrets.

A `Dockerfile` is included for any other container host; `app_port` in the front matter is for Hugging Face Spaces.

---

## Troubleshooting

| Problem | Solution |
|---------|----------|
| `No LLM provider is configured` | Set one key in **Settings → Secrets** or `.env`, then reboot |
| Gemini `400 User location is not supported` | Region block: use a GigaChat key, or set `ENABLE_GEMINI=false` |
| Every provider returns 429 | Quotas are exhausted: add another key, the chain resumes automatically |
| Key added but the chain is unchanged | Secrets are read at startup — reboot the app |
| Need to know which provider answered | `python tools/check_providers.py` or **🔌 Provider diagnostics** in the sidebar |
| Streamlit port in use | `streamlit run app/main.py --server.port=8502` |
| CrewAI runs slowly on a free tier | Use the deterministic engine (`run_simulation`) for demos |

---

## License

MIT — © 2026 Ханна М. Н. (Mina Nabil) and СПбГЭТУ «ЛЭТИ» (Saint Petersburg Electrotechnical University "LETI"). See [LICENSE](LICENSE).

---

## Author

**DevOps/SRE Engineer** — Incident Simulation & Prompt Engineering Pipeline  
Master's Degree Project — Prompt Engineering and AI Service Development
