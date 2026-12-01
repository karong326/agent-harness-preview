"""命令行入口：运行、恢复、检查、事件重放和本地 API 服务。

main 读取 YAML 配置并构建 Harness；run 使用任务 JSON；resume 使用已有 run ID
和可选人工决策；events 输出有序 JSONL；serve 提供 FastAPI docs/SSE。
所有命令走同一运行实现，异常使用非零退出码，不以打印成功掩盖失败。
"""
import argparse
import asyncio
import json
import platform
from pathlib import Path

from agent_harness.tasks.contracts import Task, load_settings
from agent_harness.infrastructure.logger import setup_logger
from agent_harness.engine.runtime import Harness
from agent_harness.infrastructure.config import ServiceSettings
from agent_harness.infrastructure.storage import redact
from agent_harness.infrastructure.tracing import TraceSettings, open_tracing

logger = setup_logger(__name__)


def run_local_server(app, port: int, *, host: str = "127.0.0.1") -> None:
    """在Windows上使用兼容psycopg的Selector事件循环启动本地服务。"""
    import uvicorn

    if platform.system() == "Windows":
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port))
        asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop)
    else:
        uvicorn.run(app, host=host, port=port)


def main():
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="可观测的Agent执行框架")
    parser.add_argument("--config", default="harness.yaml")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("task")
    resume = sub.add_parser("resume")
    resume.add_argument("run_id")
    resume.add_argument("--decision", help="填写 approve、reject、答复文本，或将中断编号映射到答复的JSON对象")
    for name in ("inspect", "events"):
        cmd = sub.add_parser(name)
        cmd.add_argument("run_id")
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--host", default="127.0.0.1", help="Bind address; container use requires an explicit 0.0.0.0")
    sub.add_parser("migrate-research", help="向兼容的旧数据库显式添加研究记录表")
    sub.add_parser("migrate-account-memory", help="显式启用由用户手动管理的账号记忆")
    skill = sub.add_parser("import-skill")
    skill.add_argument("folder")
    remote_skill=sub.add_parser('download-skill',help='导入固定到完整Git提交的GitHub技能；不执行下载的脚本')
    remote_skill.add_argument('repository')
    remote_skill.add_argument('subdirectory')
    remote_skill.add_argument('--revision',required=True)
    evaluation = sub.add_parser("eval", help="离线Agent评测")
    eval_sub = evaluation.add_subparsers(dest="eval_command", required=True)
    eval_run = eval_sub.add_parser("run")
    eval_run.add_argument("dataset")
    eval_run.add_argument("--output", required=True)
    eval_run.add_argument("--trials", type=int, default=1)
    eval_run.add_argument("--fixture", action="store_true", help="使用确定性的离线脚本")
    eval_compare = eval_sub.add_parser("compare")
    eval_compare.add_argument("left")
    eval_compare.add_argument("right")
    eval_compare.add_argument("--output", required=True)
    eval_score = eval_sub.add_parser("score", help="重新评分已保存的快照，不调用模型")
    eval_score.add_argument("batch")
    eval_score.add_argument("--dataset", help="为未保存数据集副本的旧批次指定原始数据集")
    eval_score.add_argument("--output", help="新的独立输出目录；默认使用同级的-rescored目录")
    eval_score.add_argument("--allow-unverified-snapshots", action="store_true", help="显式接受未保存内容指纹的旧快照")
    eval_score.add_argument("--trials", type=int, help="为缺少次数元数据的旧批次指定每个案例原始试验次数")
    args = parser.parse_args()
    tracing = None
    try:
        if args.command == "eval":
            if args.eval_command == "score":
                from agent_harness.evals.replay import rescore_batch
                result = rescore_batch(args.batch, dataset_path=args.dataset, output_dir=args.output,
                                       allow_unverified_snapshots=args.allow_unverified_snapshots,
                                       expected_trials=args.trials)
                print(f"离线重新评分：{result['trial_count']}次已保存试验；未执行模型或工具")
                return
            if args.eval_command == "compare":
                from agent_harness.evals.report import compare

                left = json.loads((Path(args.left) / "report.json").read_text(encoding="utf-8"))
                right = json.loads((Path(args.right) / "report.json").read_text(encoding="utf-8"))
                result = compare(left, right)
                output = Path(args.output).resolve()
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"配对比较：{len(result['pairs'])} trials; report={output}")
                return
            if not args.fixture:
                raise ValueError("当前评测运行要求--fixture参数；真实模型评测需要显式指定预算")
            from agent_harness.tasks.contracts import ModelConfig, Settings
            from agent_harness.evals.contracts import load_dataset
            from agent_harness.evals.fixtures import fixture_model
            from agent_harness.evals.runner import run_dataset

            dataset = load_dataset(args.dataset)
            configuration = Settings(data_dir=str(Path(args.output).resolve().parent / "eval-unused-base"),
                                     model=ModelConfig(model="offline-eval-fixture", base_url="http://localhost/v1"),
                                     console_events=False)
            cases = {case.case_id: case for case in dataset.cases}
            sequence = iter(case for case in dataset.cases for _ in range(args.trials))

            def factory(config):
                case = next(sequence)
                model = fixture_model(cases[case.case_id])
                return Harness(config, lambda: model)

            batch = run_dataset(dataset, factory, args.output, settings=configuration, trials=args.trials)
            print(f"离线评测：{len(batch.trials)} trials; report={batch.output_dir / 'report.md'}")
            return
        config_path = Path(args.config).resolve()
        if args.command in {"migrate-research", "migrate-account-memory"}:
            from agent_harness.infrastructure.database import Database
            from agent_harness.conversations.repository import initialize_conversation_schema
            service_settings = ServiceSettings.from_env(config_path.with_name(".env"))

            async def migrate():
                database = Database(service_settings.postgres_dsn)
                try:
                    await initialize_conversation_schema(database, require_dedicated=True,
                        upgrade_research=args.command == "migrate-research",
                        upgrade_account_memory=args.command == "migrate-account-memory")
                finally:
                    await database.close()

            asyncio.run(migrate())
            print("数据库结构升级完成，已有会话数据已保留。")
            return
        configuration = load_settings(config_path)
        tracing = open_tracing(TraceSettings.from_env())
        harness = Harness(configuration, tracing=tracing)
        if args.command == "import-skill":
            from agent_harness.extensions.skills import import_skill
            print(json.dumps(import_skill(Path(args.folder), Path(harness.settings.skills_dir)), ensure_ascii=False, indent=2))
            return
        if args.command=='download-skill':
            from agent_harness.extensions.skills import download_github_skill
            print(json.dumps(download_github_skill(args.repository,args.subdirectory,args.revision,
                                                   Path(harness.settings.skills_dir)),ensure_ascii=False,indent=2))
            return
        if args.command == "serve":
            from agent_harness.app.api import create_app
            service_settings = ServiceSettings.from_env(config_path.with_name(".env"))
            logger.info("启动 API 服务：http://%s:%d", args.host, args.port)
            run_local_server(create_app(harness, service_settings, tracing=tracing), args.port, host=args.host)
            return
        if args.command == "run":
            run_id = harness.create(Task.model_validate_json(Path(args.task).read_text(encoding="utf-8")))
            print(f"run_id={run_id}", flush=True)
            with tracing.tracer.start_as_current_span("harness.cli"):
                result = harness.execute(run_id)
        elif args.command == "resume":
            decision = args.decision
            if decision and decision.startswith("{"):
                decision = json.loads(decision)
            with tracing.tracer.start_as_current_span("harness.cli"):
                result = harness.execute(args.run_id, resume=True, decision=decision)
        elif args.command == "events":
            cursor = 0
            while events := harness.ledger.events(args.run_id, cursor):
                for event in events:
                    print(json.dumps(event, ensure_ascii=False))
                    cursor = event["id"]
            return
        else:
            result = harness.inspect(args.run_id)
        if args.command in {"run", "resume"}:
            print(f"运行 {result['run_id']}：{result['status']}")
            for artifact in result["artifacts"]:
                print(f"  产物：{artifact['path']}（{artifact['bytes']} bytes）")
            print("详细审计：harness events <run_id>；完整状态：harness inspect <run_id>")
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        if result["status"].startswith("failed"):
            raise SystemExit(1)
    except Exception as error:
        logger.error("命令执行失败：%s", redact(str(error)))
        raise SystemExit(1) from None
    finally:
        if tracing is not None:
            tracing.force_flush()
            tracing.shutdown()


if __name__ == "__main__":
    main()
