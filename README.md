# Cocytus — Clinical Procurement Optimization

[![CI](https://github.com/Konchigeriakash/Cocytus/actions/workflows/ci.yml/badge.svg)](https://github.com/Konchigeriakash/Cocytus/actions/workflows/ci.yml)

A Python application that helps a clinic plan medicine procurement under a limited budget. Cocytus forecasts demand, accounts for expiry dates and incoming inventory, selects eligible suppliers, optimizes purchasing, and presents decisions for human approval.

**[Architecture](docs/architecture.md) · [Design decisions](docs/DESIGN_DECISIONS.md) · [Forecast backtest](docs/FORECAST_BACKTEST.md) · [Performance](docs/PERFORMANCE.md) · [Interview preparation](docs/INTERVIEW_PREP.md)**

[Scaling](docs/SCALING.md) · [Dataset sources](data/real_world_clinical/SOURCES.md) · [Module walkthrough](walkthrough/)

This is a local-only procurement planning prototype, with no authentication system. Purchase orders are simulated and never sent to suppliers. It is intended for demonstration and development, with no public hosted deployment.

## Local application preview

![Cocytus local dashboard](docs/images/demo.jpg)

Captured in the running Docker demo during [CI verification](https://github.com/Konchigeriakash/Cocytus/actions/runs/50464166305).

## Why this project matters

A clinic must decide which supplies to buy, in what quantities, from which vendors, and when. Expiring stock, unreliable suppliers, pack sizes and a fixed budget make the problem more complex than selecting the cheapest quote.

Cocytus separates these decisions into five deterministic modules and uses the HiGHS mixed-integer linear programming solver to prioritize coverage within budget. Optional LLM integration summarizes the computed results. Quantities, costs and risk flags are computed by Python.

<p align="center">
  <img src="assets/workflow-animated.svg" alt="Cocytus system workflow from forecasting and sourcing through optimization, risk review, and human approval" width="100%" />
</p>

## Main features

| Component | Implementation |
| --- | --- |
| Need estimation | Moving-average demand, safety stock, first-expiry-first-out (FEFO) batch simulation and need-by deadlines |
| Supplier sourcing | Eligibility checks, minimum order quantities, pack rounding, reliability and arrival dates |
| Budget optimization | Bounded five-stage lexicographic MILP across priority tiers, cost and tie-breaking, with explicit stage results and truthful solve status |
| Risk review | Read-only rules surface shortages, late deliveries, expiry and price risks |
| Human approval | Editable plans, version supersession, dataset freshness checks and a stored dataset/month budget cap reserved atomically |
| Receiving | Partial batch receipts with actual expiry, remaining quantities and expiry-aware on-hand stock |

The web UI takes the user through **Overview → Needs Your Decision → Orders & Receiving**. Plans, audit events and delivery records are stored locally in SQLite.

## Run the demo

With Docker Compose v2, start the local demo from the repository root:

```bash
docker compose up --build --wait
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The runtime volume persists the SQLite database and generated files. Stop it with `docker compose down`. See [DEPLOYMENT.md](docs/DEPLOYMENT.md).

### Manual setup

Python 3.11–3.13 is supported by the locked CI matrix. The default dataset contains 20 products, 8 suppliers and 80 quotes. A second dataset derived from public pharmacy and procurement sources is also included.

```bash
git clone https://github.com/Konchigeriakash/Cocytus.git
cd Cocytus
python -m venv .venv
```

Activate the environment with `.venv\Scripts\activate` on Windows (Command Prompt) or `source .venv/bin/activate` on macOS/Linux, then:

```bash
python -m pip install -r requirements.lock
python -m pip install --no-deps --no-build-isolation -e .
python -m cocytus.api --host 127.0.0.1 --port 8000 --open
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). Windows users can also double-click `start.bat` to install dependencies and launch the demo.

1. Select the default supply list and a budget.
2. Run the planner and review any flagged decisions.
3. Approve the plan to generate simulated purchase orders, then record a full or partial delivery with the actual batch expiry date.

Run the same workflow through the CLI:

```bash
cocytus run --data-dir data --budget 180000 --month 2026-12 --user demo
cocytus show <PLAN_ID> --product P01
cocytus approve <PLAN_ID> --user demo --note "Demo approval"
cocytus orders <PLAN_ID> --out-dir runtime/orders --user demo
```

## Architecture and stack

```mermaid
flowchart LR
    W[Web UI / CLI] --> A[FastAPI / service layer]
    CSV[CSV dataset] --> N[Need forecast and FEFO]
    N --> S[Supplier eligibility]
    S --> M[Bounded SciPy HiGHS MILP]
    M --> R[Risk rules]
    R --> H[Human approval]
    A --> N
    H --> DB[(SQLite)]
    DB --> PO[Simulated purchase order exports]
    DB --> N
```

| Stack | Reason |
| --- | --- |
| Python, NumPy, SciPy/HiGHS | Implements deterministic demand arithmetic and constrained integer optimization |
| FastAPI, Pydantic | Validated local API and typed request/report models |
| SQLite | Embedded transactional budget, plan and receipt state |
| pandas, CSV | Local dataset ingestion and reproducibility |
| ReportLab, vanilla JS | Simulated PDF exports and a lightweight browser workflow |
| Docker, pytest, Ruff | Repeatable demo and automated verification |

## Engineering and validation
- The solver locks each proven optimum before advancing, records incomplete stages honestly, and enforces a total time limit. See the [budget engine](src/cocytus/budget/engine.py).
- Approval checks dataset freshness and commits the stored monthly budget reservation, approved plan, order index and incoming stock in one SQLite write transaction. See [services.py](src/cocytus/services.py).
- The [default data](data/) and [alternative dataset documentation](data/real_world_clinical/SOURCES.md) make the example reproducible.

<p align="center">
  <img src="assets/budget-fulfillment-graph.svg" alt="Illustration of the documented budget versus fulfillment experiment" width="100%" />
</p>

The recorded default-data experiment reaches 100% critical-item coverage with a ₹180,000 budget. Results depend on the supplied dataset and planning assumptions. See the [technical architecture](docs/architecture.md) for the full example and solver stages.

## Measured results

- Canonical SMA WAPE **2.01%** versus naive **2.33%** over 100 rolling-origin forecasts.
- Derived clinical sample SMA WAPE **19.76%** versus naive **21.34%** over 125 forecasts.
- Dataset-scoped incoming stock query median **9.056 → 2.501 ms** on a synthetic 100,000-row SQLite dataset.

[Forecast methodology](docs/FORECAST_BACKTEST.md) · [Performance methodology](docs/PERFORMANCE.md). These experiments are development measurements, not clinical accuracy or production capacity guarantees.

## API overview

| Method | Route | Purpose |
| --- | --- | --- |
| GET | /api/health, /api/config | Local readiness and budget policy |
| POST | /api/needs, /api/run | Need preview and procurement plan |
| POST | /api/plan/{id}/override | Edit and recalculate scenario |
| POST | /api/plan/{id}/approve, /reject | Human decision |
| GET | /api/plans, /api/plan/{id}/orders | Read saved plans and simulated order index |
| GET | /api/plan/{id}/orders/{po}/{fmt} | Read-only regenerated PDF/CSV download |
| GET, POST | /api/deliveries, /api/deliveries/receive | View and record partial expiry-dated receipts |

## Tests

```bash
python -m pip install -r requirements.lock
python -m pip install --no-deps --no-build-isolation -e .
ruff check src tests
pytest -v
```

GitHub Actions runs lint, regression tests, the forecast backtest and the Docker smoke test. All four high-severity regression specifications are active tests, with their expected-failure markers removed.

## Repository layout

```text
src/cocytus/    Forecasting, sourcing, MILP, risks, coordination, API and CLI
frontend/       Three-step browser workflow
data/           Example and attributed datasets
tests/          Unit, integration and API tests
walkthrough/    Detailed walkthroughs of the five modules
docs/           System architecture and behavior
```

The application creates local runtime databases, generated orders and audit logs on demand. The source repository contains the inputs, code, and documentation needed to reproduce the demonstration.


## Async scenarios and optional copilot

`POST /api/run` queues a job and returns 202. Poll `GET /api/jobs/{id}` for its status. The local UI compares multiple budget caps and shows stored coverage, spend, risk counts and solver objectives. Identical deterministic planning inputs reuse a verified pending plan.

Set `COCYTUS_COPILOT_ENABLED=1` before starting the local server to reveal the what-if input. Without an API key, the deterministic mock extracts an explicit INR budget and YYYY-MM month. With `ANTHROPIC_API_KEY` and the Anthropic package installed, the optional model proposes only those settings and explains verified results. The human must explicitly approve a pending plan. See [copilot design](docs/COPILOT_DESIGN.md).
