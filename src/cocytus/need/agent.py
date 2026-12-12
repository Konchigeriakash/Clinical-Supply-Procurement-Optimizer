"""NeedAgent wrapper over deterministic Need calculations with verification fallback."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from cocytus.audit import (
    DEFAULT_AUDIT_LOG_PATH,
    write_audit_entries_batch,
    write_audit_entry,
)
from cocytus.llm import LLMClient, MockClient
from cocytus.models import Dataset
from cocytus.need.calculations import assess_all_needs, assess_product_need
from cocytus.need.schemas import NeedOverrideInput, NeedReport
from cocytus.need.verify import check_explanation_numbers, verify_need_report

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


class NeedAgent:
    """Agent 1 — Need Agent: determine what is needed, how much, and by when."""

    name: str = "need_agent"

    def __init__(
        self,
        dataset: Dataset,
        llm_client: LLMClient | None = None,
        *,
        max_retries: int = 1,
        days_in_month: float = 30.0,
        audit_log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    ) -> None:
        self.dataset = dataset
        self.llm_client: LLMClient = llm_client if llm_client is not None else MockClient()
        self.max_retries = max_retries
        self.days_in_month = days_in_month
        self.audit_log_path = Path(audit_log_path)

    def system_prompt(self) -> str:
        """System prompt restricting LLM to verified numbers and plain explanation."""
        return (
            "You are the Need Agent for a clinical supply procurement system. "
            "Never change or invent any number not in the deterministic facts. "
            "Return JSON with {'explanation': '<concise text>'}."
        )

    def run_product(
        self,
        product_id: str,
        *,
        override: NeedOverrideInput | None = None,
    ) -> NeedReport:
        """Compute NeedReport for one product, using LLM for explanation with verified fallback."""
        base_report = assess_product_need(
            product_id,
            self.dataset,
            days_in_month=self.days_in_month,
            override=override,
        )
        errors = verify_need_report(
            base_report,
            self.dataset,
            days_in_month=self.days_in_month,
            override=override,
        )
        if errors:
            raise RuntimeError(f"Deterministic NeedReport failed verification: {errors}")

        if getattr(self.llm_client, "is_mock", False):
            self._audit(base_report, retries_used=0, fallback_used=False)
            return base_report

        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "question": "What needs to be purchased, how much, and when must it arrive?",
                        "computed_need": base_report.model_dump(mode="json"),
                    }
                ),
            }
        ]
        system = self.system_prompt()
        retries_used = 0

        for attempt in range(self.max_retries + 1):
            try:
                response = self.llm_client.complete(system, messages, [])
                payload = _extract_json(response.text or "")
            except Exception as exc:
                err_msg = f"Invalid JSON response: {exc}"
                if attempt < self.max_retries:
                    retries_used += 1
                    messages.append({"role": "user", "content": err_msg})
                    continue
                break

            if set(payload.keys()) <= {"explanation"} and isinstance(
                payload.get("explanation"), str
            ):
                candidate = base_report.model_copy(
                    update={"explanation": payload["explanation"].strip()}
                )
                product_name = self.dataset.product_by_id(product_id).name
                num_errors = check_explanation_numbers(
                    candidate.explanation, base_report, product_name=product_name
                )
                if not num_errors and candidate.explanation:
                    self._audit(candidate, retries_used=retries_used, fallback_used=False)
                    return candidate
                err_list = num_errors or ["explanation must not be empty"]
            else:
                try:
                    candidate = NeedReport.model_validate(payload)
                except ValidationError as exc:
                    err_list = [str(exc)]
                else:
                    err_list = verify_need_report(
                        candidate,
                        self.dataset,
                        days_in_month=self.days_in_month,
                        override=override,
                    )
                    if not err_list:
                        final = candidate.model_copy(update={"fallback_used": False})
                        self._audit(final, retries_used=retries_used, fallback_used=False)
                        return final

            if attempt < self.max_retries:
                retries_used += 1
                messages.append(
                    {
                        "role": "user",
                        "content": "Verification failed: " + "; ".join(err_list),
                    }
                )

        fallback_report = base_report.model_copy(update={"fallback_used": True})
        self._audit(fallback_report, retries_used=retries_used, fallback_used=True)
        return fallback_report

    def run_all(
        self,
        *,
        overrides: dict[str, NeedOverrideInput] | None = None,
    ) -> list[NeedReport]:
        """Compute verified NeedReports for every product in the dataset."""
        ovr_map = overrides or {}
        if getattr(self.llm_client, "is_mock", False):
            reports = assess_all_needs(
                self.dataset,
                days_in_month=self.days_in_month,
                overrides=ovr_map,
            )
            write_audit_entries_batch(
                agent_name=self.name,
                reports=list(reports),
                retries_used=0,
                fallback_used=False,
                turns_used=0,
                log_path=self.audit_log_path,
            )
            return reports
        return [self.run_product(pid, override=ovr_map.get(pid)) for pid in self.dataset.product_ids()]

    def _audit(
        self,
        report: NeedReport,
        *,
        retries_used: int,
        fallback_used: bool,
    ) -> None:
        write_audit_entry(
            agent_name=self.name,
            tool_calls=[],
            final_report=report,
            retries_used=retries_used,
            fallback_used=fallback_used,
            turns_used=0 if getattr(self.llm_client, "is_mock", False) else retries_used + 1,
            log_path=self.audit_log_path,
        )
