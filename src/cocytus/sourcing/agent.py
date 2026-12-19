"""SourcingAgent wrapper over deterministic Sourcing engine with paraphrase checking."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from cocytus.audit import (
    DEFAULT_AUDIT_LOG_PATH,
    write_audit_entries_batch,
    write_audit_entry,
)
from cocytus.llm import LLMClient, MockClient
from cocytus.models import Dataset
from cocytus.need.schemas import NeedReport
from cocytus.sourcing.engine import source_all_products, source_product
from cocytus.sourcing.schemas import SourcingResult
from cocytus.sourcing.verify import check_sourcing_numbers, verify_sourcing_result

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


class SourcingAgent:
    """Agent 2 — Sourcing Agent: identify feasible on-time options & separate late alternatives."""

    name: str = "sourcing_agent"

    def __init__(
        self,
        dataset: Dataset,
        llm_client: LLMClient | None = None,
        *,
        max_retries: int = 2,
        audit_log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    ) -> None:
        self.dataset = dataset
        self.llm_client: LLMClient = llm_client if llm_client is not None else MockClient()
        self.max_retries = max_retries
        self.audit_log_path = Path(audit_log_path)

    def system_prompt(self) -> str:
        """System prompt restricting LLM to summarizing structured sourcing options."""
        return (
            "You are the Sourcing Agent for a clinical supply procurement system. "
            "Summarize the feasible options and eligibility results without inventing any numbers. "
            "Return JSON: {\"summary_text\": \"<concise summary>\"}."
        )

    def run_product(self, need: NeedReport) -> SourcingResult:
        """Compute deterministic SourcingResult and optionally paraphrase summary_text via LLM."""
        base = source_product(need, self.dataset)
        errors = verify_sourcing_result(base, need, self.dataset)
        if errors:
            raise RuntimeError(f"Deterministic SourcingResult failed verification: {errors}")

        if getattr(self.llm_client, "is_mock", False) or need.net_need == 0:
            self._audit(base, retries_used=0, fallback_used=False)
            return base

        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "question": "What feasible supplier options and rejections exist for this product?",
                        "sourcing_result": base.model_dump(mode="json"),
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

            summary = payload.get("summary_text")
            if set(payload) == {"summary_text"} and isinstance(summary, str) and summary.strip():
                num_errors = check_sourcing_numbers(summary.strip(), base, self.dataset)
                if not num_errors:
                    paraphrased = base.model_copy(
                        update={"summary_text": summary.strip(), "fallback_used": False}
                    )
                    self._audit(paraphrased, retries_used=retries_used, fallback_used=False)
                    return paraphrased
                err_msg = "; ".join(num_errors)
            else:
                err_msg = "Response JSON must contain a non-empty 'summary_text' string."

            if attempt < self.max_retries:
                retries_used += 1
                messages.append({"role": "user", "content": f"Verification failed: {err_msg}"})

        fallback_res = base.model_copy(update={"fallback_used": True})
        self._audit(fallback_res, retries_used=retries_used, fallback_used=True)
        return fallback_res

    def run_all(self, needs: list[NeedReport]) -> list[SourcingResult]:
        """Compute verified SourcingResults for all products in needs."""
        if getattr(self.llm_client, "is_mock", False):
            results = source_all_products(needs, self.dataset)
            write_audit_entries_batch(
                agent_name=self.name,
                reports=list(results),
                retries_used=0,
                fallback_used=False,
                turns_used=0,
                log_path=self.audit_log_path,
            )
            return results
        return [self.run_product(need) for need in needs]

    def _audit(
        self,
        result: SourcingResult,
        *,
        retries_used: int,
        fallback_used: bool,
    ) -> None:
        write_audit_entry(
            agent_name=self.name,
            tool_calls=[],
            final_report=result,
            retries_used=retries_used,
            fallback_used=fallback_used,
            turns_used=0 if getattr(self.llm_client, "is_mock", False) else retries_used + 1,
            log_path=self.audit_log_path,
        )
