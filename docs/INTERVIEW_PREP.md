# Interview preparation

## 25 likely questions

1. **What does Cocytus solve?** It proposes budget-constrained medicine procurement from local example data, with human review before simulated orders.
2. **Why Python?** Numeric calculations and SciPy integer optimization are available in one stack with a lightweight FastAPI interface.
3. **Why SQLite?** Local embedded storage supports durable transactions without deploying a database service.
4. **What are the five modules?** Need estimation, sourcing, budget optimization, risk review and coordination.
5. **How is demand estimated?** The planner averages recent monthly consumption records and derives daily demand.
6. **What is FEFO?** Simulate using batches with the earliest expiry first, excluding expired quantities and estimating projected waste.
7. **What is safety stock?** Configurable fixed quantity or days-of-cover buffer included in the required quantity.
8. **How is supplier eligibility decided?** Eligibility, reliability thresholds, MOQ, pack size, available quantity and arrival deadline are checked.
9. **Why MILP?** Pack counts are integers and selecting a supplier triggers fixed costs and minimum order constraints.
10. **What variables does the solver use?** Fulfilled units, binary supplier selection and integer pack counts.
11. **How does lexicographic optimization work?** Maximize critical, essential and routine fulfillment in order, then minimize cost and tie-break; lock proven results between stages.
12. **What if a stage times out?** Stop dependent stages, retain a verified feasible incumbent when available and label the outcome honestly.
13. **How do you prove a result is feasible?** Check rounded integer variables against bounds and linear constraints before accepting the incumbent; independently verify budget-plan invariants.
14. **What happens to unmet requirements?** They are surfaced as partial or unmet quantities with deterministic explanations and risk flags.
15. **Why is the LLM optional?** Calculations and decisions are deterministic. The LLM may paraphrase only and cannot override quantities.
16. **What prevents cross-plan overcommit?** A stored monthly policy and SQLite BEGIN IMMEDIATE with cap checking and reservation in a single transaction.
17. **Why distinguish scenario budget from policy cap?** A hypothetical budget may be edited for exploration without granting permission to spend beyond policy.
18. **How does approval work?** Recheck dataset hash and plan status, then atomically write approval, commitments, order index and incoming stock.
19. **What if PDF generation fails?** Approval stays committed in SQLite. The order response can be regenerated from the approved plan.
20. **How do partial receipts work?** Record each actual expiry-dated batch, decrease the outstanding balance and reject any quantity above the remainder.
21. **What happens to receipts in the planner?** Received batches with arrival at or before the planning date are merged into on-hand inventory and considered by FEFO.
22. **How are GET endpoints side-effect free?** Read-only SQLite connections and in-memory order export generation.
23. **How was forecast quality evaluated?** Rolling-origin one-month predictions on observed targets using MAE and WAPE, with explicit gap handling.
24. **What was optimized?** Incoming stock lookup uses a dataset/arrival/PO index after measuring a full scan and temporary sort.
25. **How is the application tested?** Pytest checks deterministic calculations, canonical golden output, API and SQLite invariants, concurrent approval, receipts and mocked solver/LLM failure cases.

## Five hardest questions

1. **Is the model clinically validated?** No. Data and rules support a simulation, not a validated treatment or operational procurement system. Real clinical data, expert review and operational controls are required.
2. **Can the LLM explanation still be misleading?** Yes. Structured decisions cannot be overridden, and numeric checks reduce hallucinations, but text can still be semantically wrong. Canonical values remain the authority.
3. **Does the inventory represent a complete warehouse ledger?** No. Receipts update planning stock, but consumption, disposal and reconciliation are not modeled as durable movements. Legacy receipts without expiry cannot safely become usable stock.
4. **Can a timeout establish optimality?** No. A feasible incumbent may be useful but the full lexicographic optimum is unproven. The stage metadata exposes that limitation.
5. **Is SQLite enough at large scale?** It is appropriate for one local demo. A single writer limits concurrency; multi-tenant workloads and security would need new infrastructure and a separate requirements review.

## Async jobs, caching and copilot

- What makes job submissions idempotent? A unique SQLite idempotency key binds a request to its stored payload and job ID; different payloads with the same key conflict.
- How do you recover after a crash? The single local worker marks interrupted running jobs failed and leaves queued jobs available; retry explicitly.
- How do you invalidate cache entries? Hash CSV content, normalized configuration, code and runtime stock/reservations. Reuse only pending plans.
- Why is the LLM not trusted to optimize? It receives a narrow schema for budget/month, and the deterministic engine and verifier produce the canonical plan.
- What does the offline eval measure? Fixed extraction/rejection cases against a deterministic mock, including adversarial approval and quantity requests. Live-model quality requires a separate evaluation.
