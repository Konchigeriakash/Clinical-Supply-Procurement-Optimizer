# Agent 1 — Need Agent (`src/cocytus/need/`)

**Purpose:** Determines *what* is needed, *how much* (`net_need`), and *by when* (`need_by_date`) for every product.

---

## Files

- `calculations.py` — Deterministic forecasting, FEFO batch simulation, safety stock, in-transit cover, and deadlines
- `schemas.py` — `NeedReport`, `NeedOverrideInput`, `NeedFlag`
- `verify.py` — `verify_need_report()`, `check_explanation_numbers()`
- `agent.py` — `NeedAgent` wrapper (optional LLM explanation + verification fallback)

---

## How the Code Works

1. **Demand (`compute_forecast_demand`):** Averages the last `forecast_window_months` rows from `usage_history.csv` and divides by `30.0` for `daily_demand`.
2. **FEFO Stock (`simulate_fefo`):** Sorts `stock_batches.csv` by `(expiry_date, batch_id)`. Excludes batches with `expiry_date <= planning_date` (`expired_stock`) and calculates units that will expire before being consumed (`projected_waste`).
3. **Safety Stock (`compute_safety_stock`):** Applies `safety_stock_policy` (`fixed_qty`, `days_of_cover`, or `max`).
4. **Net Need & Deadline (`assess_product_need`, `compute_deadline_and_stockout`):**
   - Counts `in_transit.csv` (plus approved `incoming_po_stock`) arriving within `[planning_date, planning_date + order_cycle_days]`.
   - `net_need = ceil(max(0, daily_demand * order_cycle_days + safety_stock - usable_stock - in_transit))`.
   - Computes `delivery_deadline_days` and `need_by_date` from stock cover minus `delivery_buffer_days`.
5. **Planner Overrides (`NeedOverrideInput`):** Optional manual `net_need`, `delivery_deadline_days`, or `tier` overrides applied before sourcing.

---

## Code Walkthrough

```python
from cocytus.loader import load_dataset
from cocytus.need import NeedAgent, NeedOverrideInput

ds = load_dataset("data")
agent = NeedAgent(ds)

# Single product with full calculation trace
p01 = agent.run_product("P01")
print(p01.net_need, p01.need_by_date, p01.flags)
print("\n".join(p01.calculation_trace))

# All products with a manual override
reports = agent.run_all(
    overrides={"P01": NeedOverrideInput(product_id="P01", net_need=1200, note="Camp surge")}
)
```
