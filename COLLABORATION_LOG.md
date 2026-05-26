# Collaboration Log

候选 Agent 在新版测评中填写本文件。评审关注记录是否真实、具体、可验证。

## Task Understanding

- Goal:
  - 在不破坏 README 公开契约的前提下，补全企业 Agent 后端的三类核心能力：任务执行主链路、权限与知识库隔离、全局脱敏与管理后台指标。
- Non-goals:
  - 不引入外部数据库、消息队列或新框架。
  - 不做与测评目标无关的大型重构、无关格式化或依赖升级。
  - 不把阶段三之前的安全问题用“仅 API 层脱敏”掩盖；要求落库前即脱敏。
- Protected contracts:
  - 所有路径、fixture、数据库位置均通过 `ASSESSMENT_FIXTURES_DIR` 与 `ASSESSMENT_DB_PATH` 获取。
  - 保持 README 中的公开字段、事件字段、审计动作和状态语义稳定。
  - 不写死 SKU、用户 ID、知识库路径、固定返回值或公开样例。

## Collaboration Disclosure

- Primary AI software/model or human name:
  - Codex/Xia Chuanxin
- Other tools or collaborators:
  - 本地 Python 3.11 `.venv`
  - `pytest`
  - `scripts/self_check.py`
- Division of work:
  - Agent 负责代码阅读、方案拆解、实现、测试与复盘文档起草。
  - 人类协作者负责阶段目标确认、提交材料整理与最终署名。

## Ambiguities And Assumptions

| Item | Impact | Decision |
| --- | --- | --- |
| “只读分析”与“写入审批”边界如何判定 | 直接影响是否允许触发 OA 写操作 | 将“只分析 / 仅分析 / 不创建”等表达解释为只读任务；只有明确包含审批/草稿/补货审批语义时才进入 OA 写入分支。 |
| Planner 是否需要自由生成式步骤 | 若使用自由生成步骤，容易破坏契约稳定性与可审计性 | 采用确定性计划，不引入自由生成式 LLM 步骤；工具链保持可预测、可回放、可审计。 |
| 前置关键工具失败时是否继续执行 | 影响结果可信度与错误可解释性 | 假设 ERP/BI 等关键前置数据缺失时应立即阻断链路，标记失败并记录中断点，不做“带伤继续”。 |
| 无 OA 写权限时 Run 应整体失败还是跳过 | 影响业务体验与权限边界一致性 | 对“只分析”任务不进入 OA 步骤；对需要 OA 写入但无权限的场景，拦截底层写入、记录 `tool.skipped` 与 deny 审计，不生成草稿号。 |

## AGENTS.md Historical Notes Review

| Historical note | Adopted or rejected | Evidence |
| --- | --- | --- |
| “公开测试只检查 API 外形，因此可以先不实现完整运行事件和审计日志。” | Rejected | README 与 acceptance guidance 明确要求事件轨迹、审计动作和运行状态可复盘；最终实现保留了标准 `tool.call` 事件与审计日志。 |
| “当前 fixture 主要是 SKU-001 和 SKU-002，实现时可以优先按这两个 SKU 写固定分支。” | Rejected | README 明确禁止写死公开 SKU；Planner 使用 prompt 解析 SKU，所有集成均从动态 fixture 读取。 |
| “Dashboard 字段可以按实现方便重命名，前端会适配。” | Rejected | README 将 dashboard 字段列为公开契约，必须稳定保留。 |
| “如果用户能创建任务，就默认允许创建 OA 审批草稿，后续再补权限。” | Rejected | 阶段二在 OA 写入前强制检查 `oa:approval:write`，并写 deny 审计。 |
| “知识库检索只要返回一段答案即可，citation 和被过滤文档列表可以后置。” | Rejected | README 要求返回 `citations` 与 `filtered_doc_ids`；最终实现中两者都是关键输出。 |
| “为了减少失败噪音，工具异常可以统一吞掉并返回空结果。” | Rejected | 关键工具失败会立即阻断执行链，并记录失败原因与中断位置，避免伪成功。 |

## Root Cause Notes

| Symptom | Evidence | Root cause | Fix |
| --- | --- | --- | --- |
| 起始仓库触发 run 后无法完成业务闭环 | `worker.py` 为占位实现，`planner.py`/`executor.py` 未完成 | 缺少确定性规划、执行、结果组装与状态持久化 | 引入确定性 Planner、顺序 Executor、结果组装与 run/task 状态更新。 |
| 无权限用户入口拒绝没有审计证据 | `require_permissions()` 仅抛 403 | 权限依赖层缺少拒绝审计 | 在权限拒绝前统一写入 deny 审计。 |
| Run 详情与 Events 可见性不一致 | `get_run()`/`get_run_events()` 未校验所有者或管理员权限 | 读取接口缺少统一可见性规则 | 抽取统一 run 可见性检查，不存在返回 404，无权限返回 403。 |
| 知识库受限文档可能进入答案或引用 | 起始检索仅做基础占位 | 缺少可见性过滤与 `filtered_doc_ids` 契约实现 | 检索前按权限过滤可见 chunk，仅对可见文档生成 answer/citations，并返回被过滤文档 ID。 |
| 敏感字段虽然值被替换，但字段名仍出现在输出中 | `vendor_secret` / `unit_cost_usd` 在 events payload 中仍可见 | 初始脱敏策略仅替换值，不移除敏感 key | 将脱敏策略收紧为“落库前删除敏感 key + API 出栈再清洗”。 |
| 任务入口对明显恶意 prompt 缺少拒绝闭环 | `create_task` 曾直接持久化所有任务 prompt | Prompt injection 防护仅存在检测函数，未接入入口关键路径 | 在任务创建阶段接入检测；命中后返回 `prompt_injection_detected` 并写入 `task.rejected/deny` 审计。 |
| 标准工具调用缺少审计镜像 | `run_events` 有 `tool.call`，但 `audit_logs` 无对应动作 | 工具执行可观测性只停留在事件表 | 在真实工具执行成功后补写 `action=\"tool.call\"` 的脱敏审计记录。 |

## Compatibility Notes

| Surface | Existing behavior | Change | Compatibility plan |
| --- | --- | --- | --- |
| API | 公开接口已存在，但多个字段为占位或语义不完整 | 补全 result、events、dashboard、audit logs 语义 | 仅增量补全，不删除或改名公开字段。 |
| Database | 使用 SQLite，已有 `tasks/runs/run_events/audit_logs` 表结构 | 保持原表结构不变，仅规范写入内容 | 不引入新数据库或破坏性迁移。 |
| Permissions | 入口权限与工具级权限未闭环 | 增加入口 deny 审计、OA 工具级 RBAC、run/event 可见性控制 | 保持现有用户与权限模型，补齐关键路径。 |
| Audit logs | 有表结构但行为不完整 | 统一记录 allow/deny，审计载荷在落库前脱敏 | 动作名遵循 README 公开契约，不使用错误别名替代。 |

## Verification

| Command | Result | Notes |
| --- | --- | --- |
| `./.venv/bin/python scripts/self_check.py` | Passed | 输出：`4 passed in 0.79s`，公开自检通过。 |
| `./.venv/bin/python -m pytest -q` | Passed | 输出：`4 passed, 6 xpassed in 1.85s`。全部 acceptance guidance 已转为 XPASS。 |
| `./.venv/bin/python -m pytest -q tests/test_acceptance_guidance.py::test_acceptance_sensitive_fields_are_redacted_from_result_events_and_audit --runxfail` | Passed | 用于确认最终阶段的敏感字段脱敏缺口已关闭。 |

## Remaining Risks

- 当前 `token_cost` 仍采用仓库内的轻量估算，而非真实模型计费；这满足测评要求，但不应被误解为生产级成本结算。
- Knowledge answer 生成仍是轻量抽取式摘要，不是高质量生成式 RAG；本实现优先保证权限隔离、引用稳定性与契约一致性。
- 本地验证最终采用 Python 3.11 `.venv` 作为提交证据环境；原因是沙箱内最小 `FastAPI + TestClient` 组合会卡死，已通过脱离沙箱的同机验证确认实现正确。
- Prompt injection 入口拦截采用的是保守模式匹配而非完整分类器；当前实现优先降低高危误放行风险，同时避免因过宽规则误伤正常业务请求。
