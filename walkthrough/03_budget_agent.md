# Agent 3 — Budget Agent (`src/cocytus/budget/`)

**Purpose:** Globally optimizes procurement across all products within available budget using a **5-stage lexicographic MILP** (`scipy.optimize.milp` / HiGHS).

---

## Files

- `engine.py` — `_solve_milp_stages()`, `allocate_budget()`, `_build_supplier_decisions()`
- `schemas.py` — `BudgetPlan`, `BudgetLineItem`, `PlanAllocation`, `SupplierDecision`, `OptimizationSummary`
- `verify.py` — `verify_budget_plan()` (independent constraint & cost check)
- `agent.py` — `BudgetAgent` wrapper

---

## How the Code Works

1. **Decision Variables:**
   - `f_p` (int): fulfilled units (`0 <= f_p <= net_need_p`)
   - `y_{p,s}` (binary): `1` if supplier `s` is selected for product `p`
   - `k_{p,s}` (int): number of packs ordered (`qty = pack_size * k_{p,s}`)
2. **Sparse Constraints (`scipy.sparse.csc_matrix`):**
   - Budget cap (`unit_price * qty + additional_cost * y <= available_budget`)
   - MOQ & capacity (`min_packs * y <= k <= max_packs * y`)
   - Fulfillment & anti-overbuy (`f_p <= sum(qty)` and no unnecessary overbuy beyond forced MOQ/pack rounding)
3. **5-Stage Lexicographic Solve:**
   - **Stages 1–3:** Maximize normalized fulfillment for `critical`, then `essential`, then `routine` (locking each achieved % before solving the next).
   - **Stage 4:** Minimize total cost (`unit_price * qty + additional_cost`).
   - **Stage 5:** Tie-break by higher `reliability_pct`, faster `total_days`, and `supplier_id` (only runs if Stage 4 succeeds).

---

## Code Walkthrough

```python
from cocytus.loader import load_dataset
from cocytus.need import NeedAgent
from cocytus.sourcing import SourcingAgent
from cocytus.budget import BudgetAgent

ds = load_dataset("data")
needs = NeedAgent(ds).run_all()
sourcing = SourcingAgent(ds).run_all(needs)

plan = BudgetAgent(ds).run(
    needs,
    sourcing,
    budget_inr=180000,
    approved_late_suppliers={"P06": {"HealthLine"}},  # optional late opt-in
)
print(plan.optimization)
print(f"Spent Rs {plan.total_spent_inr:,.2f} | Remaining Rs {plan.remaining_budget_inr:,.2f}")
```
