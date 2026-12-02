<a id="en"></a>

<div align="center">

# Tabula

**A Self-Evolving Multi-Agent Data Workbench Embedded in Excel**

Data Analytics · Tabular ML Training & Inference · Reusable Script Generation · MCP General Assistant · **Lesson Wiki Experience Graph**

**English** · [简体中文](#zh-cn) · [Download Installer (v0.3.0)](https://github.com/Jeese-yang/Tabula/releases) · [Apache-2.0 License](LICENSE)

[Architecture](#en-architecture) · [Lesson Wiki Engine](#en-lesson-wiki) · [Deterministic Guardrails](#en-guardrails) · [Repository Layout](#en-layout) · [Quick Start](#en-quickstart) · [Roadmap](#en-roadmap)

</div>

> **Quick Try (Windows Excel):** Download `Tabula_Setup_0.3.0.exe` from [GitHub Releases](https://github.com/Jeese-yang/Tabula/releases), open the **Tabula** tab in Excel, and configure your **LLM**, **VLM (Vision Model)**, and **Daytona API keys** in Settings — ready to use out of the box.

---

Tabula embeds **data analytics, tabular machine learning training & prediction, reusable data-processing script generation, and gated MCP tool execution** directly inside the Windows Excel task pane. Unlike single-turn chat interfaces that stop at generating code snippets, Tabula is engineered around two core principles:

1. **From "it runs" to "safe to ship"**: State-isolated multi-agent orchestration, cloud sandbox execution, static safety gates, global best-round atomic snapshots, and pre-delivery local inference verification constrain LLM variance on real business spreadsheets.
2. **Agents that genuinely compound experience across tasks**: Built on **`Lesson Wiki`**, a compiled experience graph engine that distills structured `scene → action → outcome` evidence from real executions—surfacing both verified practices and counterexamples before planning, tuning, coding, or tool calls, rather than stuffing raw logs into naive RAG.

---

## Why Tabula?

When data agents move into daily spreadsheet workflows, three structural gaps consistently surface:

- **Disconnected from spreadsheets and lacking delivery gates**: Web-based CSV chat tools sit outside the Excel workbooks analysts actually operate in, and rarely verify visual quality, data leakage, local inference parity, or rollback safety before handing over outputs.
- **Tool-bloated single agents pollute their own context**: Cramming exploratory charting, multi-round hyperparameter optimization, safety-critical scripting, and open-ended tool use into a single prompt loop blurs state boundaries and breaks targeted retries.
- **Naive text RAG cannot support disciplined decision-making**: Flat similarity lookup leaks column-specific noise across tables and floods prompts with duplicate reminders. Worse, it cannot separate effective practices from anti-patterns, quantify real metric deltas under comparable conditions, or penalize rules whose mistakes keep recurring (`relapse`).

---

<a id="en-architecture"></a>

## 1. System Architecture

![Tabula Multi-Agent Architecture](docs/assets/architecture-en.png)

Tabula separates concerns into four explicit layers with strict state boundaries:

### 1.1 Architectural Layers

| Layer | Key Implementation | Responsibilities & Design Trade-offs |
| --- | --- | --- |
| **Host & Interaction Layer** | Excel-DNA (C# `.NET 4.8`) + WebView2 + React/Vite | [`PaneControlBridge.cs`](excel-addin/ExcelAddin/PaneControlBridge.cs) bridges the active workbook bidirectionally—exporting open workbooks/sheets directly, inserting prediction outputs back as new sheets, and managing the local backend lifecycle. The frontend consumes a unified SSE stream and renders human-in-the-loop `interrupt()` cards. |
| **Supervisor & Isolated Orchestration** | FastAPI (`/route`) + LangGraph [`supervisor.py`](v3/graph/supervisor.py) | The supervisor holds only a slim `MainState` (intent decision, file metadata, compact subgraph summary), handling intent routing, missing-file clarification, and ambiguous-intent `interrupt()`. Downstream `analysis`, `mining`, and `script` subgraphs are compiled independently with isolated TypedDict states and checkpointers, driven via wrapper nodes to prevent state bloat. |
| **Specialized Subsystems & Studios** | `analysis_agents` / `ann_agents` + `ann_predict` / `script_agents` / `general_agents` + `viz_studio` / `mcp_studio` | Each domain owns its own state machine, quality gates, sandbox contract, and Skill library. Model inference is consolidated into the Model Registry (`POST /predict`), while the general assistant runs outside `/route` under `GateMiddleware` budgets and approvals. |
| **Dual-Strategy Experience Layer** | `v3/lesson_wiki/` + `v3/tools/lesson_retrieval.py` | Both strategies share the exact same L1 structured JSONL ledger. `LESSON_ENGINE` switches losslessly between lightweight fingerprint retrieval (`classic`) and the compiled knowledge graph (`wiki`, default), degrading gracefully when embeddings or LLM keys are unavailable. |

### 1.2 Agent Capabilities & Guardrails Matrix

| Agent | Deliverables | Deterministic Guardrails | Human-in-the-Loop (`interrupt`) | Experience Harvested |
| --- | --- | --- | --- | --- |
| **Data Analytics** (`analysis`) | Interactive Streamlit dashboard, per-chart VLM insights, Markdown report | `viz_eligibility` chart-depth quotas, AST syntax & column checks, inner visual review + outer expert review, automatic idle dashboard reaping | `review_choice` binary choice when outer review rejects `skill` or `ui_design` | Cross-round layout diffs (`review_dispatch`), metric-corroborated chart issues (`review_pitfall`), unrealizable chart records |
| **Ming Modeling & Prediction** (`mining` + `predict`) | ANN / Linear / Random Forest / CatBoost models, round-by-round report, predictions inserted into Excel | Daytona cloud sandbox training, data-leakage guard, **atomic best-round snapshot rollback**, pre-delivery local smoke-test inference, drift & unseen-category blocking | `confirm_target` when target column is not explicitly provided | Same-split single-round deltas (`optimize_round`), eligible whole-task snapshots (`trajectory_snapshot`), codegen fixes (`codegen_fix`) |
| **Script Generation** (`script`) | Reusable Python data-processing script package + verified output workbook | AST static security scan (**hard termination on dangerous calls, never delivered**), **3-pass sandbox verification** (real data / missing columns / empty table) | `pick_sheet` on multi-sheet workbooks; `confirm_spec` before codegen | Spec revision deltas (`intake_revise`), transferable fixes verified after review rejection (`review_fixed`) |
| **General Assistant** (`general`) | File, web-research, and MCP tool execution results | `GateMiddleware` verifiable call ledger ("no verified call/file, no delivery"), call/time/repeat budgets, HITL approval for risky actions | Approval interrupts on local shell / write operations | Scrubbed tool error → working argument fixes (`tool_fix`), tracking `relapse` only |

---

<a id="en-lesson-wiki"></a>

## 2. Core Mechanism I: `Lesson Wiki` — Compiled Experience Graph Engine

![Lesson Wiki Continuous Experience Loop](docs/assets/lesson-loop-en.png)

### 2.1 How It Differs from Document RAG, GraphRAG, and Upstream LLM Wiki

| Dimension | Document RAG | Microsoft GraphRAG | Upstream LLM Wiki (`llm_wiki`) | **Tabula Lesson Wiki (`v3/lesson_wiki`)** |
| --- | --- | --- | --- | --- |
| **Knowledge Source** | Static manuals, docs, and text chunks | Entities, relations, and community summaries from corpora | Curated external notes and ongoing source material | **Live agent execution traces**: context, actions, verified metric deltas, review diffs, and tool failures |
| **Knowledge Unit** | Flat vector chunks | Entity-relation graph + hierarchical summaries | Interlinked persistent Markdown wiki pages | **Conflict-aware pattern graph**: `practice` / `anti_pattern` / `pitfall` nodes + 7 typed edges |
| **Facts vs. Prose** | Retrieve passages; LLM summarizes on the fly | Offline graph extraction; query-time synthesis | LLM continuously rewrites wiki pages | **Deterministic code computes all facts (signatures, stats, effects, edges); async background LLM writes scrubbed prose behind 4 hard validators** |
| **Primary Question Answered** | *"How is this metric defined in the handbook?"* | *"What themes span these documents?"* | *"What do we currently know about this topic?"* | ***"In this scenario, has this action been tried before? What was the measured impact, and are there counterexamples or relapses?"*** |

### 2.2 Five Engineering Pillars

1. **Append-Only L1 Source of Truth + L3 Deterministic Rules + Rebuildable L2 Store** ([`compiler.py`](v3/lesson_wiki/compiler.py))
   - All business events, hit/relapse feedback (`stage=wiki_feedback`), and manual lifecycle overrides (`stage=wiki_status`) append to `memory/lessons/<intent>/<schema_fp>.jsonl`.
   - The L2 SQLite store (`memory/lessons_wiki.db`, WAL mode + single-writer serialized lock) and vector cache are pure derived artifacts. Updating L3 bucketing thresholds or signature rules only requires running `python -m v3.lesson_wiki.rebuild` for a byte-identical deterministic rebuild (carrying over verified LLM prose and pair-judgment caches automatically).
   - Two distinct table fingerprints prevent leakage and over-generalization: `schema_fingerprint` (column names + dtypes) groups history across monthly refreshes of the same table; `file_fingerprint` (row/col shape + schema) gates promotion to `scope="global"` so small edits on one file cannot masquerade as cross-dataset proof.

2. **Strict Separation of Deterministic Accounting and Async LLM Refinement (4 Hard Validators)** ([`refine.py`](v3/lesson_wiki/refine.py) · [`llm.py`](v3/lesson_wiki/llm.py))
   - Scene bucketing, pattern signatures, effect stats (`mean_delta`, `win_rate`), scope, and structural edges are **100% deterministic with zero LLM calls**.
   - Background daemon refinement triggers only when genuinely new information arrives (new action details, new diagnoses, or `win_rate` crossing `0.5`), never blocking task delivery. Generated prose must clear **4 hard validation gates**—failing any gate immediately discards the output and falls back to the previous text (with retry backoff and versioned rollback in `pattern_versions`):
     1. Non-empty structured fields and minimum rule length;
     2. **Anti-shrinkage guard**: rewritten text must remain $\ge 70\%$ of the prior body length;
     3. **No Arabic numerals**: all metric numbers are injected deterministically by code at retrieval time so the LLM never fabricates or freezes stale scores;
     4. **No dataset/prompt leakage**: forbids instance column names (length $\ge 2$) and any 6-character window copied from raw user messages (`user_raw`).

3. **Coexisting Counterexamples, Dual-Channel RRF, and `relapse` Penalty** ([`retrieval.py`](v3/lesson_wiki/retrieval.py))
   - Pattern keys take the form `pattern_key = signature + "#" + kind`. When the same action in the same scenario succeeds on one task and hurts another, Tabula never overwrites or averages them away—it maintains separate `practice` and `anti_pattern` nodes linked by a `conflicts_with` edge.
   - Retrieval fuses **segment-wise structural signature matching** with **optional vector semantic promotion** via Reciprocal Rank Fusion ($K = 60$), dynamically penalized by recorded relapses:

   $$\text{score} = \frac{\frac{1}{60 + r_{\text{struct}}} + \mathbb{I}(\text{vec})\cdot\frac{1}{60 + r_{\text{vec}}}}{1 + \max(0, \text{relapse\_count})}$$

   - **Mandatory conflict surfacing**: whenever a hit has a `conflicts_with` neighbor in the candidate pool, the opposing counterexample is surfaced alongside it within quota so the agent sees both sides of the evidence.
   - **Three-state attribution**: tracks *retrieved* (`hit`), *actually adopted* (`applied`), and *repeated mistake after warning* (`relapse`) separately, formatting injections by decision role (`plan` sees full evidence + metrics; `codegen` receives concise `anti_pattern` warnings only; `review` checklist injection defaults off to avoid confirmation bias).

4. **Vector-Prefiltered, Union-Find Near-Duplicate Governance** ([`dedup.py`](v3/lesson_wiki/dedup.py))
   - Prevents near-duplicate bloat across coarse signature boundaries: within the same `(intent, decision_point, kind)` bucket, cosine prefiltering (default `0.68`, top-8) feeds Union-Find connected components into batched LLM judgment (`merge` / `variant` / `conflict` / `new`).
   - Judgments are cached in `judged_pairs` keyed by `(config_hash, text_hash)` for zero redundant token spend, and replayed idempotently into `supersedes` (retiring lower-evidence duplicates without moving L1 provenance), `variant_of`, or same-kind `conflicts_with` edges. A hard guard protects `mining/optimize` so distinct parameter-change combinations never retire each other.

5. **Placeholder-Protected Cross-Language Output & Human Governance** ([`output_language.py`](v3/lesson_wiki/output_language.py) · [`http.py`](v3/lesson_wiki/http.py))
   - When rules recorded in Chinese are retrieved in an English session (or vice versa), the output adapter protects code blocks, column names, paths, `k=v` pairs, identifiers, and numbers with `__LO_n__` placeholders before cached on-demand translation—verifying zero placeholder drift and never mutating L1/L2 originals.
   - The interactive Knowledge Graph (`/lessons/*`) exposes subsystem/status filtering, source-task provenance, version history, and manual `absorbed` / `retired` overrides (written to L1 first so human decisions always take precedence over automated dedup).

![Tabula Lesson Knowledge Graph](docs/assets/lesson-knowledge-graph.png)

> Interactive Knowledge Graph view (`104` patterns, `300` edges, `19` conflict links). Nodes are color-coded across effective practices, ineffective practices, known pitfalls, retired/absorbed items, decision points, and Skills. The side drawer inspects source tasks, version history, related lessons, and Ming trajectory tables—alongside manual governance actions (`Mark as absorbed` / `Deactivate` / `Reactivate`). Snapshots that fail reuse eligibility remain traceable (`Trace-only`) without polluting warm-start recommendations.

---

<a id="en-guardrails"></a>

## 3. Core Mechanism II: Subsystem Guardrails & Closed-Loop Delivery

### 3.1 Ming Tabular Modeling & Local Inference (`ann_agents` + `ann_predict`)

- **Four tabular model families via unified metadata**: `v3/skills/ml/<kind>/model.yaml` registers **ANN (PyTorch), Linear (Linear/Logistic Regression), Random Forest, and CatBoost** across binary classification, multiclass classification, and regression—supporting explicit user selection or deterministic data-driven selection.
- **Fixed-split iterative optimization & escalation**: All training runs in isolated Daytona cloud sandboxes with a held-out test split and leakage guards. Passing baselines ship immediately; underperforming models iterate via targeted low-cost hyperparameter adjustments and escalate from the best snapshot to replayable feature engineering after `OPTIMIZE_STALL_PATIENCE` stalled rounds.
- **Atomic global best-round snapshot & local smoke-test verification** ([`trainer_graph.py`](v3/ann_agents/graph/trainer_graph.py)): Model weights, input transforms, label mappings, split identity, and validation metrics commit atomically per round. If later rounds regress, delivery rolls back cleanly to the best round, executes a **local inference smoke test** on raw validation rows within `SMOKE_TEST_TOLERANCE`, and registers the verified artifact.
- **Two-tier trajectory reuse** ([`round_experience.py`](v3/ann_agents/round_experience.py) · [`trajectory_snapshot.py`](v3/ann_agents/trajectory_snapshot.py)):
  - **Single-round action voting**: Only parent-child round transitions sharing the exact `validation_id` and metric with $|\Delta| > \text{OPTIMIZE\_MIN\_DELTA}$ qualify. Candidate actions are voted on per distinct historical `thread_id` (`+1` practice, `-1` anti-pattern), filtering net-negative combinations.
  - **Whole-task warm-start snapshots**: New tasks match eligible historical trajectories in strict priority order (`same_file > same_schema > similar_intent`), safely migrating hyperparameters while preserving the new task's own target, features, split, and seed, with explicit `baseline_source` attribution.
- **Production local inference (`POST /predict`)**: Includes automatic model matching, unseen-category blocking (`PREDICT_UNSEEN_CAT_RATIO`), numeric drift and missing-ratio alerts, and one-click insertion of prediction sheets into the active Excel workbook.

![Ming CatBoost Classification Optimization Trajectory](docs/assets/ming-training-trajectory.png)

> Real CatBoost classification delivery report: baseline `f1_macro = 0.6421`, six optimization rounds peaking at **Round 3 (`0.7123`, delivered best round)**. The `Experience consolidation` block audits every decision—5/6 single-round events consolidated (`|Δ| > 0.01`), Round 5 retained in the report (`+0.0000`) but excluded from single-round memory, Round 3 whole-task snapshot saved as a warm-start baseline, and local pre-delivery inference check passed.

---

### 3.2 Data Analytics & Chart Studio (`analysis_agents` + `viz_studio`)

- **End-to-end orchestration** ([`analysis_subagent.py`](v3/analysis_agents/graph/analysis_subagent.py)): `data_profiling → insight → planning → [data_cleaning] → [ui_design | default_layout] → skill_select → analysis (ChartSpec loop) → deploy_dashboard → chart_insights → generate_report → [multimodal_review] → review_expert`.
- **Chart-depth eligibility & dual-layer review**:
  - `viz_eligibility` deterministically enforces richer/composite chart quotas (`RICHER_MIN` / `RICHER_MAX`) when table structure qualifies, avoiding repetitive basic bar charts.
  - **Inner visual review** catches broken/clipped single charts; **outer expert review** evaluates full-dashboard alignment with user intent. When outer review targets `skill` or `ui_design`, [`review_choice.py`](v3/analysis_agents/agents/review_choice.py) triggers a human-in-the-loop `interrupt()` to confirm direction and incorporate user feedback.
- **Managed local Streamlit dashboards**: Generates and launches interactive Plotly + Streamlit dashboards (sidebar filters, KPIs, VLM per-chart insights) with startup orphan cleanup and idle reaping (`DASHBOARD_IDLE_MINUTES`, `DASHBOARD_MAX_RUNNING`).
- **Chart Studio (`viz_studio`) & cross-dataset Skill trials** ([`skill_trials.py`](v3/tools/skill_trials.py)): Ships 15 built-in visualization Skills (bar, line, area, boxplot, bubble, radar, waterfall, treemap, sankey, bullet, combo, bar-dot, etc.) with AI Skill generation, sandboxed demo previews, and import/export. Skill variants are tracked per data fingerprint (`SKILL_AUTO_MERGE=false` by default) to prevent single-table overfitting from degrading base templates.

![Sales and Profit Interactive Analysis Dashboard](docs/assets/dashboard-preview.png)

![Tabula Chart Studio Preview](docs/assets/chart-studio.png)

---

### 3.3 Reusable Script Generation (`script_agents`)

Built for recurring spreadsheet workflows that users want to run weekly on their own, [`script_graph.py`](v3/script_agents/graph/script_graph.py) prioritizes **spec clarity, hard security, and edge-case resilience**:

1. **Dual confirmation interrupts**: Multi-sheet workbooks run `pick_sheet` first, followed by `confirm_spec` to lock structured steps and referenced columns before code generation.
2. **Hard security gate (`static_review`)**: AST inspection checks syntax, columns, and dangerous OS/network calls; persistent unsafe calls **hard-terminate and never degrade into delivery**.
3. **3-pass sandbox verification (`sandbox_verify`)**: Tests the generated script against **real input data, missing key columns, and an empty table**, cleanly separating sandbox/API outages from script bugs.

---

### 3.4 General Assistant & MCP Studio (`general_agents` + `mcp_studio`)

- **Automated MCP onboarding** ([`verify_flow.py`](v3/mcp_studio/verify_flow.py)): Runs `connect → list_tools → classify_risk → plan_trials → run_trials → skill_write → skill_validate → commit` over stdio or HTTP servers—trialing only low-risk read operations, synthesizing validated Skill docs from real trial outputs, and requiring explicit user activation.
- **Verifiable delivery gate** ([`gates.py`](v3/general_agents/gates.py)): `GateMiddleware` maintains a tamper-evident call ledger (`call_id` digests, call/time/repeat budgets, HITL approval caps, and blocking retries of user-rejected tools). Verification only accepts real successful calls and files on disk; successful recovery arguments after tool failures are scrubbed of local paths/usernames and fed back into `Lesson Wiki`.

---

<a id="en-layout"></a>

## 4. Repository Layout & Tech Stack

### 4.1 Directory Overview

```text
analysis_agent/
├── README.md                   # Unified bilingual documentation (English default + 简体中文)
├── LICENSE                     # Apache License 2.0
├── pyproject.toml              # Python 3.12 project & uv dependency configuration (CPU PyTorch index)
├── requirements.txt            # pip / uv pip compatible dependency manifest
├── .env.example                # Complete environment configuration template with defaults
├── server_entry.py             # PyInstaller frozen backend entry (Streamlit takeover & --selfcheck)
├── docs/assets/                # Concept diagrams (EN/ZH) and product screenshots
├── v3/                         # Mainline backend (FastAPI + LangGraph multi-agent system)
│   ├── main.py                 # Unified FastAPI entry (/route, /models, /predict, /health, sub-routers)
│   ├── config.py               # Live-reloaded runtime configs (retries, reviews, embeddings, Lesson Wiki)
│   ├── graph/                  # Supervisor graph (supervisor.py) and thin subgraph entrypoints
│   ├── analysis_agents/        # Data analytics graph, ChartSpec loop, UI design & dual-layer review
│   ├── ann_agents/             # Ming modeling graph (4 model families, trajectory snapshots, action voting)
│   ├── ann_predict/            # Local model registry, drift checks & inference engine
│   ├── script_agents/          # Reusable script graph, static security gate & 3-pass verification
│   ├── general_agents/         # General assistant, GateMiddleware & local/MCP tool execution
│   ├── lesson_wiki/            # Compiled experience engine (L1→L2 compiler, RRF, LLM refine, dedup, /lessons)
│   ├── viz_studio/             # Chart Studio (AI Skill generation, sandbox preview & base management)
│   ├── mcp_studio/             # MCP onboarding, risk-tiered trials & Skill synthesis
│   ├── infra/                  # Daytona sandbox, profiler, dashboard lifecycle, i18n & settings API
│   ├── skills/                 # Built-in visualization, analytics, script & ML model Skill templates
│   ├── i18n/                   # Runtime localization catalogs (en.json / zh.json)
│   └── tests/                  # 73 offline verification & regression suites (isolated temp dirs, no network)
├── excel-addin/                # Windows Excel add-in host & frontend
│   ├── ExcelAddin/             # C# Excel-DNA host (Ribbon, WebView2, PaneControlBridge, BackendHost)
│   └── frontend/               # Vite + React + TypeScript task pane UI
├── build/                      # PyInstaller frozen backend builder (build_exe.py) & spec
└── packaged/                   # Inno Setup per-user Windows installer project (Tabula.iss)
```

### 4.2 Core Stack

| Layer | Technologies |
| --- | --- |
| **Backend & Orchestration** | Python 3.12 · FastAPI · SSE (`sse-starlette`) · LangGraph · LangChain OpenAI · Pydantic v2 |
| **Data & Modeling** | Pandas · NumPy · PyTorch (CPU) · scikit-learn · CatBoost · Plotly · Streamlit · OpenPyXL |
| **Execution & Storage** | Daytona Cloud Sandbox · SQLite (WAL) · Append-only JSONL · ChromaDB (optional vector promotion) |
| **Desktop & UI** | C# Excel-DNA (`.NET 4.8`) · WebView2 · React 18 · TypeScript · Vite · Inno Setup 6 |

---

<a id="en-quickstart"></a>

## 5. Quick Start

### 5.1 Option A: Windows Installer (Recommended for End Users)

Download the latest per-user Windows installer (`Tabula_Setup_0.3.0.exe`, ~305 MB, no administrator privileges required) from [GitHub Releases](https://github.com/Jeese-yang/Tabula/releases). It installs to `%LOCALAPPDATA%\Programs\Tabula\` and automatically preserves your `.env`, Skill registry, and runtime memory across upgrades:

1. **Install & open**: Run `Tabula_Setup_0.3.0.exe`, launch Excel, and click the **Tabula** ribbon tab to open the task pane.
2. **Configure 3 API keys & go**: Open **Settings** and fill in your **LLM** (`BASE_URL` / `API_KEY` / `MODEL_NAME`), **VLM** (`VISION_BASE_URL` / `VISION_API_KEY` / `VISION_MODEL_NAME`), and **Daytona API Key** (`DAYTONA_API_KEY`) — all core workflows (analytics with visual review & chart insights, modeling, and script verification) are immediately ready to use.
   > *Tip:* If your LLM endpoint already supports multimodal vision, LLM and VLM can share the same API credentials; leaving VLM blank gracefully skips visual review and per-chart insights.
3. **Optional add-ons**: Configure an Embedding model (enables semantic promotion & near-duplicate dedup) or `TAVILY_API_KEY` (enables web search in General Assistant).

### 5.2 Option B: Run from Source (Developers)

#### 1) Install Python dependencies (Python 3.12 recommended)

```powershell
# Recommended: uv (reads pyproject.toml and automatically uses the lightweight PyTorch CPU index)
uv sync

# Or standard pip
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

#### 2) Configure `.env`

```powershell
Copy-Item .env.example .env
```

Fill in the 4 required variables (all other settings carry sensible code defaults; see [`.env.example`](.env.example) and [`settings_schema.py`](v3/infra/settings_schema.py)):

| Variable | Required | Description |
| --- | --- | --- |
| `BASE_URL` / `API_KEY` / `MODEL_NAME` | Yes | OpenAI-compatible chat/reasoning model endpoint, key, and model name |
| `DAYTONA_API_KEY` | Yes | Daytona cloud sandbox credential for charting, training, and 3-pass script verification |
| `VISION_BASE_URL` / `VISION_API_KEY` / `VISION_MODEL_NAME` | Optional | Multimodal vision model; leave empty to gracefully skip visual review & chart insights |
| `LESSON_ENGINE` | Optional (`wiki`) | `wiki` (default) enables the compiled experience graph; `classic` switches to lightweight fingerprint retrieval |
| `EMBEDDING_ENABLED` / `EMBEDDING_MODEL_NAME` | Optional (`false`) | Disabled by default for data privacy; structural retrieval and LLM refinement still work when `false` |
| `APP_LANG` | Optional (`zh`) | Runtime UI & prompt language (`en` / `zh`); restart the backend process after changing |

#### 3) Start the `v3` FastAPI backend

```powershell
# Must run as a package from repository root (do not run `python v3/main.py`)
$env:PYTHONIOENCODING = "utf-8"
.\.venv\Scripts\python.exe -m v3.main
# Listens on http://127.0.0.1:38471 by default. Set BACKEND_PORT to use another port.
```

#### 4) Run the frontend or build the Excel add-in

```powershell
# Browser dev mode (without Excel)
cd excel-addin\frontend
npm install
npm run dev

# Build the Excel-DNA C# add-in (automatically builds frontend into WebContent/)
cd excel-addin\ExcelAddin
dotnet build
# In Excel: File -> Options -> Add-ins -> Excel Add-ins -> Browse -> ExcelAddin64.xll
```

#### 5) Run offline verification suites & Lesson Wiki maintenance

`v3/tests/` ships 73 offline test modules (temp-dir isolated, zero network calls, zero mutation of local `memory/`):

```powershell
$env:PYTHONUTF8 = "1"

# Verify incremental compile vs. byte-identical full rebuild and Union-Find dedup
.\.venv\Scripts\python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T05
.\.venv\Scripts\python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T09

# Verify Ming trajectory snapshots and single-round action voting
.\.venv\Scripts\python.exe -m v3.tests.ann_agents.verify_trajectory_snapshot
.\.venv\Scripts\python.exe -m v3.tests.ann_agents.verify_round_experience

# Deterministically rebuild L2 SQLite store from L1 JSONL (preserving verified LLM prose & judgment cache)
.\.venv\Scripts\python.exe -m v3.lesson_wiki.rebuild
```

---

<a id="en-roadmap"></a>

## 6. Roadmap

### 6.1 Extracting `lesson_wiki` into a Standalone Open-Source Python Package (`pip install`)

[`v3/lesson_wiki/`](v3/lesson_wiki/) is already architecturally decoupled from Tabula's business graphs: its compiler, SQLite store, dual-channel RRF retriever, 4-gate async LLM refiner, and Union-Find deduplicator depend only on the abstract [`LessonAdapter`](v3/lesson_wiki/adapter.py) protocol. Our primary roadmap milestone is extracting this core into a standalone pip-installable open-source library for building **agents that compound intelligence across tasks**:

- **Evidence-grounded Deep Thinking & Planning**: Before task decomposition, hypothesis branching, or tool routing, inject scenario-matched practices, pitfalls, and explicit counterexamples so reasoning chains start from empirical history instead of cold trial-and-error.
- **Turning Self-Reflection into Structured Compounding Gains**: Upgrade ephemeral natural-language post-mortems into auditable `scene → action → outcome` ledgers that separate recall (`hit`), adoption (`applied`), and recurrence (`relapse`) across hundreds of sessions.
- **Framework-agnostic, multi-domain drop-in**: Implement a lightweight `LessonAdapter` to bring L1 truth logs, deterministic compilation, conflict graphs, scrubbed async refinement, and human governance to LangGraph, AutoGen, Claude Agent SDK, or custom coding, research, and AIOps agents.

### 6.2 Near-Term Engineering Milestones

- **Experience Lifecycle & Reuse Attribution**: Add before/after reuse attribution and automatic down-weighting, dormancy, or retirement when previously valid lessons drift under new data or tool versions.
- **Native Time-Series Forecasting**: Add deterministic time-ordered rolling splits and lightweight Python forecasting stacks (e.g., `statsforecast` or lag/rolling-feature gradient boosted trees) to address monthly/daily sales and cash-flow forecasting in Excel without look-ahead leakage.
- **Seamless Upgrade Migration & Port Resilience**: Automate schema/graph migration across installer upgrades and add adaptive port negotiation to eliminate local port contention.

---

## 7. Acknowledgments

- Inspired by **Andrej Karpathy's** [LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) concept and [nashsu/llm_wiki](https://github.com/nashsu/llm_wiki) for persistent knowledge compilation, dual-channel retrieval, and page maintenance. Tabula's `Lesson Wiki` extends these ideas to multi-agent decision-making, action traces, and empirical outcome governance.

## 8. License

Tabula is licensed under the **Apache License 2.0**. See [LICENSE](LICENSE) for the full text.

---
---

<a id="zh-cn"></a>

<div align="center">

# Tabula（简体中文）

**嵌入 Excel 的自演进多智能体数据工作台**

数据分析 · 表格建模与预测 · 可复用脚本生成 · MCP 通用助手 · **Lesson Wiki 经验知识图谱**

[English](#en) · **简体中文** · [下载安装包 (v0.3.0)](https://github.com/Jeese-yang/Tabula/releases) · [Apache-2.0 协议](LICENSE)

[系统架构](#zh-architecture) · [Lesson Wiki 引擎](#zh-lesson-wiki) · [四大子系统护栏](#zh-guardrails) · [仓库结构](#zh-layout) · [快速开始](#zh-quickstart) · [未来演进与 Roadmap](#zh-roadmap)

</div>

> **开箱即用（Windows Excel）：** 前往 [GitHub Releases](https://github.com/Jeese-yang/Tabula/releases) 下载 `Tabula_Setup_0.3.0.exe` 安装包，在 Excel 打开 **Tabula** 选项卡并在设置中心填好 **LLM**、**VLM（视觉模型）** 与 **Daytona API Key** 即可直接使用。

---

Tabula 将**数据分析、表格机器学习建模与预测、可复用数据处理脚本生成、以及受控 MCP 工具执行**直接集成到 Windows Excel 侧边栏。与一次性生成代码的对话式工具不同，Tabula 的核心工程目标有两个：

1. **把“能跑”做到“敢交付”**：通过状态隔离的多智能体编排、云端沙箱隔离、静态安全闸门、全局最优轮次快照回退与本地推理复算，约束大模型在真实业务表上的不确定性。
2. **让 Agent 跨任务真正变聪明**：通过内置的编译式经验引擎 **`Lesson Wiki`**，从每次真实执行中沉淀带确定性证据的 `scene → action → outcome` 事件，在规划、调参、编码与工具调用前提供可追溯的正反例支持，而不是把历史文本塞进扁平 RAG。

---

## 为什么做 Tabula？

现有数据类 Agent 在进入真实桌面业务流时，普遍存在三类结构性断层：

- **脱离数据现场且缺乏交付门控**：网页端上传 CSV 的单轮代码生成，既无法直接读写用户当前打开的 Excel 工作簿，也缺少视觉自检、数据泄露校验、本地复算验证与异常回退机制。
- **单 Agent 硬塞工具导致状态互相污染**：把探索性分析、多轮模型调优、安全脚本编写与自由工具调用塞进同一个上下文窗口，状态边界模糊，难以做精确重试与局部回退。
- **扁平文本记忆（Naive RAG）无法驱动理性决策**：按相似度检索历史日志极易跨表串味、同类提醒重复挤占上下文；更重要的是，它分不清“有效做法 / 有害反例 / 已知陷阱”，无法统计同一动作在相似数据形态下的真实收益，也无法追踪“提醒过之后是否再次复发”。

---

<a id="zh-architecture"></a>

## 1. 系统架构

![Tabula 多智能体系统架构](docs/assets/architecture-zh.png)

Tabula 在工程上划分为四层，每层持有清晰的职责与状态边界：

### 1.1 四层边界设计

| 层次 | 关键实现 | 核心职责与设计取舍 |
| --- | --- | --- |
| **宿主与交互层** | Excel-DNA (C# `.NET 4.8`) + WebView2 + React/Vite | 通过 [`PaneControlBridge.cs`](excel-addin/ExcelAddin/PaneControlBridge.cs) 双向桥接 Excel 工作簿（直接导出当前工作簿/指定工作表、将预测结果写回新 Sheet、托管本地后端进程）；前端消费统一 SSE 事件流并渲染 `interrupt()` 人机决策卡片。 |
| **主管路由与强隔离编排层** | FastAPI (`/route`) + LangGraph [`supervisor.py`](v3/graph/supervisor.py) | 主管图只维护瘦 `MainState`（路由意图、文件元数据与子图精简摘要），负责意图判别、缺文件澄清与有文件时的歧义 `interrupt()`；下挂的 `analysis` / `mining` / `script` 子图各自独立编译、State 完全隔离、独立 Checkpointer，由包装节点转发 SSE 与中断，避免单图状态膨胀。 |
| **专用智能体与工坊扩展层** | `analysis_agents` / `ann_agents` + `ann_predict` / `script_agents` / `general_agents` + `viz_studio` / `mcp_studio` | 四类任务各自拥有独立状态机、评审门控、沙箱执行与 Skill 体系；数据预测收口至模型库直调 `/predict`，通用助手独立于 `/route` 并由 `GateMiddleware` 施加预算与审批约束。 |
| **双策略共享经验层** | `v3/lesson_wiki/` + `v3/tools/lesson_retrieval.py` | 共享同一份 L1 结构化 JSONL 事件底账，通过 `LESSON_ENGINE` 支持在轻量级指纹检索（`classic`）与编译式经验图谱（`wiki`，默认）间无损切换，未配置 Embedding 或模型密钥时平滑降级而不阻塞主流程。 |

### 1.2 四大智能体能力与护栏矩阵

| 智能体 | 核心交付物 | 关键确定性护栏 | 人机协作 (`interrupt`) 节点 | 沉淀的核心经验 |
| --- | --- | --- | --- | --- |
| **数据分析** (`analysis`) | 交互式 Streamlit 仪表盘、单图 VLM 洞察、Markdown 报告 | `viz_eligibility` 图型深度配额、AST 语法与列名校验、内层视觉自检 + 外层评审双层门控、仪表盘闲置自动回收 | 外层评审打回 `skill` / `ui_design` 时触发 `review_choice` 二选一拍板 | 跨轮看板指标变化 (`review_dispatch`)、读数双重佐证的缺陷 (`review_pitfall`)、图表不可实现记录 |
| **Ming 建模与预测** (`mining` + `predict`) | ANN / 线性 / 随机森林 / CatBoost 模型包、逐轮轨迹报告、新表预测结果（可写回 Excel 新 Sheet） | Daytona 云沙箱隔离训练、数据泄露防护、**全局最优轮次同源快照回退**、交付前本地推理复算（Smoke Test）、预测期分布漂移与未见类别阻断 | 未显式指定目标列时触发 `confirm_target` 确认 | 严格同验证集单轮动作 (`optimize_round`)、合格全任务轨迹快照 (`trajectory_snapshot`)、训练代码修复 (`codegen_fix`) |
| **脚本生成** (`script`) | 可重复运行的 Python 数据处理脚本工具包 + 校验输出表 | AST 安全静态审查（**危险系统/网络调用硬终止，绝不交付**）、沙箱**三遍验证**（真实数据 / 缺关键列 / 空表） | 多 Sheet 工作簿 `pick_sheet`、需求规格 `confirm_spec` | 需求确认偏差 (`intake_revise`)、评审打回后验证通过的可迁移修复 (`review_fixed`) |
| **通用助手** (`general`) | 基于 MCP / 本机工具 / 联网搜索的综合文件与资料处理结果 | `GateMiddleware` 真实调用账本（无结果不成闸）、工具调用/时长/重复次数预算上限、高危操作 HITL 审批 | 高危本机/写操作审批中断 | 脱敏后的工具报错与成功修正参数 (`tool_fix`)，仅计复发 `relapse` |

---

<a id="zh-lesson-wiki"></a>

## 2. 核心机制一：`Lesson Wiki` —— 编译式经验知识图谱

![Lesson Wiki 持续经验学习闭环](docs/assets/lesson-loop-zh.png)

### 2.1 与 Document RAG / GraphRAG / 上游 LLM Wiki 的本质区别

| 维度 | Document RAG | Microsoft GraphRAG | 上游 LLM Wiki (`llm_wiki`) | **Tabula Lesson Wiki (`v3/lesson_wiki`)** |
| --- | --- | --- | --- | --- |
| **知识来源** | 静态手册、规范与文档切片 | 文档语料抽取的实体、关系与社区摘要 | 持续汇入的外部资料与人工整理笔记 | **Agent 真实执行轨迹**：场景、动作、指标变化、评审结论与工具报错 |
| **组织单元** | 文本 Chunk 向量 | 实体-关系图 + 层次化社区报告 | 相互链接的持久 Markdown Wiki 页面 | **带冲突关系的模式图谱**：`practice` / `anti_pattern` / `pitfall` 节点 + 7 类关系边 |
| **事实与文字职责** | 检索原文，模型临场总结 | 离线抽取图谱，查询时综合摘要 | LLM 持续改写维护页面正文 | **确定性代码算事实（签名/统计/效果/边），后台异步 LLM 写脱敏规则并经 4 道硬校验** |
| **最擅长回答的问题** | “这项指标在文档里如何定义？” | “跨文档语料隐含了哪些共同主题？” | “关于这个主题我们目前已知什么？” | **“在当前数据与任务场景下，这个动作试过吗？真实收益多大？有没有反例或复发记录？”** |

### 2.2 五项核心工程设计

1. **L1 唯一事实源 + L3 确定性规则 + L2 可删库重建的派生层**（[`compiler.py`](v3/lesson_wiki/compiler.py)）
   - 所有业务事件、命中/复发反馈（`stage=wiki_feedback`）与人工状态标注（`stage=wiki_status`）均以只追加方式写入 `memory/lessons/<intent>/<schema_fp>.jsonl`。
   - L2 SQLite 模式库（`memory/lessons_wiki.db`，WAL 模式 + 单写者串行锁）与向量缓存全部为派生物。修改 L3 场景分档阈值或签名规则后，执行 `python -m v3.lesson_wiki.rebuild` 即可从 L1 逐字节确定性重建（并自动带回已验证的 LLM 文字与近似判定缓存）。
   - 严格区分两个表指纹：`schema_fingerprint`（列名 + 类型）用于跨时间累积同结构表的历史经验；`file_fingerprint`（行列数 + 列名 + 类型）用于 `scope` 升级判定，防止仅在同一张表上微调几行就误把局部特例晋升为全局规则（`global`）。

2. **事实计算与后台 LLM 归纳严格解耦（4 道防幻觉硬校验）**（[`refine.py`](v3/lesson_wiki/refine.py) · [`llm.py`](v3/lesson_wiki/llm.py)）
   - 场景分档（样本/特征规模、类别不平衡度、列角色、表形态等）、模式签名、`effect`（`mean_delta`、`win_rate`）、`scope` 与基础图谱边 **100% 由确定性代码计算，零 LLM 参与**。
   - 仅当模式出现新动作细节、新诊断或胜率跨 `0.5` 翻转时，才在任务交付后的后台守护线程触发 LLM 归纳/改写（绝不阻塞用户交付）；产出文字必须通过 **4 道硬防线**：
     1. 结构化字段完整且规则长度达标；
     2. **防信息缩水**：改写后正文长度不得低于旧版 `70%`；
     3. **禁止阿拉伯数字**：所有指标数字由系统代码动态拼接，杜绝 LLM 固化或编造数值；
     4. **禁止数据泄露**：全文不得出现实例列名（长度 $\ge 2$）及任一用户原话的连续 6 字窗口片段。
   - 任一防线不通过立即丢弃并回退旧文字，连续失败 3 次自动熔断退避；每次改写前保存快照至 `pattern_versions`，支持随时按版本回滚。

3. **正反证据共存、双路 RRF 排序与 `relapse` 复发降权**（[`retrieval.py`](v3/lesson_wiki/retrieval.py)）
   - 模式主键定义为 `pattern_key = signature + "#" + kind`。同一场景+动作在不同任务上产生相反结果时，系统绝不做“静默覆盖”或“均值抹平”，而是拆分为 `practice` 与 `anti_pattern` 两个独立模式，并自动建立 `conflicts_with` 边。
   - 检索时采用**结构签名逐段匹配 + 可选向量语义提级**的双路倒数排名融合（RRF，$K = 60$），并按复发次数做动态降权：

   $$\text{score} = \frac{\frac{1}{60 + r_{\text{struct}}} + \mathbb{I}(\text{vec})\cdot\frac{1}{60 + r_{\text{vec}}}}{1 + \max(0, \text{relapse\_count})}$$

   - **冲突强制带出**：命中某条建议时，若候选池中存在其 `conflicts_with` 对立模式，系统按配额把反例一并注入决策上下文，避免 Agent 陷入单一正例偏见。
   - **三态精准记账**：严格区分“检索命中 (`hit`)”、“实际采纳 (`applied`)”与“提醒后再犯 (`relapse`)”，并按决策角色裁剪注入内容（规划类看正反例与量化效果、代码生成类只注入精简 `anti_pattern`、评审清单默认关闭防锚定偏见）。

4. **向量预筛 + 并查集 + 判定记忆的近似治理**（[`dedup.py`](v3/lesson_wiki/dedup.py)）
   - 解决“签名分档切不干净导致的同质模式膨胀”：在同 `(intent, decision_point, kind)` 桶内做余弦预筛（默认阈值 `0.68`、Top-8 近邻）→ 并查集连通分量聚组 → LLM 分批判定（`merge / variant / conflict / new`）。
   - 判定结果按 `(config_hash, text_hash)` 持久化至 `judged_pairs`，配置或规则正文未变时零重复消耗 token；幂等重放为 `supersedes`（高置信度合并，实例较少方置 `retired` 但不搬迁 L1 溯源）、`variant_of` 或同 `kind` 冲突边。对 `mining/optimize` 设硬保护，不同参数迁移组合绝不互相退休。

5. **跨语言安全出口与可观测人工治理**（[`output_language.py`](v3/lesson_wiki/output_language.py) · [`http.py`](v3/lesson_wiki/http.py)）
   - 当中文任务沉淀的规则在英文模式下被检索（或反之）时，出口层先用正则 + JSON 解析把代码块、列名、路径、`k=v`、标识符与数字替换为 `__LO_n__` 占位符，再做带 LRU 缓存的受限按需翻译并校验占位符零增删，原文不污染 L1/L2。
   - 前端图谱面板（`/lessons/*`）支持按子系统/状态过滤、追溯到来源任务与版本记录，并支持人工将已固化进 Skill 或代码守卫的经验标记为 `absorbed` 或 `retired`（先写 L1 `wiki_status`，优先级永远高于自动近似判定）。

![Tabula 经验知识图谱界面](docs/assets/lesson-knowledge-graph.png)

> 图示为 Tabula 知识图谱视图（104 条模式、300 条关系边、19 组冲突边）。左侧按节点类型区分有效做法、无效做法、已知陷阱、已吸收/退役模式、决策点与 Skill；右侧抽屉可展开来源任务、历史版本、关联边与 Ming 轨迹摘要，并支持人工标记吸收或停用。图中所示回归轨迹快照因指标未达复用门槛被标记为「仅追溯，不作建议」，仍保留完整过程供人工复盘，但不会自动注入新任务。

---

<a id="zh-guardrails"></a>

## 3. 核心机制二：四大子系统的确定性护栏与闭环交付

### 3.1 Ming 建模与本地预测（`ann_agents` + `ann_predict`）

- **四类表格模型族统一管线**：通过 `v3/skills/ml/<kind>/model.yaml` 统一管理 **ANN (PyTorch)、线性模型（线性/逻辑回归）、随机森林、CatBoost**，覆盖二分类、多分类与回归；支持用户显式点名或按样本量与数据特征确定性选型。
- **固定切分多轮优化与提级策略**：所有训练在 Daytona 云沙箱中执行，保留独立 held-out test 集并执行数据泄露检查。首轮达标直接交付；未达标时基于验证指标与诊断曲线进入迭代优化（优先低成本调参，连续停滞达到 `OPTIMIZE_STALL_PATIENCE` 后从最优快照升级可重放特征工程）。
- **全局最优轮次同源快照与本地复算交付**（[`trainer_graph.py`](v3/ann_agents/graph/trainer_graph.py)）：跨轮将模型权重、输入预处理变换、标签映射、切分标识与验证指标作为原子快照提交；即使后续轮次退步或特征工程失效，最终交付仍严格恢复到最佳验证轮。交付前在本地用真实原始验证行执行推理复算（`SMOKE_TEST_TOLERANCE`），通过后才写入模型注册表。
- **双层轨迹经验复用**（[`round_experience.py`](v3/ann_agents/round_experience.py) · [`trajectory_snapshot.py`](v3/ann_agents/trajectory_snapshot.py)）：
  - **单轮动作投票**：仅准入满足严格契约的父子轮迁移（同 `validation_id`、同口径指标、$\left|\Delta\right| > \text{OPTIMIZE\_MIN\_DELTA}$）；优化选参时按历史任务 `thread_id` 计票（正例 `+1`、反例 `-1`），屏蔽净负分动作组合。
  - **全任务轨迹热启动**：新任务规划首轮时按 `same_file > same_schema > similar_intent` 三级匹配合格历史轨迹快照，安全迁移超参配置（不覆写当前任务的目标列、特征与切分种子），并在报告中标明 `baseline_source`。
- **生产级本地预测接口（`POST /predict`）**：支持模型自动匹配或显式指定、未见类别占比超限阻断（`PREDICT_UNSEEN_CAT_RATIO`）、数值分布漂移与缺失率突变告警，并在 Excel 插件内一键将预测结果插入当前工作簿的新工作表。

![Ming CatBoost 分类训练优化轨迹报告](docs/assets/ming-training-trajectory.png)

> 图示为一次真实的 CatBoost 分类训练报告：基线 `f1_macro = 0.6421`，经 6 轮诊断与调优后在第 3 轮达到最优 `0.7123` 并作为最终交付轮；`Experience consolidation` 明细清晰展示 5/6 轮达阈值入库、第 5 轮持平（`+0.0000`）留表但不入单轮经验库、第 3 轮全任务快照入库作为热启动基线，末尾附带交付前本地推理复算通过记录。

---

### 3.2 数据分析与图基工坊（`analysis_agents` + `viz_studio`）

- **结构化编排管线**（[`analysis_subagent.py`](v3/analysis_agents/graph/analysis_subagent.py)）：`data_profiling → insight → planning → [data_cleaning] → [ui_design | default_layout] → skill_select → analysis(ChartSpec 循环子图) → deploy_dashboard → chart_insights → generate_report → [multimodal_review] → review_expert`。
- **图型深度资格与双层质量门控**：
  - `viz_eligibility` 基于表结构确定性判断适合的复合/深度图型配额（`RICHER_MIN` / `RICHER_MAX`），避免所有分析都退化成千篇一律的基础柱状图；
  - **内层视觉自检**聚焦“单张图是否画错、遮挡或坐标异常”，**外层评审专家**聚焦“整组看板是否回应了用户真实分析意图”；
  - 当外层评审打回 `skill` 或 `ui_design` 时，通过 [`review_choice.py`](v3/analysis_agents/agents/review_choice.py) 触发二选一 `interrupt()`，将修改方向与补充意见交由用户确认后再重组改法。
- **本地交互式仪表盘与生命周期托管**：自动生成并启动本地 Streamlit + Plotly 交互看板（侧边栏筛选器 + KPI + VLM 单图洞察），启动时自动清理孤儿进程，运行期按 `DASHBOARD_IDLE_MINUTES` 与 `DASHBOARD_MAX_RUNNING` 自动回收闲置实例。
- **图基工坊（`viz_studio`）与跨表试验账本（[`skill_trials.py`](v3/tools/skill_trials.py)）**：内置 15 类可视化 Skill 基座（柱状、折线、面积、箱线、气泡、雷达、瀑布、树图、桑基、子弹图、柱线复合、柱点对照等），支持 AI 生成新 Skill、基于样表在沙箱渲染海报级预览与导入导出。评审触发的 Skill 变体按数据指纹记账对比，默认不覆写基座（`SKILL_AUTO_MERGE=false`），防止单一数据集上的局部修正导致基座能力退化。

![销售与利润交互式分析仪表盘](docs/assets/dashboard-preview.png)

![Tabula 图基工坊预览界面](docs/assets/chart-studio.png)

---

### 3.3 可复用脚本生成（`script_agents`）

面向“用户需要把同一套 Excel 清洗、拆分、汇总规则带走并每周反复执行”的场景，[`script_graph.py`](v3/script_agents/graph/script_graph.py) 强调**规格无歧义、代码无危险、边界不崩溃**：

1. **双中断对齐**：多 Sheet 表先走 `pick_sheet` 中断，再通过 `confirm_spec` 将结构化处理步骤与涉及列名交用户确认，允许打回修正。
2. **安全硬闸（`static_review`）**：基于 AST 静态扫描语法、列名与危险调用；若存在未授权的系统/网络危险调用且重生成 Skill 仍无法消除，流程**硬终止，绝不降级交付**。
3. **沙箱三遍验证（`sandbox_verify`）**：依次在**真实输入表、缺失关键列、空表**三种边界条件下执行验证，区分“上游 API / 沙箱环境故障”与“脚本自身缺陷”，避免无效烧轮。

---

### 3.4 通用助手与 MCP 工坊（`general_agents` + `mcp_studio`）

- **MCP 自动化验证工坊**（[`verify_flow.py`](v3/mcp_studio/verify_flow.py)）：接入新 MCP 服务（stdio / HTTP）时，自动执行 `connect → list_tools → classify_risk → plan_trials → run_trials → skill_write → skill_validate → commit`。仅对低风险只读工具做试调，依据真实试调结果生成并校验 Skill 文档，验证通过后由用户显式激活。
- **无结果不成闸的交付约束**（[`gates.py`](v3/general_agents/gates.py)）：`GateMiddleware` 对每次工具调用记录真实账本（含 `call_id` 摘要、执行预算、重复调用拦截与 HITL 审批计数），拒绝被用户否决过的工具反复弹窗重试；核验只认账本中真实成功的调用与磁盘产物。工具报错后的成功修正参数自动脱敏（剥离盘符路径与用户名）并沉淀进 `Lesson Wiki`。

---

<a id="zh-layout"></a>

## 4. 仓库结构与技术栈

### 4.1 目录概览

```text
analysis_agent/
├── README.md                   # 双语统一文档（默认英文 + 简体中文）
├── LICENSE                     # Apache License 2.0 开源协议
├── pyproject.toml              # Python 3.12 与 uv 依赖配置（含 PyTorch CPU 源）
├── requirements.txt            # pip / uv pip 兼容依赖清单
├── .env.example                # 全量配置模板与默认值说明
├── server_entry.py             # PyInstaller 冻结态后端入口（含 Streamlit 子进程接管与 --selfcheck）
├── docs/assets/                # 中英文概念架构图与产品截图资源
├── v3/                         # 主线后端（FastAPI + LangGraph 多智能体系统）
│   ├── main.py                 # FastAPI 统一入口（/route、/models、/predict、/health 与各子路由）
│   ├── config.py               # 全局热读取配置（重试、评审、Embedding、Lesson Wiki）
│   ├── graph/                  # 主管图（supervisor.py）与各子图薄封装入口
│   ├── analysis_agents/        # 数据分析主图、ChartSpec 子图、UI 设计与双层评审
│   ├── ann_agents/             # Ming 建模主图（4 模型族、轨迹快照、单轮经验投票）
│   ├── ann_predict/            # 本地模型注册表、漂移校验与推理引擎
│   ├── script_agents/          # 脚本生成主图、安全静态审查与三遍验证
│   ├── general_agents/         # 通用助手、GateMiddleware 与本机/MCP 工具执行
│   ├── lesson_wiki/            # 编译式经验知识库（L1→L2 编译、RRF 检索、LLM 归纳、并查集去重、/lessons API）
│   ├── viz_studio/             # 图基工坊（AI 生成、样表预览与基座管理）
│   ├── mcp_studio/             # MCP 服务接入、风险分级试调与 Skill 生成
│   ├── infra/                  # Daytona 沙箱、数据画像、本地仪表盘托管、i18n、设置中心
│   ├── skills/                 # 内置可视化 / 分析 / 脚本 / ML 模型家族 Skill 模板库
│   ├── i18n/                   # 中英文运行时文案字典（en.json / zh.json）
│   └── tests/                  # 73 个离线验证与回归测试模块（无网络依赖、隔离临时目录）
├── excel-addin/                # Windows Excel 插件宿主与前端
│   ├── ExcelAddin/             # C# Excel-DNA 插件（Ribbon、WebView2、PaneControlBridge、BackendHost）
│   └── frontend/               # Vite + React + TypeScript 侧边栏界面（对话、图谱、工坊、配置中心）
├── build/                      # PyInstaller 后端冻结打包脚本（build_exe.py）与 spec
└── packaged/                   # Inno Setup Windows 用户级安装包工程（Tabula.iss）
```

### 4.2 核心技术栈

| 分层 | 技术选型 |
| --- | --- |
| **后端与编排** | Python 3.12 · FastAPI · SSE (`sse-starlette`) · LangGraph · LangChain OpenAI · Pydantic v2 |
| **数据与建模** | Pandas · NumPy · PyTorch (CPU) · scikit-learn · CatBoost · Plotly · Streamlit · OpenPyXL |
| **执行与存储** | Daytona Cloud Sandbox · SQLite (WAL) · Append-only JSONL · ChromaDB（可选向量提级） |
| **桌面与前端** | C# Excel-DNA (`.NET 4.8`) · WebView2 · React 18 · TypeScript · Vite · Inno Setup 6 |

---

<a id="zh-quickstart"></a>

## 5. 快速开始

### 5.1 方式一：使用 Windows 安装包（推荐终端用户）

前往 [GitHub Releases](https://github.com/Jeese-yang/Tabula/releases) 下载最新 Windows 用户级安装包（`Tabula_Setup_0.3.0.exe`，约 305 MB，免管理员权限，默认安装至 `%LOCALAPPDATA%\Programs\Tabula\`；升级安装自动保留用户的 `.env`、Skill 注册表与运行期经验数据）：

1. **安装并启动**：运行 `Tabula_Setup_0.3.0.exe` 完成安装后启动 Excel，点击功能区的 **Tabula** 选项卡打开侧边栏；
2. **配置 3 项 API Key 即刻可用**：打开**设置中心**，依次填入 **LLM**（`BASE_URL` / `API_KEY` / `MODEL_NAME`）、**VLM 视觉模型**（`VISION_BASE_URL` / `VISION_API_KEY` / `VISION_MODEL_NAME`）与 **Daytona API Key**（`DAYTONA_API_KEY`），即可完整使用数据分析（含多模态视觉评审与单图洞察）、模型训练预测与脚本生成全部核心能力；
   > *提示：* 如果你使用的模型本身支持多模态视觉，LLM 与 VLM 可复用同一组 API 凭证；若暂不配 VLM，系统会自动平滑跳过视觉评审与单图洞察。
3. **可选增强项**：按需配置 Embedding 模型（开启语义提级与近似去重）或 `TAVILY_API_KEY`（开启通用助手联网搜索）。

### 5.2 方式二：从源码启动（面向开发者）

#### 1) 安装 Python 依赖（推荐 Python 3.12）

```powershell
# 推荐：使用 uv（自动读取 pyproject.toml 并使用轻量级 PyTorch CPU 源）
uv sync

# 或使用标准 pip
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

#### 2) 配置 `.env`

```powershell
Copy-Item .env.example .env
```

在 `.env` 中至少填写以下 4 项必填配置（其余全部具备代码默认值，详见 [`.env.example`](.env.example) 与 [`settings_schema.py`](v3/infra/settings_schema.py)）：

| 环境变量 | 是否必填 | 说明 |
| --- | --- | --- |
| `BASE_URL` / `API_KEY` / `MODEL_NAME` | 必填 | OpenAI 兼容对话模型端点、密钥与模型名 |
| `DAYTONA_API_KEY` | 必填 | Daytona 云沙箱凭证（用于分析绘图、模型训练与脚本三遍验证） |
| `VISION_BASE_URL` / `VISION_API_KEY` / `VISION_MODEL_NAME` | 可选 | 视觉多模态模型；留空自动跳过视觉评审与单图洞察，不阻塞流程 |
| `LESSON_ENGINE` | 可选（默认 `wiki`） | `wiki` 启用编译式经验图谱；`classic` 切回轻量级指纹规则检索 |
| `EMBEDDING_ENABLED` / `EMBEDDING_MODEL_NAME` | 可选（默认 `false`） | 显式开启后才将检索文本发往 Embedding 接口；关闭时结构签名检索与 LLM 文字归纳照常工作 |
| `APP_LANG` | 可选（默认 `zh`） | 后端与提示词语言（`en` / `zh`）；修改后需重启后端进程以刷新模块级提示词 |

#### 3) 启动 `v3` FastAPI 后端

```powershell
# 必须在仓库根目录以包模式启动（切勿直接 python v3/main.py）
$env:PYTHONIOENCODING = "utf-8"
.\.venv\Scripts\python.exe -m v3.main
# 默认监听 http://127.0.0.1:38471，可通过 BACKEND_PORT 指定其他端口。
```

#### 4) 启动前端调试或构建 Excel 插件

```powershell
# 方式 A：浏览器独立调试前端（无需 Excel）
cd excel-addin\frontend
npm install
npm run dev

# 方式 B：编译 C# Excel-DNA 插件（会自动构建前端并拷入 WebContent/）
cd excel-addin\ExcelAddin
dotnet build
# 在 Excel「文件 → 选项 → 加载项 → Excel 加载项」中浏览加载 ExcelAddin64.xll
```

#### 5) 离线验证套件与知识库运维命令

`v3/tests/` 包含 73 个离线验证脚本（打桩临时目录，不调用真实 API、不污染本地 `memory/`）：

```powershell
$env:PYTHONUTF8 = "1"

# 验证 Lesson Wiki 增量编译 vs 全量重建逐字节一致性、检索与去重
.\.venv\Scripts\python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T05
.\.venv\Scripts\python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T09

# 验证 Ming 轨迹快照与单轮动作投票
.\.venv\Scripts\python.exe -m v3.tests.ann_agents.verify_trajectory_snapshot
.\.venv\Scripts\python.exe -m v3.tests.ann_agents.verify_round_experience

# 修改 L3 场景规则后，从 L1 JSONL 全量重建 L2 SQLite 模式库（保留 LLM 文字与判定记忆）
.\.venv\Scripts\python.exe -m v3.lesson_wiki.rebuild
```

---

<a id="zh-roadmap"></a>

## 6. 未来演进与 Roadmap

### 6.1 将 `lesson_wiki` 抽离为独立开源 Python 包（`pip install`）

当前 [`v3/lesson_wiki/`](v3/lesson_wiki/) 已在架构上完成核心引擎与业务子系统的解耦：编译器、SQLite 模式库、双路 RRF 检索、后台 LLM 归纳校验层与并查集近似判定均只依赖抽象协议 [`LessonAdapter`](v3/lesson_wiki/adapter.py)，不绑定任何具体业务图。下一步计划将其抽离为独立开源的 `pip` 包，面向更广泛的 Agent 生态提供**可验证、可演进的经验学习底座**：

- **服务于 Agent 深度思考（Deep Thinking / Planning）**：在任务拆解、假设生成与策略树展开之前，按结构化场景签名精准注入“经实证有效的策略、高频陷阱与对立反例”，让推理链从历史实证出发，而不是每次从零试错。
- **把自我反思（Self-Reflection）升级为结构化复利**：超越单会话内的口头复盘，将反思落账为可验证的 `scene → action → outcome` 事件，严格区分“想起经验”、“实际采纳”与“再次复发”，使 Agent 在数百次任务后形成可审计的能力复利。
- **跨框架、多场景即插即用**：通过实现轻量的 `LessonAdapter`（定义决策点、场景签名与结果证据契约），无缝接入 LangGraph、AutoGen、Claude Agent SDK 或自研 ReAct / Coding / Deep Research / AIOps Agent，开箱获得 L1 事实源、确定性编译、冲突图谱、异步脱敏归纳与人工治理全套能力。

### 6.2 近期工程路线

- **经验生命周期与复用效果治理**：引入复用前后的归因对照与负反馈自动降权/休眠/淘汰机制，避免长期运行中因数据分布或工具版本漂移导致的经验老化。
- **原生时间序列预测能力**：基于确定性时间滚动切分与轻量 Python 模型栈（如 `statsforecast` 或带滞后/滚动特征的树模型），补齐按日/月预测销量、现金流等高频 Excel 场景，避免普通随机切分引发的未来信息泄露。
- **本地数据平滑热迁移与端口自适应**：支持安装包跨版本升级时的经验图谱与会话模式自动迁移，优化多实例/端口占用场景下的前后端连接韧性。

---

## 7. 致谢

- 感谢 **Andrej Karpathy** 提出的 [LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) 理念，以及 [nashsu/llm_wiki](https://github.com/nashsu/llm_wiki) 在持久知识编译、双路检索与页面维护上的参考实践。Tabula 的 `Lesson Wiki` 将这套思想延伸至多智能体的决策、行动与实证结果治理领域。

## 8. 开源协议

本项目基于 **Apache License 2.0** 开源，完整条款详见 [LICENSE](LICENSE)。
