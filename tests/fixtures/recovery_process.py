"""进程级恢复测试入口。

由 test_integrations 启动两个独立 Python 进程；第一个在审批点退出，第二个
重新装配运行环境并恢复相同 SQLite checkpoint，核对写入和最终验收。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_harness import ScriptModel, action, settings, task
from agent_harness.engine.runtime import Harness
from langchain_core.messages import AIMessage


cfg = settings(Path(sys.argv[2]), approve_tools=["write_text"])
if sys.argv[1] in {"start", "wait-for-kill"}:
    model = ScriptModel(responses=[action("write_text", {"path": "result.txt", "content": "accepted"}, "restart")])
    h = Harness(cfg, lambda: model)
    run_id = h.create(task())
    assert h.execute(run_id)["status"] == "waiting"
    print(run_id, flush=True)
    if sys.argv[1] == 'wait-for-kill':
        import time
        time.sleep(120)
else:
    h = Harness(cfg, lambda: ScriptModel(responses=[AIMessage(content="Finished")]))
    print(h.execute(sys.argv[3], resume=True, decision="approve")["status"])
