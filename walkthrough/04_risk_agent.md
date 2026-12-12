# Agent 4 — Risk Agent (`src/cocytus/risk/`)

**Purpose:** Performs a **strictly read-only** audit over the optimized `BudgetPlan`, `NeedReport`s, and `SourcingResult`s to surface severity-sorted risk flags.

---

## Files

- `engine.py` — `review_risks()`, `build_risk_summary()`
- `schemas.py` — `RiskReport`, `RiskFlag`, `RISK_CODES`
- `verify.py` — `verify_risk_report()`, `check_risk_summary()`
- `agent.py` — `RiskReviewerAgent` (wraps untrusted names in `<untrusted_data>` delimiters for optional LLM summary)

---

## How the Code Works

Evaluates 10 deterministic rules on a deep copy (`plan.model_copy(deep=True)`) and sorts findings by `(severity, product_id, code)`:

| Code | Severity | Condition |
| :--- | :--- | :--- |
| `CRITICAL_UNMET` | `HIGH` | Critical shortfall |
| `UNMET_NON_CRITICAL` | `MEDIUM` / `LOW` | Essential / routine shortfall |
| `DELIVERY_RISK` | `HIGH` / `MEDIUM` | `LATE_ONLY` without late approval |
| `MISSING_QUOTATIONS` | `HIGH` / `MEDIUM` | `NO_VIABLE_SUPPLIER` |
| `APPROVED_LATE_DELIVERY` | `HIGH` / `MEDIUM` | User approved a late supplier |
| `SINGLE_SUPPLIER_DEPENDENCY` | `MEDIUM` | Only 1 eligible on-time supplier |
| `EXPIRY_WASTE` | `MEDIUM` / `LOW` | Expired/waste stock or excess overbuy |
| `QUOTE_JUMP` | `HIGH` / `MEDIUM` | Price jump vs. `quote_history.csv` |
| `LOW_BUFFER` | `MEDIUM` | Arrival margin `< low_buffer_days` |
| `MANUAL_OVERRIDE` | `LOW` | Manual pre-sourcing override applied |

---

## Code Walkthrough

```python
from cocytus.loader import load_dataset
from cocytus.need import NeedAgent
from cocytus.sourcing import SourcingAgent
from cocytus.budget import BudgetAgent
from cocytus.risk import RiskReviewerAgent

ds = load_dataset("data")
needs = NeedAgent(ds).run_all()
sourcing = SourcingAgent(ds).run_all(needs)
budget_plan = BudgetAgent(ds).run(needs, sourcing, budget_inr=180000)

report = RiskReviewerAgent(ds).run(budget_plan, needs, sourcing)
print(report.summary)
for flag in report.flags[:5]:
    print(f"[{flag.severity}] {flag.product_id} {flag.code}: {flag.message}")
```
