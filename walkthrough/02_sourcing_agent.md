# Agent 2 — Sourcing Agent (`src/cocytus/sourcing/`)

**Purpose:** Evaluates every supplier quote against policy filters, rounds pack sizes/MOQs, builds single/split options, and isolates late vendors.

---

## Files

- `engine.py` — `evaluate_quote()`, `_build_single_option()`, `_build_split_options()`, `source_product()`
- `schemas.py` — `QuoteEvaluation`, `SupplierOption`, `SourcingResult`, `EligibilityCode`
- `verify.py` — `verify_sourcing_result()`, `check_sourcing_numbers()`
- `agent.py` — `SourcingAgent` wrapper (optional LLM paraphrasing + fallback)

---

## How the Code Works

1. **Pack Rounding (`ceil_to_pack` / `floor_to_pack`):** Rounds `min_order_qty` up and `max_available_qty` down to valid `pack_size` multiples.
2. **Hard Eligibility Filter (`evaluate_quote`):** Classifies each quote in priority order:
   - `SUPPLIER_INELIGIBLE` (`eligible == False`)
   - `LOW_RELIABILITY` (`reliability_pct < min_reliability(tier)`)
   - `EXPIRED_QUOTE` (`valid_until < planning_date`)
   - `OUT_OF_STOCK` (`not in_stock` or `max_available_qty <= 0`)
   - `INSUFFICIENT_STOCK` (`effective_max_qty < effective_moq`)
   - `LATE_ALTERNATIVE` (`lead_days + delay_days > delivery_deadline_days`)
   - `ELIGIBLE_ON_TIME` (passes all checks)
3. **Options & Late Separation (`source_product`):** Builds ranked single-vendor and multi-vendor split options (up to `max_split_suppliers`) for on-time quotes, while keeping `late_options` strictly separate for explicit human opt-in.

---

## Code Walkthrough

```python
from cocytus.loader import load_dataset
from cocytus.need import NeedAgent
from cocytus.sourcing import SourcingAgent

ds = load_dataset("data")
need = NeedAgent(ds).run_product("P06")

src = SourcingAgent(ds).run_product(need)
print(src.status, "on-time:", len(src.on_time_options), "late:", len(src.late_options))

for ev in src.quote_evaluations:
    print(f"{ev.supplier_id}: {ev.eligibility_code} -> {ev.reason}")
```
