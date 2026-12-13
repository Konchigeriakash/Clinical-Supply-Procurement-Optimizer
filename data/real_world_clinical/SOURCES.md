# Real-World Merged Clinical Supply Dataset (`real_world_clinical`)

This dataset merges **4 authentic public pharmacy & global procurement datasets** into Cocytus's canonical 10-CSV schema without modifying any project functionality or solver rules.

## Source Attribution & Mapping

| Source Dataset | Origin / Citation | Products / Records Extracted | How Mapped to Cocytus |
| :--- | :--- | :--- | :--- |
| **IRPD (2023–2025)** | Mendeley Data (`w6zjtdjk9m/3`) — 627,389 sales & 775,560 stock transactions | `RW01`–`RW19` (19 core clinical medicines & consumables) + Suppliers `Supplier_004`..`Supplier_129` | Real 6-month usage (`2025-07` to `2025-12`), real `BatchNumber` & `ExpiryDate`, real closing `RemainingStock`, real historical price jumps (`quote_history.csv`), IDR converted to INR (`1 INR = 188 IDR`). |
| **UNICEF Antimalarial LTA Price Data (May 2026)** | UNICEF Supply Division (`Antimalarial-Medicines-price-data-May2026.pdf`) | `RW20` (`S1300008` Artesunate 60mg Inj Vial), `RW21` (`S1300063` Artemether+Lumefantrine 20/120mg) | Real May 2026 LTA ceiling USD prices converted to INR (`1 USD = 85 INR`) under supplier `UNICEF_LTA`. |
| **GoMask Pharmacy Inventory & Sales Forecast** | GoMask Sample (`pharmacy-inventory-sales-forecast-sample-10-of-200-rows.xlsx`) | `RW22` (`FLU-24V-009` Influenza Vaccine), `RW23` (`LEV-23Y-007` Levothyroxine 88mcg), `RW24` (`ASP-24A-008` Aspirin 81mg) | Real batch numbers, expiry dates (including `2026-01-15` expiring soon & `2025-10-10` expired FEFO batch), stock levels, and USD unit prices converted to INR. |
| **Kaggle Pharma Sales Data** | Milan Zdravkovic (`milanzdravkovic/pharma-sales-data`, `archive/salesmonthly.csv`) | `RW24` (`ATC N02BA` Aspirin), `RW25` (`ATC N05B` Diazepam), plus WHO ATC cross-links (`M01AB`, `M01AE`, `N02BE`, `R03`, `R06`) | Real 6-month WHO ATC dispensing volume curves mapped directly into `usage_history.csv`. |

## Reproducing the Dataset

Run from the repository root:

```powershell
python scripts/build_real_world_dataset.py
```

## Verified Baseline Optimization (`Rs 82,000` Monthly Budget)

- **Critical Tier Coverage:** `100.0%` (`0` HIGH risks)
- **Essential Tier Coverage:** `100.0%`
- **Routine Tier Coverage:** `30.5%` (with `RW19 Allopurinol 100mg` isolated as `LATE_ONLY` for human-in-the-loop review)
- **Budget Utilization:** `Rs 81,996.70 / Rs 82,000.00`
