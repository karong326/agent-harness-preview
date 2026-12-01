"""A passed review cannot certify files changed before final delivery."""
from types import SimpleNamespace
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from agent_harness.tasks.contracts import Check, Task
from agent_harness.artifacts.workspace import Workspace
import agent_harness.engine.graph as flow


@pytest.mark.parametrize("protected", [False, True])
@pytest.mark.parametrize("timing", ["during_review", "after_review"])
@pytest.mark.parametrize("change", ["edit", "delete"])
def test_changed_reviewed_output_never_delivers_success(tmp_path, monkeypatch, timing, change, protected):
    area = Workspace(tmp_path / "artifacts")
    area.write("result.txt", "accepted")
    task = Task(user_id="u", objective="Write accepted text", checks=[
        Check(kind="contains", path="result.txt", expected="accepted")])
    target = "kept.txt" if protected else "result.txt"
    if protected:
        area.write(target, "keep this original")
        task = task.model_copy(update={"work_contract": {"files": {target: {"mode": "preserve"}}}})
        from agent_harness.tasks.work_contract import write_file_policy
        write_file_policy(area, {"revision": 1, "preserved": {target: area.describe(area.path(target))["sha256"]}})
    def mutate():
        # Simulate a writer outside the guarded workspace tools.
        if change == "edit":
            area.path(target).write_text("wrong", encoding="utf-8")
        else:
            area.path(target).unlink()
    original = flow.verify
    def verify(*args, **kwargs):
        result = original(*args, **kwargs)
        if timing == "during_review" and result.passed:
            mutate()
        return result
    monkeypatch.setattr(flow, "verify", verify)
    events = []
    def emit(kind, **data):
        events.append((kind, data))
        if timing == "after_review" and kind == "review_result" and data["passed"]:
            mutate()
    graph = flow.build_graph(
        SimpleNamespace(invoke=lambda _: {"messages": [AIMessage(content="Done")]}),
        task, area, SimpleNamespace(max_revisions=0), emit, InMemorySaver())
    result = graph.invoke({"messages": [HumanMessage(content=task.objective)]},
                          {"configurable": {"thread_id": "delivery-integrity"}})
    assert result["phase"] == "failed"
    assert not any(kind == "phase" and data.get("phase") == "succeeded" for kind, data in events)
    assert any(kind == "review_result" and not data["passed"] for kind, data in events)


def test_unrelated_work_file_does_not_invalidate_review(tmp_path):
    area = Workspace(tmp_path / "artifacts")
    area.write("result.txt", "accepted")
    task = Task(user_id="u", objective="Write accepted text", checks=[
        Check(kind="contains", path="result.txt", expected="accepted")])
    def emit(kind, **data):
        if kind == "review_result" and data["passed"]:
            area.write("notes.txt", "temporary note")
    graph = flow.build_graph(
        SimpleNamespace(invoke=lambda _: {"messages": [AIMessage(content="Done")]}),
        task, area, SimpleNamespace(max_revisions=0), emit, InMemorySaver())
    result = graph.invoke({"messages": [HumanMessage(content=task.objective)]},
                          {"configurable": {"thread_id": "unrelated-file"}})
    assert result["phase"] == "succeeded"
