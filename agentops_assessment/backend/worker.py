from __future__ import annotations

import os
from pathlib import Path

from agentops_assessment.agent.executor import Executor
from agentops_assessment.agent.planner import Planner
from agentops_assessment.agent.state import ExecutionContext
from agentops_assessment.agent.tools import ToolRegistry
from agentops_assessment.backend import database


def execute_run(run_id: str) -> None:
    """后台执行入口。

    TODO(candidate/P0): 用完整的 Planner -> Executor 流程替换此占位实现。
    预期实现应更新 running/completed/failed 状态，持久化步骤事件，
    通过 ToolRegistry 调用工具，记录 token 成本，并保存最终业务结果。
    """
    db_path = database.get_db_path()
    planner = Planner()
    executor = Executor(
        registry=ToolRegistry.with_default_clients(fixtures_dir=_fixtures_dir()),
    )

    final_status = "failed"
    final_error: str | None = None
    final_result: dict | None = None
    token_cost = 0
    task_id: str | None = None

    try:
        with database.connect(db_path) as conn:
            database.init_db(conn)
            run_row = conn.execute(
                """
                SELECT r.id, r.task_id, r.requested_by, t.prompt
                FROM runs r
                JOIN tasks t ON t.id = r.task_id
                WHERE r.id = ?
                """,
                (run_id,),
            ).fetchone()
            if not run_row:
                return

            user_row = conn.execute(
                "SELECT permissions_json FROM users WHERE id = ?",
                (run_row["requested_by"],),
            ).fetchone()
            if not user_row:
                raise ValueError(f"运行用户不存在: {run_row['requested_by']}")

            task_id = run_row["task_id"]
            now = database.now_iso()
            conn.execute(
                "UPDATE runs SET status = ?, started_at = ?, error = NULL WHERE id = ?",
                ("running", now, run_id),
            )
            conn.execute(
                "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?",
                ("running", now, task_id),
            )
            conn.commit()

            context = ExecutionContext(
                run_id=run_id,
                task_id=task_id,
                user_id=run_row["requested_by"],
                user_permissions=tuple(database.decode_json(user_row["permissions_json"], [])),
                prompt=run_row["prompt"],
                fixtures_dir=_fixtures_dir(),
                db_path=db_path,
            )

        plan = planner.create_plan(context.prompt, context)
        token_cost = sum(len(step.description) for step in plan)
        state = executor.execute(context, plan)

        final_status = state.status
        final_result = database.redact_sensitive_data(state.result) if state.result is not None else None
        final_error = database.sanitize_error_message(state.error)
    except Exception as exc:
        final_status = "failed"
        final_error = database.sanitize_error_message(str(exc))
    finally:
        finished_at = database.now_iso()
        with database.connect(db_path) as conn:
            database.init_db(conn)
            conn.execute(
                """
                UPDATE runs
                SET status = ?, result_json = ?, error = ?, token_cost = ?, finished_at = ?
                WHERE id = ?
                """,
                (
                    final_status,
                    database.encode_json(database.redact_sensitive_data(final_result))
                    if final_result is not None
                    else None,
                    final_error,
                    token_cost,
                    finished_at,
                    run_id,
                ),
            )
            if task_id is not None:
                conn.execute(
                    "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?",
                    (final_status, finished_at, task_id),
                )
            conn.commit()


def _fixtures_dir() -> Path:
    return Path(os.getenv("ASSESSMENT_FIXTURES_DIR", "fixtures"))
