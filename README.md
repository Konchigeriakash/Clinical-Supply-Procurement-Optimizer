# Cocytus — Clinical Procurement Optimization

[![CI](https://github.com/Konchigeriakash/Cocytus/actions/workflows/ci.yml/badge.svg)](https://github.com/Konchigeriakash/Cocytus/actions/workflows/ci.yml)

A Python application that helps a clinic plan medicine procurement under a limited budget. Cocytus forecasts demand, accounts for expiry dates and incoming inventory, selects eligible suppliers, optimizes purchasing, and presents decisions for human approval.

**[Technical architecture](docs/architecture.md) · [Agent walkthrough](walkthrough/) · [Dataset sources](data/real_world_clinical/SOURCES.md) · [Tests](tests/)**

This is a procurement planning prototype. Purchase orders are simulated and never sent to suppliers. It is intended for demonstration and development.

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
| Budget optimization | Five-stage lexicographic MILP across critical, essential and routine fulfillment, cost and tie-breaking |
| Risk review | Read-only rules surface shortages, late deliveries, expiry and price risks |
| Human approval | Editable plans, version supersession, dataset freshness checks and transactional approval |
| Receiving | Simulated PDF/CSV purchase orders, incoming stock and recorded deliveries |

The web UI takes the user through **Overview → Needs Your Decision → Orders & Receiving**. Plans, audit events and delivery records are stored locally in SQLite.

## Run the demo

Python 3.11 or newer is required. The default dataset contains 20 products, 8 suppliers and 80 quotes. A second dataset derived from public pharmacy and procurement sources is also included.

```bash
git clone https://github.com/Konchigeriakash/Cocytus.git
cd Cocytus
python -m venv .venv
```

Activate the environment with `.venv\Scripts\activate` on Windows (Command Prompt) or `source .venv/bin/activate` on macOS/Linux, then:

```bash
python -m pip install -e .
python -m cocytus.api --host 127.0.0.1 --port 8000 --open
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). Windows users can also double-click `start.bat` to install dependencies and launch the demo.

1. Select the default supply list and a budget.
2. Run the planner and review any flagged decisions.
3. Approve the plan to generate simulated purchase orders, then mark a delivery as received.

Run the same workflow through the CLI:

```bash
cocytus run --data-dir data --budget 180000 --month 2026-12 --user demo
cocytus show <PLAN_ID> --product P01
cocytus approve <PLAN_ID> --user demo --note "Demo approval"
cocytus orders <PLAN_ID> --out-dir runtime/orders --user demo
```

## Engineering and validation

- Python 3.11+, FastAPI, Pydantic, NumPy, pandas, SciPy/HiGHS, SQLite, ReportLab and vanilla JavaScript.
- The solver locks the optimal result of each priority stage before optimizing the next. See the [budget engine](src/cocytus/budget/engine.py).
- Approval checks dataset freshness and uses a SQLite write transaction for the order lifecycle. See [services.py](src/cocytus/services.py).
- The [default data](data/) and [alternative dataset documentation](data/real_world_clinical/SOURCES.md) make the example reproducible.

<p align="center">
  <img src="assets/budget-fulfillment-graph.svg" alt="Illustration of the documented budget versus fulfillment experiment" width="100%" />
</p>

The recorded default-data experiment reaches 100% critical-item coverage with a ₹180,000 budget. Results depend on the supplied dataset and planning assumptions. See the [technical architecture](docs/architecture.md) for the full example and solver stages.

## Tests

```bash
python -m pip install -e ".[dev]"
ruff check src tests
pytest -v
```

GitHub Actions runs lint and pytest across Python 3.11, 3.12 and 3.13. The [recorded CI run](https://github.com/Konchigeriakash/Cocytus/actions/runs/50382834615) passed all three jobs, with 40 tests passing on Python 3.12. Tests cover API behavior, input validation, forecasting, sourcing, optimization, risk checks and the plan/approval/order lifecycle.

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


**Local-only demo.** Cocytus has no authentication system and must be served on loopback. All purchase orders are simulated and never transmitted. Use an isolated local dataset and runtime volume.
