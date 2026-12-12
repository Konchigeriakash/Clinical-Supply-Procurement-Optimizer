# Agent 5 — Coordinator Agent (`src/cocytus/coordinator/`)

**Purpose:** Orchestrates Agents 1–4 (`Need -> Sourcing -> Budget -> Risk`), compiles the unified `SupplyPlan`, enforces cross-agent invariants, and connects to persistence/approval services.

---

## Files

- `agent.py` — `Coordinator` class (`run()`, optional LLM executive summary paraphrasing)
- `build.py` — `assemble_supply_plan()`, `build_lines_and_cards()`, `build_executive_summary()`
- `plan.py` — `SupplyPlan`, `SupplyPlanLine`, `ProductCard`, `PlanStatus`
- `verify.py` — `verify_plan()` (verifies dataset hash, card-to-line sync, budget, and risk invariants)
- `store.py` — SQLite-backed `save_plan()`, `load_plan()`, `list_plans()`

---

## How the Code Works

1. **`Coordinator.run()`:** Loads `Dataset`, invokes `NeedAgent`, `SourcingAgent`, `BudgetAgent`, and `RiskReviewerAgent`, assembles `SupplyPlan`, and runs `verify_plan()` (falling back to deterministic text if LLM checks fail).
2. **Lifecycle & Safety (`services.py`, `orders.py`):**
   - `build_and_save_plan()` persists `v1` (`pending_approval`) in SQLite `runtime/cocytus.db`.
   - `apply_edits()` creates `v(N+1)` (`edited`) and atomically marks the parent `superseded`.
   - `approve_plan()` checks SHA-256 `StaleDataError`, claims the plan with `BEGIN IMMEDIATE`, commits budget/incoming stock, and writes zero-network `SIMULATED, NOT SENT` CSV & PDF POs.

---

## Code Walkthrough

```python
from cocytus.coordinator import Coordinator
from cocytus.presentation import build_plan_presentation

# Stateless full-pipeline run
plan = Coordinator(data_dir="data").run(budget_inr=180000)
print(plan.executive_summary)

# Plain-English UI summary & decision cards
pres = build_plan_presentation(plan)
print("Auto-handled:", pres["auto_handled"])
print("Top decision card:", pres["decision_cards"][0]["headline"])
```
