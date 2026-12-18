# Cocytus — Technical Architecture

Details of the five-stage MILP, plan lifecycle, human approval, and risk rules. See the [project overview](../README.md) for installation and the [agent walkthrough](../walkthrough/) for implementation details.

## Animated System Architecture

<p align="center">
  <img src="../assets/workflow-animated.svg" alt="Animated 5-Agent and 3-Step Workflow" width="100%" />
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

## Plan Lifecycle & Safety State Machine

Editing a plan atomically marks the previous version `superseded` so stale versions can never be double-approved alongside newer edits:

```mermaid
stateDiagram-v2
    [*] --> pending_approval: "Build Plan (POST /api/run)"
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

## Atomic Approval, Rollback & Closed-Loop Receiving

```mermaid
sequenceDiagram
    actor Officer as Procurement Officer
    participant UI as 3-Step Web UI
    participant API as FastAPI + Services
    participant DB as SQLite (runtime/cocytus.db)
    participant PO as Order Tool (Zero-Network)

    Officer->>UI: Click "Approve & Create Order Slips"
    UI->>API: POST /api/plan/{plan_id}/approve
    API->>API: Verify SHA-256 dataset hash (409 StaleDataError if changed)
    API->>DB: BEGIN IMMEDIATE claim_plan_for_approval()
    API->>PO: Generate CSV & ReportLab PDF ("SIMULATED, NOT SENT")
    alt PO generation succeeds
        API->>DB: Commit monthly_ledger, committed_plans & dataset-scoped incoming_po_stock
        API-->>UI: 200 OK (status = approved + CSV/PDF links)
    else Any failure during PO generation
        API->>DB: Restore prior status + rollback commitment & order rows
        API-->>UI: Error + audit log ("approve_failed")
    end

    Officer->>UI: Boxes arrive -> Click "Mark Arrived"
    UI->>API: POST /api/deliveries/receive
    API->>DB: Move row from incoming_po_stock -> received_deliveries (on_time flag)
    API-->>UI: 200 OK (Updated Incoming & Received Logs)
```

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
