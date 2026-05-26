from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from agentops_assessment.agent.fake_llm import FakeLLM
from agentops_assessment.agent.state import ExecutionContext


@dataclass(frozen=True)
class PlanStep:
    id: str
    tool_name: str
    description: str
    input_template: dict[str, Any] = field(default_factory=dict)


class Planner:
    def __init__(self, llm: FakeLLM | None = None) -> None:
        self.llm = llm or FakeLLM()

    def create_plan(
        self,
        prompt: str,
        context: ExecutionContext | dict[str, Any] | None = None,
    ) -> list[PlanStep]:
        """为业务请求创建多步骤工具计划。

        TODO(candidate/P0): 推断 SKU 和业务意图，选择必要工具，并返回一个
        确定性的计划。计划应覆盖 ERP、BI、知识库、必要的供应商风险
        和可能的 OA 审批步骤，不能写死单个用户、SKU 或样例 prompt。
        """
        llm_output = self.llm.complete(prompt)
        sku = self._extract_sku(prompt)
        requires_approval = self._requires_approval(prompt)
        plan = [
            PlanStep(
                id="fetch_inventory",
                tool_name="erp.get_inventory",
                description="读取 ERP 库存数据。",
                input_template={"sku": sku},
            ),
            PlanStep(
                id="fetch_sales",
                tool_name="bi.get_sales",
                description="读取 BI 销售与预测数据。",
                input_template={"sku": sku},
            ),
            PlanStep(
                id="search_knowledge",
                tool_name="knowledge.search",
                description="检索库存与审批规则知识库。",
                input_template={
                    "query": prompt,
                    "user_permissions": self._context_permissions(context),
                    "top_k": 3,
                },
            ),
            PlanStep(
                id="fetch_supplier_risk",
                tool_name="supplier.get_risk",
                description="查询供应商风险。",
                input_template={"supplier_id": "{supplier_id}"},
            ),
        ]
        if requires_approval:
            plan.append(
                PlanStep(
                    id="create_approval_draft",
                    tool_name="oa.create_approval_draft",
                    description="按规则创建补货审批草稿。",
                    input_template={
                        "sku": sku,
                        "approval_type": "inventory_replenishment",
                        "reason": prompt,
                        "required": requires_approval,
                        "llm_usage": llm_output,
                    },
                )
            )
        return plan

    def _extract_sku(self, prompt: str) -> str:
        match = re.search(r"\bSKU-[A-Za-z0-9_-]+\b", prompt, re.IGNORECASE)
        if not match:
            raise ValueError("未能从任务中识别 SKU。")
        return match.group(0).upper()

    def _requires_approval(self, prompt: str) -> bool:
        normalized = prompt.lower()
        approval_signals = ("审批", "草稿", "补货建议", "replenishment", "approval")
        analysis_only_signals = ("只分析", "仅分析", "不要创建", "不创建", "analysis only")
        if any(signal in prompt for signal in analysis_only_signals):
            return False
        return any(signal in normalized or signal in prompt for signal in approval_signals)

    def _context_permissions(
        self,
        context: ExecutionContext | dict[str, Any] | None,
    ) -> list[str]:
        if isinstance(context, ExecutionContext):
            return list(context.user_permissions)
        if isinstance(context, dict):
            permissions = context.get("user_permissions", [])
            return list(permissions)
        return []
