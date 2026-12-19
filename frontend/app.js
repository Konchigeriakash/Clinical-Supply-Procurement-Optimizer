"use strict";

const state = {
  datasets: [],
  datasetDir: "data",
  datasetHash: "",
  procurementMonth: "2026-12",
  allocatedBudget: 180000,
  committedBudget: 0,
  availableBudget: 180000,
  needsPreview: [],
  needOverrides: {}, // product_id -> { product_id, net_need, delivery_deadline_days, tier, note }
  approvedLate: {}, // product_id -> [supplier_id]
  plan: null,
  presentation: null,
  showFullTable: false,
  inspectedProductId: null,
};

const PLAIN_STATUS_LABELS = {
  pending_approval: "Waiting for Sign-Off",
  edited: "Updated — Ready to Sign Off",
  approved: "Approved & Orders Created",
  rejected: "Rejected",
  superseded: "Replaced by Newer Version",
  FUNDED: "Ready to Order",
  PARTIAL: "Partial Order",
  UNMET: "Not Ordered",
  NO_ORDER_NEEDED: "Stock is Full",
  ELIGIBLE_ON_TIME: "On Time",
  LATE_ALTERNATIVE: "Arrives Late",
  SUPPLIER_INELIGIBLE: "Not Trusted",
  LOW_RELIABILITY: "Low Trust Score",
  EXPIRED_QUOTE: "Expired Price",
  OUT_OF_STOCK: "Out of Stock",
  INSUFFICIENT_STOCK: "Too Little Stock",
};

function $(id) {
  return document.getElementById(id);
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function plainLabel(code) {
  return PLAIN_STATUS_LABELS[code] || String(code || "");
}

function fmtInr(val) {
  if (val === null || val === undefined || val === "") return "-";
  const num = Number(val);
  if (!Number.isFinite(num)) return "-";
  return "Rs " + num.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function fmtNum(val) {
  if (val === null || val === undefined || val === "") return "-";
  const num = Number(val);
  if (!Number.isFinite(num)) return "-";
  return num.toLocaleString("en-IN", { maximumFractionDigits: 2 });
}

function fmtPct(val) {
  if (val === null || val === undefined || val === "") return "-";
  const num = Number(val);
  if (!Number.isFinite(num)) return "-";
  return num.toFixed(1) + "%";
}

function showLoading(flag, msg) {
  const banner = $("loading-banner");
  if (!banner) return;
  banner.textContent = msg || "Working on your request…";
  banner.hidden = !flag;
}

function showError(msg) {
  const banner = $("error-banner");
  if (!banner) return;
  if (!msg) {
    banner.hidden = true;
    banner.textContent = "";
    return;
  }
  banner.textContent = String(msg);
  banner.hidden = false;
}

async function apiJson(url, opts) {
  const res = await fetch(url, opts);
  let data = null;
  try {
    data = await res.json();
  } catch (_err) {
    data = null;
  }
  if (!res.ok) {
    const detail = data && data.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : res.statusText;
    throw new Error(detail || "Request failed");
  }
  return data;
}

function switchPage(pageName) {
  document.querySelectorAll(".page").forEach((sec) => {
    sec.classList.toggle("is-active", sec.id === "page-" + pageName);
  });
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("is-active", btn.getAttribute("data-page") === pageName);
  });
}

function badgeClassForStatus(status) {
  if (status === "FUNDED" || status === "approved" || status === "ELIGIBLE_ON_TIME" || status === "SELECTED") {
    return "badge badge-ok";
  }
  if (status === "PARTIAL" || status === "edited" || status === "LATE_ALTERNATIVE" || status === "MEDIUM") {
    return "badge badge-warn";
  }
  if (
    status === "UNMET" ||
    status === "rejected" ||
    status === "HIGH" ||
    status === "REJECTED" ||
    status === "OUT_OF_STOCK" ||
    status === "SUPPLIER_INELIGIBLE" ||
    status === "LOW_RELIABILITY" ||
    status === "EXPIRED_QUOTE" ||
    status === "INSUFFICIENT_STOCK"
  ) {
    return "badge badge-err";
  }
  if (status === "NO_ORDER_NEEDED" || status === "pending_approval" || status === "LOW") {
    return "badge badge-info";
  }
  return "badge badge-neutral";
}

function updateHeaderStatus() {
  const statusPill = $("plan-status-pill");
  const verPill = $("plan-version-pill");
  if (!state.plan) {
    statusPill.className = "badge badge-neutral";
    statusPill.textContent = "No active plan";
    verPill.textContent = "v-";
    return;
  }
  statusPill.className = badgeClassForStatus(state.plan.status);
  statusPill.textContent = plainLabel(state.plan.status);
  verPill.textContent = "v" + String(state.plan.version);
}

/* ---------------- STEP 1: OVERVIEW & START ---------------- */

async function refreshSavedPlansSelect() {
  try {
    const plansData = await apiJson("/api/plans");
    const planSel = $("saved-plans-select");
    if (!planSel) return;
    const prevValue = planSel.value;
    planSel.replaceChildren();
    const plans = plansData.plans || [];
    if (plans.length === 0) {
      planSel.appendChild(el("option", "", "No saved plans yet"));
      return;
    }
    plans.forEach((p) => {
      const label = p.procurement_month + " | v" + p.version + " | " + plainLabel(p.status) + " | " + fmtInr(p.total_spent_inr);
      const opt = el("option", "", label);
      opt.value = p.plan_id;
      planSel.appendChild(opt);
    });
    if (state.plan && plans.some((p) => p.plan_id === state.plan.plan_id)) {
      planSel.value = state.plan.plan_id;
    } else if (prevValue && plans.some((p) => p.plan_id === prevValue)) {
      planSel.value = prevValue;
    }
  } catch (err) {
    showError(err.message);
  }
}

async function loadDatasetsAndPlans() {
  try {
    const [dsData] = await Promise.all([
      apiJson("/api/datasets"),
      refreshSavedPlansSelect(),
    ]);
    state.datasets = dsData.datasets || [];
    const dsSelect = $("setup-dataset");
    dsSelect.replaceChildren();
    state.datasets.forEach((d) => {
      const opt = el("option", "", d.name + " (" + d.product_count + " items, " + d.quote_count + " quotes)");
      opt.value = d.path;
      dsSelect.appendChild(opt);
    });
    if (state.datasets.length > 0) {
      state.datasetDir = state.datasets[0].path;
      dsSelect.value = state.datasetDir;
    }
    await validateCurrentDataset();
  } catch (err) {
    showError(err.message);
  }
}

async function validateCurrentDataset() {
  showError("");
  const dsDir = $("setup-dataset").value || state.datasetDir;
  const month = $("setup-month").value || "";
  const qs = new URLSearchParams({ dataset_dir: dsDir });
  if (month) qs.set("month", month);

  showLoading(true, "Checking supply files and monthly budget…");
  try {
    const info = await apiJson("/api/dataset/validate?" + qs.toString());
    const config = await apiJson("/api/config?" + qs.toString());
    $("copilot-panel").hidden = !config.copilot_enabled;
    state.datasetDir = info.dataset_dir;
    state.datasetHash = info.dataset_hash;
    state.procurementMonth = info.procurement_month;
    state.allocatedBudget = info.allocated_budget_inr;
    state.committedBudget = info.committed_budget_inr;
    state.availableBudget = info.available_budget_inr;

    $("setup-month").value = info.procurement_month;
    if (!$("setup-budget").dataset.userEdited) {
      $("setup-budget").value = String(info.allocated_budget_inr);
    }

    $("val-products").textContent = String(info.product_count);
    $("val-suppliers").textContent = String(info.supplier_count) + " (" + String(info.eligible_supplier_count) + ")";
    $("val-quotes").textContent = String(info.quote_count);
    $("val-usage").textContent = String(info.usage_row_count);
    $("val-batches").textContent = String(info.batch_count);
    $("val-transit").textContent = String(info.in_transit_count);
    $("val-planning-date").textContent = info.planning_date;
    $("val-hash").textContent = (info.dataset_hash || "").slice(0, 12) + "…";

    $("setup-allocated").textContent = fmtInr($("setup-budget").value || info.allocated_budget_inr);
    $("setup-committed").textContent = fmtInr(info.committed_budget_inr);
    $("setup-available").textContent = fmtInr(info.available_budget_inr);
    $("setup-status").textContent = "All supply files look good and ready.";
    await loadDeliveries();
  } catch (err) {
    showError(err.message);
  } finally {
    showLoading(false);
  }
}

async function openPreRunAdjustPanel() {
  showError("");
  const card = $("adjust-items-card");
  if (!card.hidden && state.needsPreview.length > 0) {
    card.hidden = true;
    return;
  }
  const budgetVal = Number($("setup-budget").value);
  const monthVal = $("setup-month").value;
  if (!Number.isFinite(budgetVal) || budgetVal < 0) {
    showError("Please enter a valid non-negative monthly budget.");
    return;
  }

  showLoading(true, "Checking shelf stock, expiry dates, and recent clinic usage…");
  try {
    const data = await apiJson("/api/needs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        dataset_dir: state.datasetDir,
        procurement_month: monthVal,
        budget_inr: budgetVal,
        need_overrides: Object.values(state.needOverrides),
      }),
    });
    state.needsPreview = data.needs || [];
    state.allocatedBudget = data.allocated_budget_inr;
    state.committedBudget = data.committed_budget_inr;
    state.availableBudget = data.available_budget_inr;
    state.procurementMonth = data.procurement_month;
    renderAdjustItemsTable();
    card.hidden = false;
  } catch (err) {
    showError(err.message);
  } finally {
    showLoading(false);
  }
}

function renderAdjustItemsTable() {
  const tbody = $("requirements-tbody");
  tbody.replaceChildren();
  const needs = state.needsPreview || [];

  $("need-total-products").textContent = String(needs.length);
  $("need-order-count").textContent = String(needs.filter((n) => n.net_need > 0).length);
  $("need-override-count").textContent = String(Object.keys(state.needOverrides).length);
  $("need-avail-budget").textContent = fmtInr(state.availableBudget);

  needs.forEach((n) => {
    const tr = el("tr");
    tr.appendChild(el("td", "", n.product_id));

    const tdName = el("td");
    tdName.appendChild(el("strong", "", n.product_name));
    const traceBtn = el("button", "trace-toggle", "How we calculated this");
    traceBtn.type = "button";
    const traceBox = el("div", "trace-box");
    traceBox.hidden = true;
    (n.calculation_trace || []).forEach((line) => {
      traceBox.appendChild(el("div", "", line));
    });
    traceBtn.addEventListener("click", () => {
      traceBox.hidden = !traceBox.hidden;
    });
    tdName.appendChild(el("br"));
    tdName.appendChild(traceBtn);
    tdName.appendChild(traceBox);
    tr.appendChild(tdName);

    const tdTier = el("td");
    const tierSel = el("select", "select-compact");
    ["critical", "essential", "routine"].forEach((t) => {
      const o = el("option", "", t);
      o.value = t;
      tierSel.appendChild(o);
    });
    const ovr = state.needOverrides[n.product_id];
    tierSel.value = ovr && ovr.tier ? ovr.tier : n.tier;
    tierSel.addEventListener("change", () => {
      recordNeedOverride(n, { tier: tierSel.value });
    });
    tdTier.appendChild(tierSel);
    tr.appendChild(tdTier);

    tr.appendChild(el("td", "num", fmtNum(n.forecasted_monthly_consumption)));
    tr.appendChild(el("td", "num", fmtNum(n.usable_stock)));
    tr.appendChild(el("td", "num", fmtNum(n.in_transit_qty)));
    tr.appendChild(el("td", "num", fmtNum(n.safety_stock_qty)));
    tr.appendChild(el("td", "num", fmtNum(n.calculated_net_need)));

    const tdQty = el("td", "num");
    const qtyInput = el("input", "input-compact");
    qtyInput.type = "number";
    qtyInput.min = "1";
    qtyInput.max = String(item.qty);
    qtyInput.step = "1";
    qtyInput.value = String(ovr && ovr.net_need !== null && ovr.net_need !== undefined ? ovr.net_need : n.net_need);
    qtyInput.addEventListener("change", () => {
      const parsed = Math.max(0, Math.floor(Number(qtyInput.value) || 0));
      qtyInput.value = String(parsed);
      recordNeedOverride(n, { net_need: parsed });
    });
    tdQty.appendChild(qtyInput);
    tr.appendChild(tdQty);

    const tdDl = el("td", "num");
    const dlInput = el("input", "input-compact");
    dlInput.type = "number";
    dlInput.min = "0";
    dlInput.step = "1";
    dlInput.value = String(ovr && ovr.delivery_deadline_days !== null && ovr.delivery_deadline_days !== undefined ? ovr.delivery_deadline_days : n.delivery_deadline_days);
    dlInput.addEventListener("change", () => {
      const parsed = Math.max(0, Math.floor(Number(dlInput.value) || 0));
      dlInput.value = String(parsed);
      recordNeedOverride(n, { delivery_deadline_days: parsed });
    });
    tdDl.appendChild(dlInput);
    tr.appendChild(tdDl);

    const tdFlags = el("td");
    if ((n.flags || []).length === 0) {
      tdFlags.appendChild(el("span", "muted", "-"));
    } else {
      (n.flags || []).forEach((f) => {
        tdFlags.appendChild(el("span", "badge badge-info", f.replace(/_/g, " ")));
        tdFlags.appendChild(document.createTextNode(" "));
      });
    }
    tr.appendChild(tdFlags);
    tbody.appendChild(tr);
  });
}

function recordNeedOverride(needRow, patch) {
  const existing = state.needOverrides[needRow.product_id] || {
    product_id: needRow.product_id,
    net_need: null,
    delivery_deadline_days: null,
    tier: null,
    note: "Adjusted by clinic staff",
  };
  const next = Object.assign({}, existing, patch);
  const unchanged =
    (next.net_need === null || next.net_need === needRow.calculated_net_need) &&
    (next.delivery_deadline_days === null || next.delivery_deadline_days === needRow.calculated_deadline_days) &&
    (next.tier === null || next.tier === needRow.tier);
  if (unchanged) {
    delete state.needOverrides[needRow.product_id];
  } else {
    state.needOverrides[needRow.product_id] = next;
  }
  $("need-override-count").textContent = String(Object.keys(state.needOverrides).length);
}

let pendingSolveAttempt = null;

async function waitForSolve(jobId) {
  while (true) {
    const job = await apiJson(`/api/jobs/${jobId}`);
    if (job.status === "done") return apiJson(`/api/plan/${job.plan_id}`);
    if (["failed", "timed_out"].includes(job.status)) {
      const error = new Error(job.error || `Solve ${job.status}`);
      error.terminal = true;
      throw error;
    }
    showLoading(true, job.status === "queued" ? "Solve queued…" : "Calculating and verifying procurement plan…");
    await new Promise((resolve) => setTimeout(resolve, 750));
  }
}

async function runCopilot() {
  const status = $("copilot-result");
  $("btn-copilot").disabled = true;
  status.textContent = "Validating scenario…";
  try {
    const response = await apiJson("/api/copilot", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text: $("copilot-request").value, dataset_dir: state.datasetDir, user: $("setup-planner").value || "Coordinator"})});
    const result = await waitForSolve(response.job_id);
    const job = await apiJson("/api/jobs/" + response.job_id);
    status.textContent = fmtInr(response.proposal.budget_inr) + " · " + response.proposal.procurement_month + " · " + (job.explanation || "Ready for review.");
    setActivePlan(result.plan, result.presentation);
    await refreshSavedPlansSelect();
    // Keep the proposal and explanation visible until the coordinator opens decisions.
  } catch (error) {
    status.textContent = error.message;
  } finally {
    $("btn-copilot").disabled = false;
    showLoading(false);
  }
}

async function compareScenarios() {
  const output = $("scenario-results");
  const budgets = $("scenario-budgets").value.split(",").map((value) => Number(value.trim()));
  output.replaceChildren();
  if (budgets.length < 2 || budgets.length > 8 || budgets.some((value) => !Number.isFinite(value) || value < 0)) {
    output.textContent = "Enter two to eight valid budget caps.";
    return;
  }
  $("btn-compare-scenarios").disabled = true;
  try {
    const response = await apiJson("/api/scenarios", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({dataset_dir: state.datasetDir, procurement_month: $("setup-month").value || state.procurementMonth, budgets})});
    const table = el("table", "");
    const header = el("tr", "");
    for (const label of ["Budget", "Spend", "Critical", "Essential", "Routine", "Risks", "Objectives"]) header.append(el("th", "", label));
    table.append(header);
    output.append(table);
    for (const [index, job] of response.jobs.entries()) {
      const row = el("tr", "");
      row.append(el("td", "", fmtInr(budgets[index])));
      const status = el("td", "", "Queued");
      status.colSpan = 6;
      row.append(status);
      table.append(row);
      try {
        const result = await waitForSolve(job.job_id);
        const plan = result.plan;
        const budget = plan.budget_plan;
        const opt = budget.optimization;
        status.remove();
        row.append(el("td", "", fmtInr(budget.total_spent_inr)));
        for (const tier of ["critical", "essential", "routine"]) {
          const pct = opt[tier + "_fulfilled_pct"];
          const cell = el("td", "", pct.toFixed(1) + "%");
          const bar = el("progress", "");
          bar.max = 100;
          bar.value = pct;
          cell.append(bar);
          row.append(cell);
        }
        row.append(el("td", "", String((plan.risk_report.flags || []).length)));
        row.append(el("td", "", opt.stage_results.map((stage) => stage.objective ?? "—").join(" / ")));
      } catch (error) {
        status.textContent = error.message;
      }
    }
    await refreshSavedPlansSelect();
  } catch (error) {
    output.textContent = error.message;
  } finally {
    $("btn-compare-scenarios").disabled = false;
    showLoading(false);
  }
}

async function buildOrderPlan() {
  showError("");
  const budgetVal = Number($("setup-budget").value);
  const monthVal = $("setup-month").value || state.procurementMonth;
  const userVal = ($("setup-planner").value || "Coordinator").trim();
  if (!Number.isFinite(budgetVal) || budgetVal < 0) {
    showError("Please enter a valid non-negative monthly budget.");
    return;
  }

  const payload = JSON.stringify({ dataset_dir: state.datasetDir, procurement_month: monthVal, budget_inr: budgetVal,
    need_overrides: Object.values(state.needOverrides), approved_late_suppliers: state.approvedLate, user: userVal });
  if (pendingSolveAttempt?.payload !== payload) pendingSolveAttempt = { payload, key: crypto.randomUUID() };
  showLoading(true, "Queuing procurement solve…");
  try {
    const job = await apiJson("/api/run", { method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": pendingSolveAttempt.key }, body: payload });
    const data = await waitForSolve(job.job_id);
    pendingSolveAttempt = null;
    setActivePlan(data.plan, data.presentation);
    await refreshSavedPlansSelect();
    switchPage("decisions");
  } catch (err) {
    if (err.terminal) pendingSolveAttempt = null;
    showError(err.message);
  } finally {
    showLoading(false);
  }
}

/* ---------------- ACTIVE PLAN RENDERING ---------------- */

function setActivePlan(plan, presentation) {
  state.plan = plan;
  state.presentation = presentation || null;
  state.needsPreview = plan.needs || [];
  state.approvedLate = plan.approved_late_suppliers || {};
  const ovrMap = {};
  (plan.need_overrides || []).forEach((o) => {
    if (o && o.product_id) {
      ovrMap[o.product_id] = o;
    }
  });
  state.needOverrides = ovrMap;
  if (plan.procurement_month) {
    state.procurementMonth = plan.procurement_month;
  }
  if (plan.budget_plan) {
    state.allocatedBudget = plan.budget_plan.allocated_budget_inr;
    state.committedBudget = plan.budget_plan.already_committed_inr;
    state.availableBudget = plan.budget_plan.monthly_budget_inr;
  }
  updateHeaderStatus();
  renderAdjustItemsTable();
  renderDecisionsPage();
  renderOrdersPage();
}

/* ---------------- STEP 2: NEEDS YOUR DECISION ---------------- */

function renderDecisionsPage() {
  const plan = state.plan;
  if (!plan) {
    $("decisions-empty").hidden = false;
    $("decisions-content").hidden = true;
    return;
  }
  $("decisions-empty").hidden = true;
  $("decisions-content").hidden = false;

  const bp = plan.budget_plan;
  const opt = bp.optimization || {};
  const pres = state.presentation || {};
  const autoInfo = pres.auto_handled || {};
  let decisionCards = Array.isArray(pres.decision_cards) ? pres.decision_cards : null;

  if (decisionCards === null) {
    // Defensive fallback if talking to an older backend response without decision_cards
    const flags = (plan.risk_report && plan.risk_report.flags) || [];
    const byPid = {};
    flags.forEach((f) => {
      if (!byPid[f.product_id]) {
        byPid[f.product_id] = {
          product_id: f.product_id,
          product_name: f.product_name || f.product_id,
          unit: "unit",
          tier: "essential",
          status: "UNMET",
          plain_status: "Needs Review",
          severity: f.severity || "MEDIUM",
          headline: f.title || (f.product_id + " — " + f.code),
          why: f.message || "",
          action_tip: f.recommended_action || "",
          net_need: 0,
          shortfall: 0,
          late_options: [],
          badges: [{ label: f.code, severity: f.severity || "MEDIUM" }],
        };
      }
    });
    decisionCards = Object.values(byPid);
  }

  $("dec-crit").textContent = fmtPct(opt.critical_fulfilled_pct);
  $("dec-ess").textContent = fmtPct(opt.essential_fulfilled_pct);
  $("dec-rout").textContent = fmtPct(opt.routine_fulfilled_pct);
  $("dec-spent").textContent = fmtInr(bp.total_spent_inr);
  $("dec-remaining").textContent = fmtInr(bp.remaining_budget_inr);

  $("auto-handled-count").textContent = String(autoInfo.auto_handled_count !== undefined ? autoInfo.auto_handled_count : 0);
  $("auto-handled-text").textContent =
    String(autoInfo.ready_to_order_count || 0) +
    " item(s) ready to order on time (" +
    fmtInr(autoInfo.ready_to_order_spend_inr || 0) +
    "), plus " +
    String(autoInfo.stock_full_count || 0) +
    " item(s) with enough shelf stock.";

  $("dec-exec-summary").textContent = plan.executive_summary || "";
  $("decision-cards-count").textContent = String(decisionCards.length);

  const canEdit = plan.status === "pending_approval" || plan.status === "edited";
  $("sum-recalc-budget").value = String(bp.allocated_budget_inr);
  $("sum-recalc-budget").disabled = !canEdit;
  $("btn-recalc-budget").disabled = !canEdit;

  const cardsWrap = $("decision-cards-list");
  cardsWrap.replaceChildren();
  if (decisionCards.length === 0) {
    cardsWrap.appendChild(
      el("p", "muted", "Great news — every item is covered on time with zero warnings. You can head straight to Sign-Off.")
    );
  } else {
    decisionCards.forEach((cardData) => {
      const sevClass =
        cardData.severity === "HIGH"
          ? "decision-high"
          : cardData.severity === "MEDIUM"
            ? "decision-medium"
            : "decision-low";
      const card = el("div", "decision-card " + sevClass);

      const head = el("div", "decision-card-head");
      head.appendChild(el("strong", "", cardData.headline));
      const badgesWrap = el("div", "decision-badges");
      badgesWrap.appendChild(el("span", badgeClassForStatus(cardData.status), cardData.plain_status));
      (cardData.badges || []).forEach((b) => {
        badgesWrap.appendChild(el("span", badgeClassForStatus(b.severity), b.label));
      });
      head.appendChild(badgesWrap);
      card.appendChild(head);

      card.appendChild(el("p", "decision-why", "Why: " + cardData.why));
      if (cardData.action_tip) {
        card.appendChild(el("p", "decision-tip", "Suggestion: " + cardData.action_tip));
      }

      if (canEdit) {
        const actions = el("div", "decision-actions");
        let hasAction = false;

        // 1-click late-delivery options
        (cardData.late_options || []).slice(0, 2).forEach((lateOpt) => {
          hasAction = true;
          const btnLabel = lateOpt.is_approved
            ? "Cancel Late Delivery (" + lateOpt.supplier_name + ")"
            : "Accept " + String(lateOpt.days_late) + "-Day Late Delivery (" + lateOpt.supplier_name + ", " + fmtInr(lateOpt.total_cost_inr) + ")";
          const btn = el("button", "btn btn-sm " + (lateOpt.is_approved ? "btn-danger" : "btn-secondary"), btnLabel);
          btn.type = "button";
          btn.addEventListener("click", () => {
            applyPlanEdits(
              [{ kind: "approve_late_delivery", product_id: cardData.product_id, supplier_id: lateOpt.supplier_id, approve: !lateOpt.is_approved }],
              (lateOpt.is_approved ? "Removing" : "Accepting") + " late delivery option…"
            );
          });
          actions.appendChild(btn);
        });

        // Quick qty adjustment for any item with shortfall
        if (cardData.shortfall > 0) {
          hasAction = true;
          const qtyLabel = el("span", "muted", "Change needed amount:");
          const qtyInput = el("input", "input-compact");
          qtyInput.type = "number";
          qtyInput.min = "0";
          qtyInput.step = "1";
          qtyInput.value = String(cardData.net_need);
          qtyInput.setAttribute("aria-label", "Change needed amount for " + cardData.product_name);
          const qtyBtn = el("button", "btn btn-sm btn-secondary", "Apply Amount");
          qtyBtn.type = "button";
          qtyBtn.addEventListener("click", () => {
            const parsed = Math.max(0, Math.floor(Number(qtyInput.value) || 0));
            applyPlanEdits(
              [{ kind: "need_override", product_id: cardData.product_id, net_need: parsed, note: "Adjusted in Decision view" }],
              "Updating needed amount and recalculating…"
            );
          });
          actions.appendChild(qtyLabel);
          actions.appendChild(qtyInput);
          actions.appendChild(qtyBtn);
        }

        // Inspect details link
        const inspectBtn = el("button", "btn btn-sm btn-secondary", "See Vendor Quotes & Math");
        inspectBtn.type = "button";
        inspectBtn.addEventListener("click", () => {
          state.showFullTable = true;
          state.inspectedProductId = cardData.product_id;
          renderFullTableAndInspector();
          $("vendor-inspector-panel").scrollIntoView({ behavior: "smooth", block: "nearest" });
        });
        actions.appendChild(inspectBtn);

        if (hasAction || actions.childElementCount > 0) {
          card.appendChild(actions);
        }
      }
      cardsWrap.appendChild(card);
    });
  }

  renderFullTableAndInspector();
}

function renderFullTableAndInspector() {
  const plan = state.plan;
  const fullCard = $("full-table-card");
  const toggleBtn = $("btn-toggle-full-table");
  if (!plan) {
    fullCard.hidden = true;
    return;
  }
  fullCard.hidden = !state.showFullTable;
  toggleBtn.textContent = state.showFullTable ? "Hide Full 20-Item List" : "Show Full 20-Item List";

  if (!state.showFullTable) return;

  const tbody = $("full-items-tbody");
  tbody.replaceChildren();
  (plan.lines || []).forEach((ln) => {
    const tr = el("tr");
    tr.appendChild(el("td", "", ln.product_id));
    tr.appendChild(el("td", "", ln.product_name));
    tr.appendChild(el("td", "", ln.tier));

    const tdSt = el("td");
    tdSt.appendChild(el("span", badgeClassForStatus(ln.status), plainLabel(ln.status)));
    tr.appendChild(tdSt);

    tr.appendChild(el("td", "num", fmtNum(ln.net_need)));
    tr.appendChild(el("td", "num", fmtNum(ln.funded_qty)));
    tr.appendChild(el("td", "num", fmtNum(ln.shortfall)));

    const supsText = (ln.allocations || []).length > 0
      ? ln.allocations.map((a) => (a.supplier_name || a.supplier_id) + " (" + String(a.qty) + ")").join(" + ")
      : "-";
    tr.appendChild(el("td", "", supsText));
    tr.appendChild(el("td", "", ln.arrival_date || "-"));
    tr.appendChild(el("td", "num", fmtInr(ln.cost_inr)));

    const tdBtn = el("td");
    const btn = el("button", "btn btn-sm btn-secondary", "Inspect Vendors & Math");
    btn.type = "button";
    btn.addEventListener("click", () => {
      state.inspectedProductId = ln.product_id;
      renderVendorInspector();
    });
    tdBtn.appendChild(btn);
    tr.appendChild(tdBtn);
    tbody.appendChild(tr);
  });

  renderVendorInspector();
}

function renderVendorInspector() {
  const panel = $("vendor-inspector-panel");
  const plan = state.plan;
  if (!plan || !state.inspectedProductId) {
    panel.hidden = true;
    return;
  }
  const src = (plan.sourcing || []).find((s) => s.product_id === state.inspectedProductId);
  const need = (plan.needs || []).find((n) => n.product_id === state.inspectedProductId);
  const line = (plan.lines || []).find((ln) => ln.product_id === state.inspectedProductId);
  if (!src || !need || !line) {
    panel.hidden = true;
    return;
  }

  panel.hidden = false;
  $("inspector-title").textContent = line.product_id + " — " + line.product_name + " (" + line.tier + ")";
  $("inspector-summary").textContent = line.explanation || src.summary_text || "";

  const qBody = $("inspector-quotes-tbody");
  qBody.replaceChildren();
  const decBySup = {};
  (line.supplier_decisions || []).forEach((d) => {
    decBySup[d.supplier_id] = d;
  });

  if ((src.quote_evaluations || []).length === 0) {
    const tr = el("tr");
    const td = el("td", "muted", "No supplier quotes found for this item.");
    td.colSpan = 7;
    tr.appendChild(td);
    qBody.appendChild(tr);
  } else {
    src.quote_evaluations.forEach((ev) => {
      const dec = decBySup[ev.supplier_id];
      const tr = el("tr");
      tr.appendChild(el("td", "", ev.supplier_name || ev.supplier_id));
      const tdRes = el("td");
      const badgeStatus = dec && dec.status === "SELECTED" ? "SELECTED" : ev.eligibility_code;
      const badgeText = dec && dec.status === "SELECTED" ? "Chosen" : plainLabel(ev.eligibility_code);
      tdRes.appendChild(el("span", badgeClassForStatus(badgeStatus), badgeText));
      tr.appendChild(tdRes);
      tr.appendChild(el("td", "num", fmtInr(ev.unit_price_inr)));
      tr.appendChild(el("td", "num", fmtInr(ev.additional_cost_inr)));
      tr.appendChild(el("td", "num", fmtNum(ev.effective_moq)));
      tr.appendChild(el("td", "num", String(ev.total_days) + "d (" + ev.arrival_date + ")"));
      tr.appendChild(el("td", "", dec ? dec.reason : ev.reason));
      qBody.appendChild(tr);
    });
  }

  const traceBox = $("inspector-trace-box");
  traceBox.replaceChildren();
  (need.calculation_trace || []).forEach((step) => {
    traceBox.appendChild(el("div", "", step));
  });
}

async function applyPlanEdits(edits, loadingMsg) {
  if (!state.plan) return;
  showError("");
  const userVal = ($("setup-planner").value || "Coordinator").trim();
  showLoading(true, loadingMsg || "Updating plan…");
  try {
    const data = await apiJson("/api/plan/" + encodeURIComponent(state.plan.plan_id) + "/override", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user: userVal, edits: edits }),
    });
    setActivePlan(data.plan, data.presentation);
    await refreshSavedPlansSelect();
  } catch (err) {
    showError(err.message);
  } finally {
    showLoading(false);
  }
}

async function recalculateBudgetOnDecisions() {
  if (!state.plan) return;
  const newBudget = Number($("sum-recalc-budget").value);
  if (!Number.isFinite(newBudget) || newBudget < 0) {
    showError("Please enter a valid non-negative budget.");
    return;
  }
  await applyPlanEdits(
    [{ kind: "budget_change", budget_inr: newBudget }],
    "Recalculating orders with your updated budget…"
  );
}

/* ---------------- STEP 3: ORDERS & RECEIVING ---------------- */

function renderOrdersPage() {
  const plan = state.plan;
  const approveBtn = $("btn-approve-plan");
  const rejectBtn = $("btn-reject-plan");

  if (!plan) {
    $("app-plan-id").textContent = "-";
    $("app-plan-status").textContent = "-";
    $("app-plan-month").textContent = "-";
    approveBtn.disabled = true;
    rejectBtn.disabled = true;
    $("approval-status-msg").textContent = "Create or open a plan first.";
    $("current-orders-tbody").replaceChildren();
    return;
  }

  $("app-plan-id").textContent = plan.plan_id;
  $("app-plan-status").textContent = plainLabel(plan.status) + " (v" + String(plan.version) + ")";
  $("app-plan-month").textContent = plan.procurement_month;

  const canDecide = plan.status === "pending_approval" || plan.status === "edited";
  approveBtn.disabled = !canDecide;
  rejectBtn.disabled = !canDecide;

  if (plan.status === "approved") {
    $("approval-status-msg").textContent =
      "Approved by " + (plan.approved_by || "user") + ". Order slips created below.";
    loadPlanOrders(plan.plan_id);
  } else if (plan.status === "rejected") {
    $("approval-status-msg").textContent =
      "Rejected by " + (plan.rejected_by || "user") + ": " + (plan.rejection_reason || "");
    $("current-orders-tbody").replaceChildren();
  } else if (plan.status === "superseded") {
    $("approval-status-msg").textContent =
      "This older version was replaced by a newer edited plan and can no longer be approved.";
    $("current-orders-tbody").replaceChildren();
  } else {
    $("approval-status-msg").textContent = "Ready for your final sign-off.";
    $("current-orders-tbody").replaceChildren();
  }
}

async function approveActivePlan() {
  if (!state.plan) return;
  const user = ($("app-user").value || "").trim();
  const note = ($("app-note").value || "").trim();
  if (!user) {
    showError("Please enter your name before approving.");
    return;
  }
  showError("");
  showLoading(true, "Approving plan and creating simulated order slips…");
  try {
    const data = await apiJson("/api/plan/" + encodeURIComponent(state.plan.plan_id) + "/approve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user: user, note: note }),
    });
    setActivePlan(data.plan, data.presentation);
    await refreshSavedPlansSelect();
    await loadOrderHistory();
    await validateCurrentDataset();
  } catch (err) {
    showError(err.message);
  } finally {
    showLoading(false);
  }
}

async function rejectActivePlan() {
  if (!state.plan) return;
  const user = ($("app-user").value || "").trim();
  const reason = ($("rej-reason").value || "").trim();
  if (!user || !reason) {
    showError("Please enter both your name and a reason for rejecting.");
    return;
  }
  showError("");
  showLoading(true, "Recording plan rejection…");
  try {
    const data = await apiJson("/api/plan/" + encodeURIComponent(state.plan.plan_id) + "/reject", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user: user, reason: reason }),
    });
    setActivePlan(data.plan, data.presentation);
    await refreshSavedPlansSelect();
  } catch (err) {
    showError(err.message);
  } finally {
    showLoading(false);
  }
}

async function loadPlanOrders(planId) {
  try {
    const data = await apiJson("/api/plan/" + encodeURIComponent(planId) + "/orders");
    const tbody = $("current-orders-tbody");
    tbody.replaceChildren();
    (data.orders || []).forEach((po) => {
      const tr = el("tr");
      tr.appendChild(el("td", "", po.po_number));
      tr.appendChild(el("td", "", po.supplier_id));
      tr.appendChild(el("td", "num", fmtInr(po.total_inr)));

      const tdLinks = el("td", "actions");
      const aCsv = el("a", "btn btn-sm btn-secondary", "CSV");
      aCsv.href = po.csv_url;
      aCsv.setAttribute("download", po.po_number + ".csv");
      const aPdf = el("a", "btn btn-sm btn-secondary", "PDF");
      aPdf.href = po.pdf_url;
      aPdf.setAttribute("download", po.po_number + ".pdf");
      tdLinks.appendChild(aCsv);
      tdLinks.appendChild(aPdf);
      tr.appendChild(tdLinks);
      tbody.appendChild(tr);
    });
  } catch (err) {
    showError(err.message);
  }
}

async function loadDeliveries() {
  try {
    const qs = state.datasetDir ? "?" + new URLSearchParams({ dataset_dir: state.datasetDir }).toString() : "";
    const data = await apiJson("/api/deliveries" + qs);
    renderIncomingDeliveries(data.incoming || []);
    renderReceivedDeliveries(data.received || []);
  } catch (err) {
    showError(err.message);
  }
}

function renderIncomingDeliveries(incoming) {
  const tbody = $("incoming-deliveries-tbody");
  tbody.replaceChildren();
  if (incoming.length === 0) {
    const tr = el("tr");
    const td = el("td", "muted", "No pending shipments waiting to arrive.");
    td.colSpan = 6;
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }

  incoming.forEach((item) => {
    const tr = el("tr");
    tr.appendChild(el("td", "", item.po_number));
    tr.appendChild(el("td", "", (item.product_name || item.product_id) + " (" + item.product_id + ")"));
    tr.appendChild(el("td", "", item.supplier_id));
    tr.appendChild(el("td", "num", fmtNum(item.qty)));
    tr.appendChild(el("td", "", item.arrival_date));

    const tdAction = el("td");
    const openBtn = el("button", "btn btn-sm btn-secondary", "Mark Arrived");
    openBtn.type = "button";

    const formBox = el("div", "inline-receive-box");
    formBox.hidden = true;
    const dateInput = el("input");
    dateInput.type = "date";
    dateInput.value = item.arrival_date;
    dateInput.setAttribute("aria-label", "Actual arrival date");
    const qtyInput = el("input", "input-compact");
    qtyInput.type = "number";
    qtyInput.min = "0";
    qtyInput.step = "1";
    qtyInput.value = String(item.qty);
    qtyInput.setAttribute("aria-label", "Quantity received");
    const expiryInput = el("input");
    expiryInput.type = "date";
    expiryInput.setAttribute("aria-label", "Batch expiry date");
    const expiryLabel = el("label", "", "Expiry date");
    expiryLabel.appendChild(expiryInput);
    const confirmBtn = el("button", "btn btn-sm btn-primary", "Confirm");
    confirmBtn.type = "button";
    const cancelBtn = el("button", "btn btn-sm btn-secondary", "Cancel");
    cancelBtn.type = "button";

    openBtn.addEventListener("click", () => {
      openBtn.hidden = true;
      formBox.hidden = false;
    });
    cancelBtn.addEventListener("click", () => {
      formBox.hidden = true;
      openBtn.hidden = false;
    });
    confirmBtn.addEventListener("click", async () => {
      const userVal = ($("app-user").value || $("setup-planner").value || "Coordinator").trim();
      if (!userVal) {
        showError("Please enter your name before logging a delivery.");
        return;
      }
      const receivedQty = Number(qtyInput.value);
      if (!Number.isInteger(receivedQty) || receivedQty <= 0 || receivedQty > Number(item.qty)) {
        showError("Enter a positive whole quantity within the outstanding balance.");
        return;
      }
      if (!expiryInput.value || expiryInput.value < dateInput.value) {
        showError("Enter the actual batch expiry date, on or after arrival.");
        return;
      }
      const actualDate = dateInput.value;
      if (!actualDate) {
        showError("Please choose the arrival date.");
        return;
      }
      showError("");
      showLoading(true, "Logging delivery receipt…");
      try {
        await apiJson("/api/deliveries/receive", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            plan_id: item.plan_id,
            product_id: item.product_id,
            supplier_id: item.supplier_id,
            received_qty: receivedQty,
            actual_arrival_date: actualDate,
            expiry_date: expiryInput.value,
            user: userVal,
          }),
        });
        await loadDeliveries();
      } catch (err) {
        showError(err.message);
      } finally {
        showLoading(false);
      }
    });

    formBox.appendChild(dateInput);
    formBox.appendChild(qtyInput);
    formBox.appendChild(expiryLabel);
    formBox.appendChild(confirmBtn);
    formBox.appendChild(cancelBtn);
    tdAction.appendChild(openBtn);
    tdAction.appendChild(formBox);
    tr.appendChild(tdAction);
    tbody.appendChild(tr);
  });
}

function renderReceivedDeliveries(received) {
  const tbody = $("received-deliveries-tbody");
  tbody.replaceChildren();
  if (received.length === 0) {
    const tr = el("tr");
    const td = el("td", "muted", "No deliveries marked arrived yet.");
    td.colSpan = 5;
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }
  received.forEach((row) => {
    const tr = el("tr");
    tr.appendChild(el("td", "", row.po_number));
    tr.appendChild(el("td", "", row.product_name || row.product_id));
    tr.appendChild(el("td", "", row.supplier_id));
    tr.appendChild(el("td", "num", fmtNum(row.received_qty)));
    const tdSt = el("td");
    tdSt.appendChild(
      el(
        "span",
        row.on_time ? "badge badge-ok" : "badge badge-warn",
        (row.on_time ? "On Time" : "Arrived Late") + " (" + row.actual_arrival_date + ")"
      )
    );
    tr.appendChild(tdSt);
    tbody.appendChild(tr);
  });
}

async function loadOrderHistory() {
  try {
    const data = await apiJson("/api/orders");
    const tbody = $("history-orders-tbody");
    tbody.replaceChildren();
    const orders = data.orders || [];
    if (orders.length === 0) {
      const tr = el("tr");
      const td = el("td", "muted", "No order slips created yet.");
      td.colSpan = 5;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    orders.forEach((po) => {
      const tr = el("tr");
      tr.appendChild(el("td", "", po.po_number));
      tr.appendChild(el("td", "", po.supplier_id));
      tr.appendChild(el("td", "num", fmtInr(po.total_inr)));
      tr.appendChild(el("td", "", String(po.created_at || "").slice(0, 10)));
      const tdLinks = el("td", "actions");
      const aCsv = el("a", "btn btn-sm btn-secondary", "CSV");
      aCsv.href = po.csv_url;
      const aPdf = el("a", "btn btn-sm btn-secondary", "PDF");
      aPdf.href = po.pdf_url;
      tdLinks.appendChild(aCsv);
      tdLinks.appendChild(aPdf);
      tr.appendChild(tdLinks);
      tbody.appendChild(tr);
    });
  } catch (err) {
    showError(err.message);
  }
}

async function loadSavedPlanById() {
  const planId = $("saved-plans-select").value;
  if (!planId || planId === "No saved plans yet") return;
  showError("");
  showLoading(true, "Opening saved plan…");
  try {
    const data = await apiJson("/api/plan/" + encodeURIComponent(planId));
    setActivePlan(data.plan, data.presentation);
    switchPage("decisions");
  } catch (err) {
    showError(err.message);
  } finally {
    showLoading(false);
  }
}

function wireEvents() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      switchPage(btn.getAttribute("data-page"));
    });
  });

  $("setup-budget").addEventListener("input", () => {
    $("setup-budget").dataset.userEdited = "true";
    $("setup-allocated").textContent = fmtInr($("setup-budget").value);
  });
  $("setup-dataset").addEventListener("change", () => {
    state.needOverrides = {};
    state.approvedLate = {};
    state.needsPreview = [];
    $("adjust-items-card").hidden = true;
    delete $("setup-budget").dataset.userEdited;
    validateCurrentDataset();
  });
  $("setup-month").addEventListener("change", () => {
    state.needOverrides = {};
    state.approvedLate = {};
    validateCurrentDataset();
  });

  $("btn-validate-dataset").addEventListener("click", validateCurrentDataset);
  $("btn-toggle-adjust").addEventListener("click", openPreRunAdjustPanel);
  $("btn-find-needs").addEventListener("click", buildOrderPlan);
  $("btn-run-from-adjust").addEventListener("click", buildOrderPlan);
  $("btn-copilot").addEventListener("click", runCopilot);
  $("btn-compare-scenarios").addEventListener("click", compareScenarios);
  $("btn-load-saved-plan").addEventListener("click", loadSavedPlanById);

  $("btn-reset-need-overrides").addEventListener("click", () => {
    state.needOverrides = {};
    renderAdjustItemsTable();
  });

  $("btn-toggle-full-table").addEventListener("click", () => {
    state.showFullTable = !state.showFullTable;
    renderFullTableAndInspector();
  });
  $("btn-close-inspector").addEventListener("click", () => {
    state.inspectedProductId = null;
    renderVendorInspector();
  });

  $("btn-recalc-budget").addEventListener("click", recalculateBudgetOnDecisions);
  $("btn-goto-orders").addEventListener("click", () => switchPage("orders"));
  $("btn-goto-orders-bottom").addEventListener("click", () => switchPage("orders"));

  $("btn-approve-plan").addEventListener("click", approveActivePlan);
  $("btn-reject-plan").addEventListener("click", rejectActivePlan);
  $("btn-refresh-deliveries").addEventListener("click", loadDeliveries);
  $("btn-refresh-history").addEventListener("click", loadOrderHistory);
}

document.addEventListener("DOMContentLoaded", async () => {
  wireEvents();
  await loadDatasetsAndPlans();
  await loadOrderHistory();
});
