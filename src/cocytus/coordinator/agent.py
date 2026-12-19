"""Agent 5 — Coordinator Agent orchestrating Need -> Sourcing -> Budget (MILP) -> Risk."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from cocytus.audit import DEFAULT_AUDIT_LOG_PATH, write_audit_entry
from cocytus.budget import BudgetAgent
from cocytus.coordinator.build import assemble_supply_plan
from cocytus.coordinator.plan import SupplyPlan
from cocytus.coordinator.verify import check_executive_summary_numbers, verify_plan
from cocytus.llm import LLMClient, MockClient
from cocytus.loader import DEFAULT_DATA_DIR, load_dataset
from cocytus.need import NeedAgent, NeedOverrideInput
from cocytus.risk import RiskReviewerAgent
from cocytus.sourcing import SourcingAgent

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _extract_json(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    match = _JSON_BLOCK_RE.search(text)
    if match:
        text = match.group(1).strip()
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object from LLM")
    return parsed


class Coordinator:
    """Agent 5 — Coordinator Agent: orchestrate workflow, consolidate plan & explanations."""

    name: str = "coordinator"

    def __init__(
        self,
        *,
        data_dir: str | Path = DEFAULT_DATA_DIR,
        llm_client: LLMClient | None = None,
        max_retries: int = 2,
        audit_log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.llm_client: LLMClient = llm_client if llm_client is not None else MockClient()
        self.max_retries = max_retries
        self.audit_log_path = Path(audit_log_path)

    def run(
        self,
        *,
        budget_inr: float | None = None,
        procurement_month: str | None = None,
        already_committed_inr: float = 0.0,
        need_overrides: list[NeedOverrideInput] | None = None,
        approved_late_suppliers: dict[str, list[str]] | None = None,
    ) -> SupplyPlan:
        """Execute Need -> Sourcing -> Budget (MILP) -> Risk and return verified SupplyPlan."""
        dataset = load_dataset(self.data_dir)
        config_updates: dict[str, Any] = {}
        if procurement_month is not None and procurement_month.strip():
            config_updates["procurement_month"] = procurement_month.strip()
        if budget_inr is not None:
            config_updates["monthly_budget_inr"] = float(budget_inr)
        if config_updates:
            dataset = dataset.model_copy(
                update={"config": dataset.config.model_copy(update=config_updates)}
            )

        ovr_list = list(need_overrides or [])
        ovr_map = {o.product_id: o for o in ovr_list}
        late_map_lists = {k: list(v) for k, v in (approved_late_suppliers or {}).items() if v}
        late_map_sets = {k: set(v) for k, v in late_map_lists.items()}

        needs = NeedAgent(
            dataset,
            llm_client=self.llm_client,
            audit_log_path=self.audit_log_path,
        ).run_all(overrides=ovr_map)

        sourcing = SourcingAgent(
            dataset,
            llm_client=self.llm_client,
            audit_log_path=self.audit_log_path,
        ).run_all(needs)

        budget_plan = BudgetAgent(
            dataset,
            audit_log_path=self.audit_log_path,
        ).run(
            needs,
            sourcing,
            budget_inr=budget_inr,
            already_committed_inr=already_committed_inr,
            approved_late_suppliers=late_map_sets,
        )

        risk_report = RiskReviewerAgent(
            dataset,
            llm_client=self.llm_client,
            audit_log_path=self.audit_log_path,
        ).run(budget_plan, needs, sourcing)

        any_agent_fallback = (
            any(n.fallback_used for n in needs)
            or any(s.fallback_used for s in sourcing)
            or budget_plan.fallback_used
            or risk_report.fallback_used
        )
        base_plan = assemble_supply_plan(
            dataset=dataset,
            dataset_dir=self.data_dir,
            needs=needs,
            sourcing=sourcing,
            budget_plan=budget_plan,
            risk_report=risk_report,
            need_overrides=ovr_list,
            approved_late_suppliers=late_map_lists,
            fallback_used=any_agent_fallback,
        )

        final_plan = self._maybe_paraphrase_summary(base_plan, dataset)
        errors = verify_plan(final_plan, dataset)
        if errors:
            final_plan = base_plan.model_copy(update={"fallback_used": True})
            rem_errors = verify_plan(final_plan, dataset)
            if rem_errors:
                raise RuntimeError(f"SupplyPlan failed deterministic verification: {rem_errors}")

        write_audit_entry(
            agent_name=self.name,
            action="plan_built",
            tool_calls=[],
            final_report=final_plan,
            retries_used=0,
            fallback_used=final_plan.fallback_used,
            turns_used=0,
            plan_id=final_plan.plan_id,
            details={
                "procurement_month": final_plan.procurement_month,
                "dataset_hash": final_plan.dataset_hash,
                "total_spent_inr": final_plan.budget_plan.total_spent_inr,
                "flag_count": len(final_plan.risk_report.flags),
            },
            log_path=self.audit_log_path,
        )
        return final_plan

    def _maybe_paraphrase_summary(self, plan: SupplyPlan, dataset) -> SupplyPlan:
        if getattr(self.llm_client, "is_mock", False):
            return plan

        system = (
            "Paraphrase the executive_summary for a clinical procurement plan in <=150 words. "
            "Use ONLY numbers present in the plan. Return JSON: {\"executive_summary\": \"...\"}."
        )
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "executive_summary": plan.executive_summary,
                        "monthly_budget_inr": plan.budget_plan.monthly_budget_inr,
                        "total_spent_inr": plan.budget_plan.total_spent_inr,
                        "remaining_budget_inr": plan.budget_plan.remaining_budget_inr,
                        "flag_count": len(plan.risk_report.flags),
                    }
                ),
            }
        ]
        for attempt in range(self.max_retries + 1):
            try:
                resp = self.llm_client.complete(system, messages, [])
                payload = _extract_json(resp.text or "")
                text = payload.get("executive_summary")
                if set(payload) == {"executive_summary"} and isinstance(text, str) and text.strip():
                    errs = check_executive_summary_numbers(text.strip(), plan, dataset)
                    if not errs:
                        return plan.model_copy(update={"executive_summary": text.strip()})
                    err_msg = "; ".join(errs)
                else:
                    err_msg = "Missing non-empty executive_summary string."
            except Exception as exc:
                err_msg = str(exc)
            if attempt < self.max_retries:
                messages.append({"role": "user", "content": f"Retry: {err_msg}"})

        return plan.model_copy(update={"fallback_used": True})
