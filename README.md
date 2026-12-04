# Agent Harness

Agent Harness 将自然语言需求转化为可以暂停、恢复、检查并交付文件的任务。我在实习期间负责内部 Agent Harness 的后端与核心流程设计实现，并完成 Vue 3 演示界面。这个个人工程预览版基于上述项目实践，在离职后独立完成，并继续完善前端、交互和相关实现。

## 任务路径与阅读入口

先体验库存任务，沿同一轮次查看待答、执行、验收和下载。普通多步骤任务先发布目标、步骤、预期产物和验收方式，然后按契约执行。用户显式要求等待时，服务端按已登记的事项执行以下控制。

- **业务参数。** “先问一下我的阈值，我回复后再执行。”会进入待答。两项以上的要求逐项提交，当前必需项都有效答复后才创建 Run。
- **范围与计划。** “执行前请和我确认首批范围，得到我的同意后再运行。”先收集范围，再等待独立批准。“先给我看计划，等我批准后再执行。”会在受理阶段展示从当前任务及检查条件生成的计划，并绑定计划摘要与要求版本。有效批准前无执行 Run。“不同意，先别执行。”会保留拒绝结果并结束本轮。
- **交付修订。** 在关联轮次明确撤销某个交付文件时，本轮只验收当前要求中的文件。原轮次的历史交付可按原权限查看。页面按当前 Run 的验收清单显示下载，下载时校验文件指纹。具体实现见 [修订目标解析](src/agent_harness/conversations/revisions.py)、[交付清单](src/agent_harness/conversations/delivery.py) 和 [真实存储 HTTP 回归](tests/test_real_storage_http.py)。
- **受控工具。** 外发、权限变更等配置为需审批的动作，继续在工具执行前检查具体目标和参数。出现未知操作结果时使用独立的核实流程。

- [前置确认](src/agent_harness/conversations/confirmations.py) · [持久化与事务认领](src/agent_harness/conversations/repository.py) · [确认回归](tests/test_conversation_service.py)
- [会话图](src/agent_harness/conversations/graph.py) · [Run 图](src/agent_harness/engine/graph.py) · [任务契约](src/agent_harness/tasks/work_contract.py) · [运行上下文](src/agent_harness/tasks/context_snapshot.py) · [工具权限与计划](src/agent_harness/engine/middleware.py) · [审批与恢复测试](tests/test_integrations.py)
- [工作区与原子写入](src/agent_harness/artifacts/workspace.py) · [工作簿核算](src/agent_harness/validation/checks.py) · [XLSX 和 DOCX 的独立交付验收](tests/test_expense_delivery.py)
- [MCP 白名单和 schema 检查](src/agent_harness/extensions/mcp.py) · [Skills 审批与回滚](src/agent_harness/extensions/skill_management.py)
- [真实存储 HTTP 验证](tests/test_real_storage_http.py) 覆盖 Redis 登录、建 Run 前的多确认项恢复，以及运行中待答时重启应用，从 PostgreSQL checkpoint 恢复并下载已验收文件。另有 SSE 事件与产物哈希检查。

## 运行与验证

环境为 Python 3.12、Node 22.12+、PostgreSQL 和 Redis。Windows 下使用较短的仓库路径，为评测生成的嵌套目录保留路径长度。以下命令在仓库根目录的 PowerShell 中运行。

~~~powershell
./scripts/setup.ps1
Copy-Item .env.example .env
./scripts/start-harness-redis.ps1
./scripts/start.ps1 -Port 8766
~~~

如果 Python 3.12 不在 PATH，通过 setup.ps1 的 `-Python` 参数传入 Python 3.12 可执行文件路径。启动前按 [.env.example](.env.example) 配置支持工具调用的模型、专用空 PostgreSQL 库、与 DSN 一致的库名、Redis、随机 JWT 密钥及不同的普通和管理访问码。服务使用回环地址，配置可通过 [harness.yaml](harness.yaml) 查看。使用本机浏览器打开 `http://127.0.0.1:8766`。模型配置中的可选请求扩展应按目标供应商能力设置。邮件、搜索和文档解析的外部集成由配置启用。

在已安装依赖的环境中执行以下离线检查。数据库集成测试仅在提供与日常数据库隔离的 `HARNESS_TEST_POSTGRES_DSN` 时运行。脚本模型仅用于固定回归。

~~~powershell
./.venv/Scripts/python.exe -m pytest -q -ra
./.venv/Scripts/python.exe tests/public_eval_fixtures.py runtime/ci-input.jsonl
./.venv/Scripts/python.exe -m agent_harness.cli eval run runtime/ci-input.jsonl --fixture --trials 2 --output runtime/ci-eval
./.venv/Scripts/python.exe scripts/check_eval.py runtime/ci-eval/report.json --dataset runtime/ci-input.jsonl --trials 2
npm --prefix frontend test
~~~

使用新输出路径重跑离线评测。[CI 工作流](.github/workflows/check.yml) 包含 Windows 离线检查和使用临时 PostgreSQL、Redis 的真实存储作业。真实存储作业要求测试实际执行，XML 在运行器内用于检查跳过项。

`agent_harness.cli eval score <batch>` 从原始快照重新评分，不调用模型或工具。`eval compare <left> <right> --output <file>` 比对两批试验，要求数据指纹、评分器版本、用例环境及试验键一致。外部业务用例可以显式传给 [业务评测入口](evals/run_business_preview.py)，该入口还接收独立的期望答案。门禁需要每项参与评分的试验都计入，且每项指标至少累计两条可评分试验。固定脚本和真实模型需分别评测。

## 一条任务链路

在已登录界面提交一条库存任务。给出库存 A=2、B=5、C=9，要求先等待用户输入阈值，再在工作区交付含 `low_skus` 和 `count` 的 JSON。回答「5 件，含等于」，在原轮次继续，A 与 B 应被保留，计数应为 2。

~~~mermaid
flowchart LR
  A["网页提交 / POST turns"] --> B["受理与澄清"]
  B --> C["waiting：记录待答"]
  C --> D["/resume：原子领取答复"]
  D --> E["编译并冻结任务契约"]
  E --> F["Run：执行工具与检查"]
  F --> G["验收与指纹绑定"]
  G --> H["succeeded：投影进度并下载"]
  F --> I["预算耗尽、取消或执行失败"]
  G --> J["有界回修或验收失败"]
~~~

| 阶段 | 实现与可核对的测试 |
|---|---|
| 入口与续跑 | [会话路由](src/agent_harness/conversations/router.py) 的 `submit_turn` / `resume_turn` 接收已认证请求。[会话服务](src/agent_harness/conversations/service.py) 的 `clarify_node` 持久化待答，`resume_turn` 认领一次答复。[待答与续跑回归](tests/test_conversation_service.py) 断言此前没有 Run。 |
| 任务与上下文 | [TaskRequirements](src/agent_harness/conversations/task_requirements.py) 与 [工作契约](src/agent_harness/tasks/work_contract.py) 固化来源、输出与检查要求。[会话上下文](src/agent_harness/conversations/context.py) 使用本人会话、最多八轮近期视图及有界摘要，证据按选择的 ID 纳入。 |
| 模型、工具与状态 | [Harness](src/agent_harness/engine/runtime.py) 保存任务、技能快照和运行事件。[Run 图](src/agent_harness/engine/graph.py) 驱动执行与验收，[中间件](src/agent_harness/engine/middleware.py) 在调用前检查预算和范围。工具结果随图消息返回，工作区与冻结任务约束限制文件访问。 |
| 产物交付 | [验证器](src/agent_harness/validation/checks.py) 检查实际文件，[交付完整性](src/agent_harness/delivery/integrity.py) 绑定已验收文件的指纹。[HTTP 回归](tests/test_conversation_integration.py) 验证事件和产物访问受所属用户约束。 |

## 工程取舍

- 会话图负责问答和任务承接，Run 图负责执行与验收。模型之外的状态由仓储、工作区和账本共同保存。[会话图](src/agent_harness/conversations/graph.py) · [运行上下文快照](src/agent_harness/tasks/context_snapshot.py)
- 明确配置的审批在执行前中断。收据区分拒绝、完成与结果未知，未知结果经人工决策再继续。[审批](src/agent_harness/tasks/approvals.py) · [恢复回归](tests/test_integrations.py)
- 默认技能来自 [skills](skills) 并在 Run 中固定快照。MCP、搜索、文档解析、子 Agent 和观测均有独立入口，按配置启用。本地示例部署面向单实例和本地工作区。[部署模板](examples/deployment/compose.yaml) · [观测代码](src/agent_harness/infrastructure/tracing.py)
- 外部评测用例由 JSONL 提供。[用例契约](src/agent_harness/evals/contracts.py) · [运行器](src/agent_harness/evals/runner.py) · [回放](src/agent_harness/evals/replay.py) · [评分器](src/agent_harness/evals/scorers.py)。报告区分成功、预期拒绝、缺失观测和环境失败。固定门禁还校验数据指纹、试验集合和逐指标评分覆盖。跨配置对照需明确冻结用例、评分规则和试验条件。

完整审批、重启恢复、文件写验与检索组件有各自验证入口。上面的库存案例覆盖澄清和交付，生产容量、复杂组合业务与真实模型质量仍需针对目标环境验证。

## 开发与本地部署

- 前端开发可启动 `./scripts/start.ps1 -Port 8765`，再执行 `npm --prefix frontend run dev`。Vite 代理使用 8765，生产构建输出由 FastAPI 提供。
- [容器模板](examples/deployment/compose.yaml) 使用独立数据卷，通过 [环境模板](examples/deployment/environment.example) 配置。Caddy 监听本机 8770。旧库研究和记忆表有 [显式迁移命令](src/agent_harness/cli.py)。
- 观测默认关闭。可将 [Collector 配置](examples/otel/collector.yaml) 挂载到监听 4318 的本机 OTLP HTTP Collector，再通过 `HARNESS_OTEL_ENABLED=true` 启用。按 `harness.run_id` 关联模型、工具和验收 span。
