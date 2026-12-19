# Cocytus — Technical Architecture

Details of the five-stage MILP, plan lifecycle, human approval, and risk rules. See the [project overview](../README.md) for installation and the [module walkthrough](../walkthrough/) for implementation details.

## Animated System Architecture

<p align="center">
  <img src="../assets/workflow-animated.svg" alt="Animated five-module and three-step workflow" width="100%" />
</p>

---

## 3-Step Plain-English User Workflow

Instead of forcing clinic staff through 20 rows of raw supply-chain jargon, the UI routes routine items to an **Everything Else is Handled** summary and surfaces only items requiring human judgment:

```mermaid
flowchart LR
    S1["Step 1: Overview and Start (Pick month, budget, and supply list)"] --> Opt["Optional: Adjust Item Amounts"]
    S1 --> S2["Step 2: Needs Your Decision (Auto-handled summary + Decision Cards)"]
    Opt --> S2
    S2 -->|"1-Click Fix: Accept Late / Edit Qty / Recalc Budget"| S2
    S2 -->|"Inspect Full 20-Item List (Quotes and Math)"| S2
    S2 --> S3["Step 3: Orders and Receiving (Sign-off, CSV/PDF POs, Mark Arrived)"]
    S3 -.->|"Logs on-time arrival and clears incoming stock"| S1
```

| Step | Screen | What the User Sees |
| :---: | :--- | :--- |
| **1** | **Overview & Start** | Supply list picker, monthly budget vs. already committed spend, shelf readiness counts, saved plans, and an optional **Adjust Item Amounts** drawer. |
| **2** | **Needs Your Decision** | Coverage KPIs (`Life-Saving`, `Essential`, `Routine`), **Everything Else is Handled** banner, plain-English **Decision Cards** with 1-click actions, budget bar, and collapsible **Full 20-Item List**. |
| **3** | **Orders & Receiving** | Final sign-off / rejection, downloadable `SIMULATED, NOT SENT` CSV & PDF order slips, **Incoming Deliveries (`Mark Arrived`)**, and **Received Delivery Log**. |

---

## Recorded Budget vs. Fulfillment Experiment

<p align="center">
  <img src="../assets/budget-fulfillment-graph.svg" alt="Animated Budget vs Fulfillment Graph" width="100%" />
</p>

```mermaid
xychart-beta
    title "Spend (INR Thousands) and Critical Coverage Across Budget Caps"
    x-axis ["Rs 10k", "Rs 100k", "Rs 180k (Default)", "Rs 1000k (Uncapped)"]
    y-axis "Coverage % / Spend (k INR)" 0 --> 280
    bar [19.29, 84.26, 100.0, 100.0]
    line [9.97, 99.98, 179.99, 267.57]
```

> **Previously recorded example on the default dataset:** At `Rs 180,000` (default `data/config.csv`), the MILP spends `Rs 179,988.00` to reach **100.0% Critical** and **54.1% Essential** coverage with **0 HIGH** risks. Even with an uncapped `Rs 1,000,000` budget, total on-time spend stops at `Rs 267,570.50` (`80.0%` Routine) because `P06` has no on-time vendor and stays isolated until explicitly approved by a human.

---

## 5-Stage Lexicographic MILP Engine

Every decision variable (`f_p` fulfilled units, `y_{p,s}` binary vendor selection, `k_{p,s}` integer packs) is solved globally using sparse `scipy.sparse.csc_matrix` constraints in HiGHS:

```mermaid
flowchart TD
    In["Eligible On-Time Quotes + Approved Late Quotes"] --> C1["Constraints: Budget Cap, Pack Multiples, MOQ, Vendor Stock Caps, Anti-Overbuy"]
    C1 --> St1["Stage 1: Maximize Critical Tier Fulfillment %"]
    St1 -->|"Lock achieved Critical %"| St2["Stage 2: Maximize Essential Tier Fulfillment %"]
    St2 -->|"Lock achieved Essential %"| St3["Stage 3: Maximize Routine Tier Fulfillment %"]
    St3 -->|"Lock achieved Routine %"| St4["Stage 4: Minimize Total Cost (Unit Price * Packs + Fixed Fees)"]
    St4 -->|"Lock minimum spend (+0.0001)"| St5["Stage 5: Tie-Break (Higher Reliability > Faster Arrival > Supplier ID)"]
    St5 --> Out["Verified BudgetPlan + Supplier Selection/Rejection Reasons"]
```

---

## Persistent solve jobs and scenario cache

```mermaid
stateDiagram-v2
    [*] --> queued: POST /api/run returns 202
    queued --> running: SQLite worker claims job
    running --> done: Verified plan or valid cache hit
    running --> timed_out: Solve deadline exceeded
    running --> failed: Solver error or worker restart
    done --> [*]
    timed_out --> [*]
    failed --> [*]
```

The SQLite worker atomically claims jobs and stores the verified pending plan with the completed job. A unique idempotency key binds submissions to their payload. Scenario comparison queues independent budget caps. Cache keys hash the dataset, effective budget and normalized settings, source code and runtime stock/reservations. Only pending plans are reusable.

The opt-in copilot submits validated budget/month proposals to the same worker. It receives no raw dataset text. Explanations are stored separately from canonical results, and the existing explicit human approval endpoint controls commitment. See [copilot design](COPILOT_DESIGN.md).

## Plan Lifecycle & Safety State Machine

Editing a plan atomically marks the previous version `superseded` so stale versions can never be double-approved alongside newer edits:

```mermaid
stateDiagram-v2
    [*] --> pending_approval: "Verified async job completes"
    pending_approval --> edited: "Apply Edit -> New Version (Parent -> superseded)"
    edited --> edited: "Further Edits -> New Version (Parent -> superseded)"
    pending_approval --> superseded: "Superseded by Edited v(N+1)"
    edited --> superseded: "Superseded by Edited v(N+1)"
    pending_approval --> approved: "Human Sign-Off (SHA-256 Fresh + Lock)"
    edited --> approved: "Human Sign-Off (SHA-256 Fresh + Lock)"
    pending_approval --> rejected: "Human Reject (Reason Required)"
    edited --> rejected: "Human Reject (Reason Required)"
    approved --> [*]
    rejected --> [*]
    superseded --> [*]
```

---

## Atomic approval and receipt stock loop

```mermaid
sequenceDiagram
    actor Officer
    participant API as FastAPI + services
    participant DB as SQLite
    participant Export as Simulated exports
    Officer->>API: Approve plan
    API->>API: Verify dataset hash and solver status
    API->>DB: BEGIN IMMEDIATE
    API->>DB: Check stored monthly cap and reserve budget
    API->>DB: Commit approved plan, orders, incoming stock and audit
    API->>Export: Materialize regenerable PDF and CSV
    Officer->>API: Record quantity, arrival and expiry
    API->>DB: Atomically append batch receipt and reduce remaining quantity
    API-->>Officer: Receipt and outstanding balance
```

Unsuccessful reservations leave the plan unapproved. Artifact failure after commit does not release the reservation. Received stock is expiry-aware and planning-date scoped. See [design decisions](DESIGN_DECISIONS.md).

---
 
## Risk Rules & Plain-English Decision Badges

| Risk Code | Plain-English UI Badge | Severity | Trigger |
| :--- | :--- | :---: | :--- |
| `CRITICAL_UNMET` | **Life-Saving Item Short** | `HIGH` | Critical item `UNMET` or `PARTIAL` (`shortfall > 0`) |
| `UNMET_NON_CRITICAL` | **Item Short** | `MEDIUM` / `LOW` | Essential (`MEDIUM`) or routine (`LOW`) budget shortfall |
| `DELIVERY_RISK` | **Arrives Late** | `HIGH` / `MEDIUM` | Only late suppliers meet stock/reliability rules (`LATE_ONLY`) |
| `MISSING_QUOTATIONS` | **No Vendor Available** | `HIGH` / `MEDIUM` | Zero viable quotations across all suppliers |
| `APPROVED_LATE_DELIVERY` | **Late Delivery Approved** | `HIGH` / `MEDIUM` | User explicitly opted in to a late alternative |
| `SINGLE_SUPPLIER_DEPENDENCY` | **Only 1 Vendor** | `MEDIUM` | Only 1 eligible on-time vendor available |
| `LOW_BUFFER` | **Tight Arrival (0-Day Cushion)** | `MEDIUM` | Arrival margin before `need_by_date` < `low_buffer_days` |
| `QUOTE_JUMP` | **Price Went Up** | `HIGH` / `MEDIUM` | Price jump > `quote_jump_threshold_pct`% (`HIGH` if > 2x) |
| `EXPIRY_WASTE` | **Expiring Stock** | `MEDIUM` / `LOW` | Expired stock, FEFO projected waste, expiring batch, or overbuy |
| `MANUAL_OVERRIDE` | **Custom Amount Set** | `LOW` | Staff modified quantity, deadline, or priority |

---
