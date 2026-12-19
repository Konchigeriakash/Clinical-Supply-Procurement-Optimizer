# Cocytus — Module Walkthrough Guide

**Cocytus** splits procurement planning into **five deterministic modules** under `src/cocytus/`. Python computes every quantity, cost, and risk flag; the optional copilot proposes validated budget/month settings and explains verified outputs. Human approval remains required.

| Order | Module | Core Question | Walkthrough |
| :---: | :--- | :--- | :--- |
| **1** | **Need forecasting** | *How much of each item do we need, and by when?* | [01_need_agent.md](01_need_agent.md) |
| **2** | **Supplier sourcing** | *Which vendors qualify, and what options exist?* | [02_sourcing_agent.md](02_sourcing_agent.md) |
| **3** | **Budget optimization** | *What is the optimal allocation within budget?* | [03_budget_agent.md](03_budget_agent.md) |
| **4** | **Risk review** | *What could go wrong with this plan?* | [04_risk_agent.md](04_risk_agent.md) |
| **5** | **Coordination** | *How do all results unify and verify?* | [05_coordinator_agent.md](05_coordinator_agent.md) |

---

## Quick End-to-End Walkthrough

```python
from cocytus.loader import load_dataset
from cocytus.need import NeedAgent
from cocytus.sourcing import SourcingAgent
from cocytus.budget import BudgetAgent
from cocytus.risk import RiskReviewerAgent
from cocytus.coordinator import Coordinator

ds = load_dataset("data")

needs = NeedAgent(ds).run_all()                                  # 1. Demand + FEFO + deadlines
sourcing = SourcingAgent(ds).run_all(needs)                      # 2. Vendor rules + splits + late pool
budget_plan = BudgetAgent(ds).run(needs, sourcing)               # 3. 5-stage HiGHS MILP
risk_report = RiskReviewerAgent(ds).run(budget_plan, needs, sourcing)  # 4. Read-only audit

# Or run all 4 + verification + summary via Coordinator:
plan = Coordinator(data_dir="data").run(budget_inr=180000)       # 5. Unified SupplyPlan
print(plan.executive_summary)
```
