<p align="center">
  <img src="assets/hero-banner.svg" alt="Cocytus Procurement Optimization Banner" width="100%" />
</p>

<h1 align="center">Cocytus</h1>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-0f766e?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/Solver-HiGHS%205--Stage%20MILP-0284c7?style=for-the-badge" alt="HiGHS 5-Stage MILP" />
  <img src="https://img.shields.io/badge/UI-3--Step%20Plain--English-14b8a6?style=for-the-badge" alt="3-Step Plain-English UI" />
  <img src="https://img.shields.io/badge/Orders-SIMULATED%2C%20NOT%20SENT-d97706?style=for-the-badge" alt="Simulated Orders Only" />
  <img src="https://img.shields.io/badge/Database-SQLite%20ACID-334155?style=for-the-badge&logo=sqlite&logoColor=white" alt="SQLite" />
</p>

> **Cocytus** is a deterministic, human-gated clinical procurement system that forecasts medicine requirements with **FEFO batch simulation**, optimizes global vendor allocation using a **5-stage lexicographic MILP (`scipy.optimize.milp`)**, surfaces only actionable decisions in a **3-step plain-English Web UI**, and closes the loop with **simulated POs and delivery receiving**.

---

## Animated System Architecture

<p align="center">
  <img src="assets/workflow-animated.svg" alt="Animated 5-Agent and 3-Step Workflow" width="100%" />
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

## Live Budget vs. Fulfillment Behavior (Verified on `data/`)

<p align="center">
  <img src="assets/budget-fulfillment-graph.svg" alt="Animated Budget vs Fulfillment Graph" width="100%" />
</p>

```mermaid
xychart-beta
    title "Spend (INR Thousands) and Critical Coverage Across Budget Caps"
    x-axis ["Rs 10k", "Rs 100k", "Rs 180k (Default)", "Rs 1000k (Uncapped)"]
    y-axis "Coverage % / Spend (k INR)" 0 --> 280
    bar [19.29, 84.26, 100.0, 100.0]
    line [9.97, 99.98, 179.99, 267.57]
```

> **Reading the Graph:** At `Rs 180,000` (default `data/config.csv`), the MILP spends `Rs 179,988.00` to reach **100.0% Critical** and **54.1% Essential** coverage with **0 HIGH** risks. Even with an uncapped `Rs 1,000,000` budget, total on-time spend stops at `Rs 267,570.50` (`80.0%` Routine) because `P06` has no on-time vendor and stays isolated until explicitly approved by a human.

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

## Quick Start

### Windows (One-Click Launcher)
Double-click **`start.bat`** (automatically verifies Python 3.11+, creates `.venv` and installs dependencies if needed, and opens `http://127.0.0.1:8000/`).

### Manual Launch & CLI

```powershell
# Launch Web UI & API Server
.venv\Scripts\python.exe -m cocytus.api --host 127.0.0.1 --port 8000 --open

# CLI Workflow
cocytus run --data-dir data --budget 180000 --month 2026-12 --user "Dr. Sharma"
cocytus show <PLAN_ID> --product P01
cocytus approve <PLAN_ID> --user "Dr. Sharma" --note "Approved for Dec cycle"
cocytus orders <PLAN_ID> --out-dir runtime/orders --user "Dr. Sharma"
cocytus llm-check
```

---

## Project Layout & Operational Dataset

```text
.
├── assets/                   # Animated SVG banner, workflow diagram & fulfillment graph
├── data/                     # 10 operational CSVs (20 products, 8 suppliers, 80 quotes)
├── frontend/                 # 3-step vanilla JS UI (strict CSP, zero innerHTML, zero browser math)
├── src/cocytus/
│   ├── need/                 # Agent 1: SMA demand, FEFO simulation, safety stock & deadlines
│   ├── sourcing/             # Agent 2: Eligibility filters, pack/MOQ rounding, split & late options
│   ├── budget/               # Agent 3: 5-stage sparse HiGHS MILP optimizer & verifier
│   ├── risk/                 # Agent 4: Read-only 10-rule risk auditor & verifier
│   ├── coordinator/          # Agent 5: Unified SupplyPlan assembly & cross-agent invariants
│   ├── presentation.py       # Server-computed UI ratios & plain-English decision cards
│   ├── services.py           # Plan lifecycle, superseding edits, atomic approval & receiving
│   ├── db.py                 # SQLite ACID persistence (plans, audit, orders, ledger, deliveries)
│   ├── orders.py             # Zero-network SIMULATED CSV & ReportLab PDF PO generator
│   ├── api.py                # FastAPI REST endpoints + strict CSP static server
│   └── cli.py                # `cocytus` CLI
├── pyproject.toml            # Package definition & dependencies
└── start.bat                 # Windows bootstrap & server launcher
```
