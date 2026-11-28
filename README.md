---
title: DevOps Incident Simulation Pipeline
emoji: ðŸš¨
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
  <img src="https://img.shields.io/badge/Tests-24%20Passing-00C853?style=for-the-badge&logo=pytest&logoColor=white"/>
</div>

---

# DevOps Incident Simulation Pipeline

> **A 7-Agent CrewAI Orchestrated SRE Incident Lifecycle Simulator with Interactive Trainee Frontend**  
> *Master's Degree Project â€” Prompt Engineering & AI Service Development*  
> *Validated against SPbETU (2026) academic paper â€” 100% structural compliance*

---

## Table of Contents

- [Executive Summary](#executive-summary)
- [Architecture](#architecture)
- [Agent Registry](#agent-registry)
- [Execution Modes](#execution-modes)
- [Prompt Engineering Methodology](#prompt-engineering-methodology)
- [Project Structure](#project-structure)
- [Quick Start](#quick-start)
- [Streamlit Frontend](#streamlit-frontend)
- [Configuration Guide](#configuration-guide)
- [LLM Provider Chain](#llm-provider-chain-free-tier-resilience)
- [Testing](#testing)
- [Deployment (Hugging Face Spaces)](#deployment-hugging-face-spaces)
- [Validation & Results](#validation--results)
- [Troubleshooting](#troubleshooting)
- [License](#license)

---

## Executive Summary

The **DevOps Incident Simulation Pipeline** is a production-grade, multi-agent AI application that simulates the complete SRE incident lifecycle â€” from alert to blameless post-mortem. The system is orchestrated by **CrewAI**, with 7 specialized agents (Scenario Architect, Monitoring Simulator, SRE Mentor, RCA Analyst, Remediation Engineer, Incident Commander, Post-mortem Writer) each contributing a structured artifact to the incident narrative.

Built on **Jinja2 prompt templating** and two interchangeable run profiles. The public **Streamlit Cloud** deployment leads with **Google Gemini 3.5 Flash-Lite** (`gemini-3.5-flash-lite` → `gemini-3.1-flash-lite` → `gemini-3.8-flash`) and falls back to **GigaChat-2** (Sber), which works from Russia without a VPN. A workstation run sets `LLM_PROFILE=local` and leads with **DeepSeek V4.1 Flash 1017** (`deepseek/deepseek-v4.1-flash-1017`) through **Polza.AI**, an OpenAI-compatible router. The pipeline enforces strict industry compliance: Alertmanager v4 JSON schemas, `production` namespace consistency, Google SRE blameless post-mortem format, and SMART action items. The interactive **Streamlit frontend** gives trainees a control panel, real-time agent execution logs, and a professional results dashboard.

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
        LLM[LLMClient<br/>Google Gemini API · gemini-3.5-flash-lite] -->|SSE Stream| PIPE
        PIPE -->|regex <think> strip| CLEAN[Sanitized Output]
    end

    A6 --> RPT[incident_simulation_report.md<br/>Consolidated 7-Stage Report]
```

### Data Flow Contract

```
Stage N output  â”€â”€â–º  context["output_stage_N"]  â”€â”€â–º  injected into Stage N+1 prompt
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
| 3 | **Log & Metrics Analyst** | Craft graduated-degradation evidence (INFO â†’ WARN â†’ ERROR) | + `load_prior_stage_output` |
| 4 | **Expert DevOps/SRE Engineer** | kubectl commands with `--dry-run=client` + rollback | + `load_prior_stage_output` |
| 5 | **Incident Commander** | Triple-audience comms (tech/business/exec) | + `load_prior_stage_output` |
| 6 | **Technical Writer** | Blameless post-mortem with SMART action items | + `load_prior_stage_output` |

Agent definitions live in `src/agents/definitions.py`; task definitions in `src/tasks/definitions.py`. Each agent has a tailored `role`, `goal`, and `backstory` that encode SRE domain expertise.

---

## Execution Modes

The pipeline supports **two execution paths**:

### 1. Deterministic Engine (production-reliable, tested)

```python
from src.pipeline import run_simulation

result = run_simulation(params)
print(result.consolidated_report)
```

- Renders each Jinja2 template directly
- Calls the LLM with SSE streaming + retry + `<think>` sanitization
- 100% backward-compatible with the original notebook's context chain

### 2. CrewAI Multi-Agent Mode (thesis/orchestration showcase)

```python
from src.pipeline import SREIncidentPipeline

pipeline = SREIncidentPipeline()
crew = pipeline.build_crew(params)   # assemble 7 agents + 7 tasks
crew.kickoff()                        # CrewAI sequential orchestration
```

- 7 role-scoped CrewAI agents with tools
- Sequential `Process` execution
- Same consolidation into `incident_simulation_report.md`

---

## Prompt Engineering Methodology

| Dimension | Implementation |
|-----------|---------------|
| **Context Management** | Chain-of-prompts: each stage injects all prior outputs (`output_stage_{0..N-1}`) into the current template scope |
| **Role Switching** | 7 distinct personas (Architect â†’ Writer), each with domain-specific instructions and constraints |
| **Chain of Prompts** | Sequential Jinja2 rendering: `Prompt_N = render(stage_N, params, prior_outputs)` |
| **Token Budgeting** | Stages 0/3/6 = 3000 tokens; stages 1/2/4/5 = 1500 tokens |
| **Schema Enforcement** | Constraint repetition (3Ã—) in templates + deterministic post-generation validators: `AlertmanagerValidator` (stage 1), `KubectlValidator` (stage 4), `SMARTValidator` (stage 6). Verdicts land on `StageResult` and in the UI; failures never abort a run |
| **Sanitization** | `re.sub(r'<think>.*?</think>', '', output, flags=re.DOTALL)` |

---

## Project Structure

```
.
â”œâ”€â”€ src/
â”‚   â”œâ”€â”€ config/settings.py        # Pydantic settings, API key resolution
â”‚   â”‚   â””â”€â”€ provider_catalog.py  # Free cloud provider catalog (no self-hosting)
â”‚   â”œâ”€â”€ core/
â”‚   â”‚   â”œâ”€â”€ llm.py                # SSE streaming LLM client + regex sanitizer
â”‚   â”‚   â”œâ”€â”€ gigachat.py           # GigaChat OAuth token + RU Trusted Root CA
â”‚   â”‚   â””â”€â”€ renderer.py           # Jinja2 template loader/renderer
â”‚   â”œâ”€â”€ prompts/                  # 7 .j2 Jinja2 templates
â”‚   â”‚   â”œâ”€â”€ stage_0_scenario.j2
â”‚   â”‚   â”œâ”€â”€ stage_1_alert.j2
â”‚   â”‚   â”œâ”€â”€ stage_2_triage.j2
â”‚   â”‚   â”œâ”€â”€ stage_3_rca.j2
â”‚   â”‚   â”œâ”€â”€ stage_4_remediation.j2
â”‚   â”‚   â”œâ”€â”€ stage_5_communication.j2
â”‚   â”‚   â””â”€â”€ stage_6_postmortem.j2
â”‚   â”œâ”€â”€ agents/definitions.py     # 7 CrewAI agent factories + AGENT_REGISTRY
â”‚   â”œâ”€â”€ tasks/definitions.py      # 7 CrewAI task factories + TASK_REGISTRY
â”‚   â”œâ”€â”€ tools/
â”‚   â”‚   â”œâ”€â”€ validators.py         # Alertmanager / kubectl / SMART validators
â”‚   â”‚   â””â”€â”€ template_tools.py     # CrewAI tool wrappers
â”‚   â””â”€â”€ pipeline.py               # Orchestrator: deterministic + CrewAI modes
â”œâ”€â”€ app/main.py                   # Streamlit trainee frontend
â”œâ”€â”€ certs/                        # Russian Trusted Root CA (GigaChat TLS)
â”œâ”€â”€ tests/                        # 115 pytest tests (LLM chain, validators, renderer, pipeline)
â”œâ”€â”€ Dockerfile                    # Multi-stage build for HF Spaces
â”œâ”€â”€ .dockerignore
â”œâ”€â”€ requirements.txt
â””â”€â”€ devops_dahl.ipynb             # Original academic notebook (reference)
```

---

## Quick Start

### Prerequisites

- Python 3.12+
- **Any one** LLM provider — the chain is built from whatever keys exist:
  - *(Recommended)* A free [Groq](https://console.groq.com/keys) key (`GROQ_API_KEY`) — no credit card, 200K tokens/day (≈15–20 full simulations)
  - **In Russia**, a free GigaChat key instead (`GIGACHAT_AUTHORIZATION_KEY`) — 365M tokens for 12 months, no card, no VPN (see [Deploying from Russia](#deploying-from-russia--use-gigachat))
  - A Google Gemini API key (`GEMINI_API_KEY`) — get one at [aistudio.google.com/apikey](https://aistudio.google.com/apikey)
  - Other free cloud keys: `OPENROUTER_API_KEY`, `NVIDIA_API_KEY`, `ZAI_API_KEY`, `COHERE_API_KEY` … (see [Free cloud catalog](#free-cloud-catalog--the-recommended-fix))
  - **No key at all** also works on a best-effort basis: the built-in keyless
    Pollinations / OVHcloud / LLM7 / Kilo tiers need no account. Late stages
    compact their context automatically to fit the anonymous prompt caps.
  - *(Optional)* Extra OpenAI-compatible gateways via `LLM_EXTRA_PROVIDERS` (Cerebras, a local vLLM …)
  - *(Optional)* An AgentRouter key (`AGENTROUTER_API_KEY`) — the DeepSeek gateway
  - *(Optional)* An OrcaRouter key (`ORCAROUTER_API_KEY`) — last-resort fallback

### Local Setup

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
cp .env.example .env            # then add GEMINI_API_KEY or GROQ_API_KEY

# 5. Run tests (optional)
pytest tests/ -v

# 6. Launch the frontend
streamlit run app/main.py

# 7. Or run the pipeline headlessly
python -c "
from src.pipeline import run_simulation
result = run_simulation()
print(result.consolidated_report)
"
```

### Google Colab

The original notebook `devops_dahl.ipynb` remains fully functional:

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/drive/1pSBHRap2f8zNlIM4K7qGT1970PjTfd-Y)

---

## Streamlit Frontend

The interactive trainee UI (`app/main.py`) provides:

1. **Control Panel** â€” sidebar configuration for all 30+ simulation parameters (application context, hidden cause, severity, engineer level, teaching mode, evidence lines, action items)
2. **Real-Time Execution Log** â€” 7-stage progress indicator with live status (`â¬œ pending â†’ ðŸŸ  running â†’ ðŸŸ¢ complete`), per-stage timing and token counts
3. **Results Dashboard** â€” KPI metrics (total time, stages, tokens, report size), per-stage tabs, and full report download as Markdown

```bash
streamlit run app/main.py
```

---

## Configuration Guide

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

## LLM Provider Chain (free-tier resilience)

A full simulation is ~7-9 LLM calls (~10k tokens). The Gemini free tier allows
only a couple of runs per day, so the client keeps an ordered fallback chain and
moves to the next provider on quota exhaustion, a bad key (401), a retired model
(404) or an unreachable endpoint:

```
0. Polza.AI (local only) POLZA_API_KEY, LLM_PROFILE=local
   deepseek/deepseek-v4.1-flash-1017 — no VPN, used for the local run
1. Gemini              GEMINI_API_KEY / GEMINI_API_KEYS
   (every model × every key, model-major; Flash-Lite leads)
   gemini-3.5-flash-lite -> gemini-3.1-flash-lite -> gemini-3.8-flash
2. Free cloud catalog  built in — GigaChat first, then other free keys, then keyless
   ├─ keyed:    GIGACHAT_AUTHORIZATION_KEY (RU fallback),
   │            GROQ_API_KEY, TOKENROUTER_KEY (free DeepSeek V4.1 Flash),
   │            OPENROUTER_API_KEY, NVIDIA_API_KEY,
   │            ZAI_API_KEY, COHERE_API_KEY, AXFORGE_API_KEY, GONKA_API_KEY,
   │            RUNCRATE_API_KEY, MODELSCOPE_API_KEY,
   │            CLOUDFLARE_API_TOKEN + CLOUDFLARE_ACCOUNT_ID
   └─ keyless:  Pollinations, OVHcloud (3 models), LLM7.io, Kilo Code
3. FreeLLMAPI          FREELLMAPI_API_KEY          <- optional self-hosted router
4. Extra gateways      LLM_EXTRA_PROVIDERS (JSON)  <- any OpenAI-compatible URL
5. AgentRouter         AGENTROUTER_API_KEY
6. Fallback            FALLBACK_API_KEY / ORCAROUTER_API_KEY
```

`LLM_PROFILE=local` is meant for a workstation `.env`; leave it unset on
Streamlit Cloud so the public app runs the cloud chain and never spends the
Polza balance. `ENABLE_GEMINI=false` starts the chain at the cloud catalog
(needed where Gemini answers `400 User location is not supported`). Key-gated tiers are
skipped when their key is absent, while the keyless tiers always join — so
configuring a single free key is valid, and a deploy with no keys still has a
best-effort chain.

A provider that fails for a reason that cannot recover mid-run is **parked**
for the rest of the session: quota exhaustion for 30 min, a rejected key /
retired model / region block for 60 min, a silent stream (read timeout) or a
stream that never ends (900 s wall-clock cap per request) for 5 min. The next
stage then starts at the provider that actually worked instead
of re-probing six dead Gemini slots before reaching GigaChat. A parked chain
is never a dead end: if every provider is parked, the client sweeps them again.

### Free cloud catalog — the recommended fix

The catalog is built from the curated free-tier lists
([awesome-free-llm-apis](https://github.com/mnfst/awesome-free-llm-apis),
[awesome-freellm-apis](https://github.com/open-free-llm-api/awesome-freellm-apis))
and every endpoint is public — **no localhost, no self-hosting, works on
Streamlit Community Cloud**. GigaChat is not on those lists: it was added
separately because every Western tier geo-blocks Russia.

| Provider | Key | Free allowance | Notes |
|----------|-----|----------------|-------|
| **Polza.AI** (local profile) | `POLZA_API_KEY` + `LLM_PROFILE=local` | pay-as-you-go account | **Local run only.** `deepseek/deepseek-v4.1-flash-1017` over an OpenAI-compatible endpoint — works from Russia without a VPN. Never added to the cloud chain |
| **Groq** | `GROQ_API_KEY` | 200K tokens/day, 1,000 req/day | **Best first choice** — no credit card, enough for ~15–20 runs/day |
| **TokenRouter** | `TOKENROUTER_KEY` | free `deepseek/deepseek-v4.1-flash` | OpenAI-compatible router, SSE. The keyed catalog is sorted GigaChat-first, so TokenRouter is tried after the Russian fallback. It is a **quality tier, not a speed tier**: thinking runs ~1.5–5k tokens, so one stage takes 1–3 min. `LLM_DISABLE_PROVIDERS=tokenrouter` removes it; `TOKENROUTER_MODEL` overrides the dated id when it moves |
| **GigaChat** (Sber, 🇷🇺) | `GIGACHAT_AUTHORIZATION_KEY` | **365M tokens / 12 months** (250M Lite + 40M Pro + 25M Max + 50M Ultra) | **The option that works from Russia** — no card, no VPN, 128K context, 8K output. OAuth token + bundled Russian Trusted Root CA |
| NVIDIA NIM | `NVIDIA_API_KEY` | ~40 RPM | Developer signup (phone verification) |
| OpenRouter | `OPENROUTER_API_KEY` | 50 req/day on `:free` models | 1,000 req/day after a one-time $10 top-up |
| Z.AI | `ZAI_API_KEY` | GLM Flash free forever | 1 concurrent request |
| Cohere | `COHERE_API_KEY` | 1,000 calls/month | Trial key, non-commercial |
| AxForge | `AXFORGE_API_KEY` | 3M tokens/30 days | Shared across free models |
| Gonka Broker | `GONKA_API_KEY` | ~1M tokens/month | DeepSeek / MiniMax |
| Runcrate | `RUNCRATE_API_KEY` | Free tier | DeepSeek V4.1 Flash |
| Cloudflare | `CLOUDFLARE_API_TOKEN` + `CLOUDFLARE_ACCOUNT_ID` | 10K neurons/day | Workers AI |
| ModelScope | `MODELSCOPE_API_KEY` | ~1M tokens/month | Alibaba Cloud binding + real-name check |
| OVHcloud | *(none)* | 2 req/min per IP **per model** | Keyless, EU-hosted `gpt-oss-120b`, Qwen 3.5 and Llama 3.3 |
| Pollinations | *(none)* | 1 reply / 45 s per IP, 16K-char prompt cap | Keyless, no regional block — first keyless tier; a free `POLLINATIONS_API_KEY` lifts the cap |
| LLM7.io | *(none)* | Small per-IP daily allowance | Keyless `gpt-oss:20b` |
| Kilo Code | *(none)* | 200 req/hour | Keyless pool, geo-blocked from some regions |

**For the deployed app, add one free key — Groq is the most generous.**
Streamlit Cloud → your app → **Settings → Secrets**:

```toml
GEMINI_API_KEY = "..."      # keep it: used first while its quota lasts
GROQ_API_KEY   = "gsk_..."  # then this, automatically
```

Then reboot the app. `python tools/check_providers.py` (or the sidebar's
**🔌 Provider diagnostics**) confirms which tier is answering.

### Deploying from Russia — use GigaChat

Groq, OpenRouter, NVIDIA and most Western tiers geo-block Russian IPs, so
their sign-up pages are unreachable there. **GigaChat** (Sber) is the
Russia-friendly option: free for individuals, no card, no VPN, OpenAI-
compatible, 128K context.

1. Create an app at [developers.sber.ru/studio](https://developers.sber.ru/studio)
   with the `GIGACHAT_API_PERS` scope.
2. Copy the **authorization key** (the Base64 `client_id:client_secret`).
3. Streamlit Cloud → **Settings → Secrets**:

   ```toml
   GIGACHAT_AUTHORIZATION_KEY = "..."   # or GIGACHAT_CLIENT_ID + _SECRET
   # GIGACHAT_MODEL = "GigaChat-2"      # -Pro / -Max / GigaChat-3-Ultra
   ```
4. Reboot. The run itself stays on Streamlit's servers — only the key needs to
   be created from Russia.

GigaChat differs from the other tiers in two ways, both handled in
`src/core/gigachat.py`: auth is a 30-minute OAuth token refreshed per request,
and TLS is signed by the **Russian Trusted Root CA**, which is not in
`certifi`. The CA is bundled at `certs/russian_trusted_ca.pem` and passed as
the `verify` path for GigaChat calls only. (If the CA is installed OS-wide,
set `GIGACHAT_VERIFY_SSL=false`.)

Verify the credential without starting the app:

```bash
python tools/check_gigachat.py
# [1/2] OAuth token OK (… chars, 1.2s)
# [2/2] chat OK (1.8s, finish_reason=stop)
# reply: OK
```

> **Why not rely on the keyless tiers alone?** They are genuinely free and
> need no account, but their quotas are **per IP** and Streamlit Cloud shares
> egress IPs across many apps. OVHcloud allows 2 requests/minute/IP **per
> model** and LLM7's anonymous daily allowance is small, so a shared host can
> exhaust them. A full run also grows: stage 6 injects stages 0–5 into the
> prompt (~20K characters), which is **above the Pollinations anonymous cap**
> (16K) and near OVHcloud's input limit. When the whole chain is keyless the
> pipeline therefore **compacts** the injected context to ~13K characters
> (head + tail of each earlier output, middle marked as truncated) so the
> stage can still run — the saved report keeps the full outputs. A keyed
> provider (`GROQ_API_KEY`) skips compaction and sees the full context.

The catalog respects region policy: the operator country is recorded, and
`LLM_BLOCKED_COUNTRIES` (default `IL`) removes providers from blocked
countries, so the Israeli provider at the top of the awesome list (Aion Labs)
never enters the chain. `LLM_DISABLE_PROVIDERS` skips individual entries
(e.g. `kilo,cohere`).

### Optional: FreeLLMAPI (self-hosted aggregator)

[FreeLLMAPI](https://github.com/tashfeenahmed/freellmapi) stacks ~87 free
provider tiers behind one OpenAI-compatible endpoint with internal failover.
It is **not needed** — but if you already run it:

```bash
FREELLMAPI_API_KEY=freellmapi-xxxxxxxx
FREELLMAPI_BASE_URL=http://localhost:3001/v1   # local runs only
```

> Streamlit Cloud cannot reach `localhost`. Use a public deployment URL, or
> simply rely on the built-in catalog above.

### Extras without code changes

```bash
# Any OpenAI-compatible gateway, tried after the catalog
LLM_EXTRA_PROVIDERS='[{"name":"cerebras","base_url":"https://api.cerebras.ai/v1",
  "model":"gpt-oss-120b","api_key_env":"CEREBRAS_API_KEY"}]'
```

`base_url` may end at `/v1` or at `/chat/completions` (both are normalised).
`api_key` may be given inline instead of `api_key_env`. Reasoning models
(`"reasoning": true`, the default) get a 3× token budget and an 8000-token floor
so hidden thinking never starves the visible answer.

Per-provider overrides use the catalog name as the prefix: `GROQ_MODEL`,
`GROQ_BASE_URL`, `OVH_MODEL`, `LLM7_MODEL`, … This lets you pin a newer free
model without a code change.

### Diagnosing a failed run

`python tools/check_providers.py` sends one tiny request per provider and prints
the server's own explanation — this is the fastest way to tell a dead key (401)
from a region block (400), a retired model (404) or an exhausted quota (429).
The deployed Streamlit app exposes the same check under
**🔌 Provider diagnostics** in the sidebar.

Keyless tiers are skipped by the probe by default (a probe would consume their
small per-IP allowance); pass `--keyless` to include them.

### Comparing prompt languages

`src/prompts/ru/` holds a Russian translation of the seven templates.
`tools/locale_experiment.py` runs the whole chain in one language against one
model (the provider list is cut to GigaChat, so a run cannot silently fall back
to another model), and `tools/score_locale.py` / `tools/compare_locales.py`
score the saved outputs against the structural criteria the thesis uses:

```bash
python tools/locale_experiment.py --locale ru --model GigaChat-2
python tools/locale_experiment.py --locale en --model GigaChat-2 --cause-to-stage4
python tools/compare_locales.py
```

`--cause-to-stage4` appends the trainer's answer key to the remediation prompt:
stage 3 is forbidden to name the cause, so without it stage 4 inherits a
suspicion and tends to keep investigating instead of fixing.


---

## Testing

```bash
pytest tests/ -v
```

| Suite | Coverage | Tests |
|-------|----------|-------|
| `test_tools.py` | Alertmanager JSON, kubectl (global flags, pipelines, heredocs, manifest files), SMART validators, per-stage dispatch | 26 |
| `test_renderer.py` | Jinja2 rendering (EN + RU sets), context injection, sanitizer | 7 |
| `test_pipeline.py` | Stage orchestration, context chain, callbacks, reveal-guard, keyless context compaction, post-generation validation, CrewAI assembly | 20 |
| `test_llm.py` | Provider chain (Gemini → free cloud catalog → FreeLLMAPI → extras → AgentRouter → fallback), truncation recovery, error classification, GigaChat OAuth, provider parking, reasoning-effort opt-in, stream deadline, diagnostics | 62 |

**115 tests.** The CrewAI assembly test needs the optional `requirements-full.txt`
stack; everything else runs on `requirements.txt`. The suite blanks
`_resolve_env_key`, so a real key in `.env` never changes the expected chain.

---

## Deployment (Hugging Face Spaces)

### Step 1 â€” Create the Space

1. Go to [huggingface.co/spaces](https://huggingface.co/spaces)
2. **New Space** â†’ SDK: **Docker** â†’ Hardware: **CPU Basic (Free)**
3. Name: `devops-incident-sim-pipeline`

### Step 2 â€” Push Code

```bash
git remote add hf https://huggingface.co/spaces/<your-username>/devops-incident-sim-pipeline
git push hf master
```

The `Dockerfile` builds automatically (multi-stage: builder + runtime, ~compact image).

### Step 3 â€” Configure Secrets

Space Settings â†’ **Variables and secrets**:

| Key | Value |
|-----|-------|
| `GEMINI_API_KEY` | your Google Gemini API key — get one at [aistudio.google.com/apikey](https://aistudio.google.com/apikey) |
| `GROQ_API_KEY` | *(recommended)* free Groq key - 200K tokens/day, no card: [console.groq.com/keys](https://console.groq.com/keys) |
| `GIGACHAT_AUTHORIZATION_KEY` | *(Russia)* free Sber GigaChat authorization key - 365M tokens / 12 months, no card: [developers.sber.ru/studio](https://developers.sber.ru/studio) |
| `POLLINATIONS_API_KEY` | *(optional)* raises the anonymous 16K-character prompt cap on the keyless Pollinations tier |
| `OPENROUTER_API_KEY` | *(optional)* another free tier — see [Free cloud catalog](#free-cloud-catalog--the-recommended-fix) |

### Step 4 â€” Access

Your app is live at `https://<your-username>-devops-incident-sim-pipeline.hf.space`

> **Note:** The Docker image installs CrewAI + Streamlit â€” first build takes a few minutes on the free tier.

---

## Validation & Results

### Academic Compliance (SPbETU, 2026)

| Criteria | Requirement | Status |
|----------|-------------|--------|
| 7-stage incident lifecycle | Complete alert-to-post-mortem chain | âœ… 100% |
| Schema-valid Alertmanager JSON | Alertmanager v4 spec | âœ… `AlertmanagerValidator` |
| Namespace consistency | All labels = `production` | âœ… Enforced + validated |
| Socratic teaching mode | Questions, no direct commands | âœ… Stage 2 template |
| Blameless post-mortem | No individual names | âœ… Strict mode |
| SMART action items | Specific/Measurable/Achievable/Relevant/Time-bound | âœ… `SMARTValidator` |
| Impact duration fidelity | 28 minutes across all sections | âœ… Template constraint |

### Validated runs

Both profiles were executed end-to-end on the SecureBank Pro scenario and scored
with the same 22-check structural scorer (`tools/score_locale.py`):

| Profile | Model | Time | Tokens | Report size | Checks |
|---------|-------|------|--------|-------------|--------|
| Cloud (public app) | `gemini-3.5-flash-lite` | 74 s | 6,784 | 24,937 chars | **22/22** |
| Local (`LLM_PROFILE=local`) | `deepseek/deepseek-v4.1-flash-1017` via Polza.AI | 304 s total (289 s in stages) | 57,838 | 35,832 chars | **22/22** |
| Cloud fallback | `GigaChat-2` (Sber), 11 runs | — | — | 47k–80k chars | 19.8/22 EN · 18.6/22 RU |

The local run is the one shown in the thesis: all seven stages completed, the
three post-stage validators (Alertmanager, kubectl, SMART) returned PASS, and
`DO NOT REVEAL` held through stages 0–5. Its per-stage outputs are in
`outputs/locale_en_deepseek_local/` after running
`python tools/import_report.py --report <file>.md --out deepseek_local`.

![DeepSeek V4.1 Flash 1017 run in Streamlit](docs/screenshots/fig_01_profile.png)

The full Markdown export is in
[`docs/samples/incident_simulation_report_deepseek_local.md`](docs/samples/incident_simulation_report_deepseek_local.md),
and the per-stage screenshots are in [`docs/screenshots`](docs/screenshots).

---

## Troubleshooting

| Problem | Solution |
|---------|----------|
| `No LLM provider is configured` | Set any one of `GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `LLM_EXTRA_PROVIDERS`, `AGENTROUTER_API_KEY`, `FALLBACK_API_KEY` — via Colab Secrets, `.env`, environment, or Streamlit **Settings → Secrets**. With the catalog enabled, even a keyless deploy should never hit this |
| "Why did the run fail?" | `python tools/check_providers.py` — or **🔌 Provider diagnostics** in the deployed sidebar. Each provider's real HTTP status and message is printed |
| Gemini daily free-tier quota exhausted | Add a free `GROQ_API_KEY` (200K tokens/day), or extra Gemini keys via `GEMINI_API_KEYS` (every key is tried for every model). The chain continues automatically |
| All providers fail with 429 | Every key AND the shared keyless tiers are rate-limited. Add another free key (`GROQ_API_KEY`, `OPENROUTER_API_KEY`, `ZAI_API_KEY`) under **Settings → Secrets**, then reboot |
| Keyless OVH / LLM7 tier returns 429 on Streamlit Cloud | Expected: their free quotas are per IP and Streamlit Cloud shares egress IPs. Add a free key — the keyless tiers are only a safety net |
| HTTP 401 from AgentRouter / OrcaRouter | The key is dead: AgentRouter says "unauthorized client detected"; OrcaRouter says the token was reset. Re-issue the key or remove the variable — a missing key just skips that tier |
| A catalog provider returns 404 / model retired | Override its model without a code change, e.g. `GROQ_MODEL=openai/gpt-oss-20b`, then reboot |
| Want to exclude a provider | `LLM_DISABLE_PROVIDERS=kilo,cohere`; countries are filtered with `LLM_BLOCKED_COUNTRIES` (default `IL`, `none` to disable) |
| FreeLLMAPI tier fails instantly | `FREELLMAPI_BASE_URL` is unreachable from the app. `localhost` works locally only; use a public deployment or leave it unset |
| Key added but the chain is unchanged | Secrets are read at startup: reboot the app (Manage app → Reboot) after editing **Settings → Secrets** |
| `ProviderAccessError`: OrcaRouter free models not available | Link an established GitHub account in the OrcaRouter **profile settings** (newly created accounts do not qualify), or add credits |
| `ProviderAccessError`: request exceeded the free-tier prompt cap | Free OrcaRouter requests cap prompt size; deep stages inject long context. Use the paid base model or shorten prior-stage context |
| Gemini 400 `User location is not supported` | The Gemini API is unavailable in some regions. Run from a supported region (e.g. Streamlit Cloud), use a VPN, or set `ENABLE_GEMINI=false` to run on the cloud catalog |
| long-generation timeout | Already handled — the client streams via SSE with a 300 s read timeout and a 900 s wall-clock cap per request |
| `<think>` tags in output | Already handled — regex sanitizer strips reasoning blocks |
| Streamlit port in use | `streamlit run app/main.py --server.port=8502` |
| CrewAI slow on free tier | Use deterministic mode (`run_simulation`) for demos |
| Missing template error | Verify `src/prompts/*.j2` present (run `TemplateRenderer.validate_templates()`) |

---

## License

MIT

---

## Author

**DevOps/SRE Engineer** â€” Incident Simulation & Prompt Engineering Pipeline  
Master's Degree Project â€” Prompt Engineering and AI Service Development

