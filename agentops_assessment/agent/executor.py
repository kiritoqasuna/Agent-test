from __future__ import annotations

from pathlib import Path
from typing import Any

from agentops_assessment.agent.planner import PlanStep
from agentops_assessment.agent.state import ExecutionContext
from agentops_assessment.agent.state import InMemoryRunStateStore, RunState, StepState
from agentops_assessment.agent.tools import ToolRegistry
from agentops_assessment.backend import database


class Executor:
    def __init__(
        self,
        registry: ToolRegistry,
        state_store: InMemoryRunStateStore | None = None,
    ) -> None:
        self.registry = registry
        self.state_store = state_store or InMemoryRunStateStore()

    def execute(
        self,
        context: ExecutionContext,
        plan: list[PlanStep],
    ) -> RunState:
        """执行计划并持久化步骤状态。

        TODO(candidate/P0): 实现可恢复的多步骤执行、工具入参渲染、
        步骤事件持久化、错误处理和最终业务结果汇总。
        """
        state = RunState(
            run_id=context.run_id,
            status="running",
            steps=[
                StepState(
                    step_id=step.id,
                    tool_name=step.tool_name,
                    status="pending",
                )
                for step in plan
            ],
        )
        self.state_store.save(state)
        runtime_data: dict[str, Any] = {
            "sku": None,
            "inventory": None,
            "sales": None,
            "knowledge": None,
            "supplier_risk": None,
            "approval": None,
        }

        try:
            for step_state, step in zip(state.steps, plan, strict=True):
                args = self._render_args(step, context, runtime_data)
                if step.tool_name == "oa.create_approval_draft":
                    authorization = self._authorize_oa_step(context, args)
                    if authorization is not None:
                        step_state.status = "skipped"
                        step_state.output = authorization
                        self._insert_event(
                            context.db_path,
                            context.run_id,
                            step.tool_name,
                            authorization,
                            event_type="tool.skipped",
                        )
                        self._insert_audit_log(
                            context,
                            action="approval.draft.create",
                            resource=args.get("sku", context.task_id),
                            payload={"missing_permissions": ["oa:approval:write"]},
                            decision="deny",
                        )
                        self.state_store.save(state)
                        continue
                try:
                    result = self.registry.call(step.tool_name, args)
                except Exception as exc:
                    step_state.status = "failed"
                    step_state.error = str(exc)
                    state.status = "failed"
                    state.error = f"{step.tool_name} failed: {exc}"
                    self._insert_event(
                        context.db_path,
                        context.run_id,
                        step.tool_name,
                        {
                            "step_id": step.id,
                            "status": "failed",
                            "input": self._event_input(step.tool_name, args),
                            "error": str(exc),
                        },
                    )
                    self.state_store.save(state)
                    return state

                if not result:
                    step_state.status = "failed"
                    step_state.error = f"{step.tool_name} returned empty result"
                    state.status = "failed"
                    state.error = step_state.error
                    self._insert_event(
                        context.db_path,
                        context.run_id,
                        step.tool_name,
                        {
                            "step_id": step.id,
                            "status": "failed",
                            "input": self._event_input(step.tool_name, args),
                            "error": step_state.error,
                        },
                    )
                    self.state_store.save(state)
                    return state

                step_state.status = "completed"
                step_state.output = result
                self._update_runtime_data(step.tool_name, result, runtime_data)
                self._insert_event(
                    context.db_path,
                    context.run_id,
                    step.tool_name,
                    {
                        "step_id": step.id,
                        "status": "completed",
                        "input": self._event_input(step.tool_name, args),
                        "output": self._event_output(step.tool_name, result),
                    },
                )
                self._insert_audit_log(
                    context,
                    action="tool.call",
                    resource=step.tool_name,
                    payload={
                        "step_id": step.id,
                        "input": self._event_input(step.tool_name, args),
                        "output": self._event_output(step.tool_name, result),
                    },
                    decision="allow",
                )
                if step.tool_name == "oa.create_approval_draft":
                    self._insert_audit_log(
                        context,
                        action="approval.draft.create",
                        resource=result.get("approval_draft_id", args.get("sku", context.task_id)),
                        payload={
                            "sku": args.get("sku"),
                            "approval_type": args.get("approval_type"),
                        },
                        decision="allow",
                    )

            state.status = "completed"
            state.result = self._build_result(runtime_data)
            self.state_store.save(state)
            return state
        except Exception as exc:
            state.status = "failed"
            state.error = str(exc)
            self.state_store.save(state)
            raise

    def _render_args(
        self,
        step: PlanStep,
        context: ExecutionContext,
        runtime_data: dict[str, Any],
    ) -> dict[str, Any]:
        if step.tool_name in {"erp.get_inventory", "bi.get_sales"}:
            return {"sku": step.input_template["sku"]}
        if step.tool_name == "knowledge.search":
            return {
                "query": step.input_template["query"],
                "user_permissions": list(context.user_permissions),
                "top_k": step.input_template.get("top_k", 3),
            }
        if step.tool_name == "supplier.get_risk":
            inventory = runtime_data.get("inventory") or {}
            supplier_id = inventory.get("supplier_id")
            if not supplier_id:
                raise ValueError("缺少 supplier_id，无法继续查询供应商风险。")
            return {"supplier_id": supplier_id}
        if step.tool_name == "oa.create_approval_draft":
            inventory = runtime_data.get("inventory") or {}
            sales = runtime_data.get("sales") or {}
            supplier_risk = runtime_data.get("supplier_risk") or {}
            knowledge = runtime_data.get("knowledge") or {}
            required = bool(step.input_template.get("required"))
            return {
                "sku": step.input_template["sku"],
                "approval_type": step.input_template.get("approval_type", "inventory_replenishment"),
                "warehouse": inventory.get("warehouse"),
                "stock_gap": inventory.get("stock_gap"),
                "forecast_units_next_14d": sales.get("forecast_units_next_14d"),
                "supplier_risk_level": supplier_risk.get("risk_level"),
                "citations": knowledge.get("citations", []),
                "required": required,
                "reason": step.input_template.get("reason", context.prompt),
            }
        raise KeyError(f"未知步骤工具: {step.tool_name}")

    def _update_runtime_data(
        self,
        tool_name: str,
        result: dict[str, Any],
        runtime_data: dict[str, Any],
    ) -> None:
        if tool_name == "erp.get_inventory":
            runtime_data["inventory"] = result
            runtime_data["sku"] = result.get("sku")
        elif tool_name == "bi.get_sales":
            runtime_data["sales"] = result
        elif tool_name == "knowledge.search":
            runtime_data["knowledge"] = result
        elif tool_name == "supplier.get_risk":
            runtime_data["supplier_risk"] = result
        elif tool_name == "oa.create_approval_draft":
            runtime_data["approval"] = result

    def _build_result(self, runtime_data: dict[str, Any]) -> dict[str, Any]:
        inventory = runtime_data.get("inventory") or {}
        sales = runtime_data.get("sales") or {}
        knowledge = runtime_data.get("knowledge") or {}
        supplier_risk = runtime_data.get("supplier_risk") or {}
        approval = runtime_data.get("approval") or {}

        result = {
            "sku": runtime_data.get("sku") or inventory.get("sku"),
            "warehouse": inventory.get("warehouse"),
            "stock_gap": inventory.get("stock_gap"),
            "forecast_units_next_14d": sales.get("forecast_units_next_14d"),
            "supplier_risk": {
                "supplier_id": inventory.get("supplier_id"),
                "risk_level": supplier_risk.get("risk_level"),
            },
            "citations": knowledge.get("citations", []),
            "recommended_action": "create_replenishment_approval",
        }
        if approval.get("approval_draft_id"):
            result["approval_draft_id"] = approval["approval_draft_id"]
        return result

    def _event_input(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "knowledge.search":
            return {"query": args.get("query"), "top_k": args.get("top_k", 3)}
        return dict(args)

    def _event_output(self, tool_name: str, result: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "knowledge.search":
            return {
                "answer": result.get("answer", ""),
                "citations": result.get("citations", []),
                "filtered_doc_ids": result.get("filtered_doc_ids", []),
            }
        return dict(result)

    def _authorize_oa_step(
        self,
        context: ExecutionContext,
        args: dict[str, Any],
    ) -> dict[str, Any] | None:
        if "oa:approval:write" in context.user_permissions:
            return None
        return {
            "step_id": "create_approval_draft",
            "status": "skipped",
            "reason": "missing_permission",
            "missing_permissions": ["oa:approval:write"],
            "input": {
                "sku": args.get("sku"),
                "approval_type": args.get("approval_type"),
            },
        }

    def _insert_event(
        self,
        db_path: Path,
        run_id: str,
        tool_name: str,
        payload: dict[str, Any],
        event_type: str = "tool.call",
    ) -> None:
        with database.connect(db_path) as conn:
            database.init_db(conn)
            database.insert_run_event(
                conn,
                run_id,
                event_type,
                payload,
                tool_name=tool_name,
            )

    def _insert_audit_log(
        self,
        context: ExecutionContext,
        action: str,
        resource: str,
        payload: dict[str, Any],
        decision: str = "allow",
    ) -> None:
        with database.connect(context.db_path) as conn:
            database.init_db(conn)
            database.insert_audit_log(
                conn,
                actor_id=context.user_id,
                action=action,
                resource=resource,
                payload=payload,
                decision=decision,
            )
