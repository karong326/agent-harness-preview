"""User requirements compile into immutable, independently checked work."""
import hashlib
from uuid import uuid4

import pytest

from agent_harness.conversations.task_requirements import TaskRequirements


def test_requirements_compile_multiple_outputs_and_exact_utf8_content():
    request = TaskRequirements.model_validate({
        "objective": "读取输入，汇总结果", "inputs": {"source.csv": "name,value\nA,2"},
        "quality_requirements": "注明资料边界",
        "outputs": [
            {"path": "summary.json", "condition": "valid_json"},
            {"path": "notes.md", "condition": "contains", "expected": "资料边界"},
            {"path": "exact.txt", "condition": "exact", "expected": "验收成功\n"},
        ],
    })
    owner = uuid4()
    task = request.compile(owner)
    assert task.user_id == str(owner)
    assert task.inputs == request.inputs
    assert "注明资料边界" in task.objective
    assert [c.kind for c in task.checks] == ['json_schema', 'contains', 'sha256']
    assert task.checks[-1].expected == hashlib.sha256("验收成功\n".encode()).hexdigest()
    assert "exact.txt" in task.objective
    assert "验收成功\n" in task.objective


@pytest.mark.parametrize('path', ['../escape.txt', 'C:/secret.txt', '/absolute.txt',
                                 '.harness/run-context.json', 'nested/../bad.txt', 'file:bad'])
def test_requirements_reject_unsafe_or_reserved_paths(path):
    with pytest.raises(ValueError):
        TaskRequirements(objective="做任务", outputs=[{"path": path}])
    with pytest.raises(ValueError):
        TaskRequirements(objective="做任务", outputs=[{"path": "out.txt"}], inputs={path: "data"})


@pytest.mark.parametrize('path', ['NUL.txt', 'file. ', 'CON', 'folder./out.txt'])
def test_requirements_reject_ambiguous_windows_names(path):
    with pytest.raises(ValueError):
        TaskRequirements(objective='做任务', outputs=[{'path':path}])


def test_requirements_reject_missing_duplicate_and_oversized_inputs():
    with pytest.raises(ValueError):
        TaskRequirements(objective="做任务", outputs=[]).compile(uuid4())
    with pytest.raises(ValueError):
        TaskRequirements(objective="做任务", outputs=[{"path": "A.txt"}, {"path": "a.txt"}])
    with pytest.raises(ValueError):
        TaskRequirements(objective="做任务", outputs=[{"path": "a.txt", "condition": "exact"}])
    with pytest.raises(ValueError):
        TaskRequirements(objective="做任务", outputs=[{"path": "out.txt"}], inputs={"in.txt": "x" * 8_000_001})
    with pytest.raises(ValueError,match='重复'):
        TaskRequirements(objective='任务',outputs=[{'path':'out.txt'}],
                         inputs={'a/b.txt':'first','a\\b.txt':'second'})


def test_unknown_checks_and_client_owner_cannot_expand_execution_permissions():
    with pytest.raises(ValueError):
        TaskRequirements(objective="做任务", outputs=[{"path": "out.txt", "condition": "command"}])
    with pytest.raises(ValueError):
        TaskRequirements(objective="做任务", outputs=[{"path": "out.txt"}], user_id="other-owner")


def test_business_constraints_freeze_a_default_independent_reviewer(tmp_path):
    from agent_harness.engine.runtime import Harness
    from test_harness import settings
    task = TaskRequirements(objective='生成报告', outputs=[{'path':'report.md'}],
                            quality_requirements='指出资料边界').compile(uuid4())
    harness = Harness(settings(tmp_path))
    run_id=harness.create(task)
    assert harness.ledger.run(run_id)["config"]["reviewer"]["model"]==harness.settings.model.model
    assert task.rubric
    assert '指出资料边界' in task.objective
def test_inline_business_task_receives_content_review_without_uploaded_inputs():
    request = TaskRequirements(objective='Analyse orders: O1 done CNY 200, product cost 120',
        outputs=[{'path':'report.md'}])
    task = request.compile('owner')
    assert task.rubric and '数字' in task.rubric


def test_report_outputs_do_not_acquire_unrequested_exact_template_constraints():
    task = TaskRequirements(objective='Analyse orders', outputs=[{'path':'report.md'}]).compile(uuid4())
    assert '逐字匹配' not in task.objective
    mixed = TaskRequirements(objective='Report and literal receipt', outputs=[
        {'path':'report.md'}, {'path':'receipt.txt','condition':'exact','expected':'OK'}]).compile(uuid4())
    assert '仅以下精确内容文件' in mixed.objective
    assert 'receipt.txt' in mixed.objective.split('仅以下精确内容文件')[1]
    assert 'report.md' not in mixed.objective.split('仅以下精确内容文件')[1]


def test_auto_conditions_choose_format_without_losing_content_review():
    request = TaskRequirements(objective="整理活动预算", outputs=[
        {"path":"budget.json"}, {"path":"plan.md","condition":"auto"}])
    task=request.compile(uuid4())
    assert [item.condition for item in request.outputs]==["auto","auto"]
    assert [check.kind for check in task.checks]==["json_schema","exists"]
    assert task.rubric
    assert "自动" in request.display_question()

def test_auto_condition_rejects_hidden_exact_expectation():
    with pytest.raises(ValueError):
        TaskRequirements(objective="整理",outputs=[
            {"path":"plan.md","condition":"auto","expected":"不可隐藏的条件"}])

def test_planner_create_condition_uses_default_checks_without_changing_user_config():
    from agent_harness.conversations.task_requirements import PlannedOutputs,TaskRequirements
    from pydantic import ValidationError
    plan=PlannedOutputs.model_validate({'outputs':[{'path':'客户说明.md','condition':'create'}]})
    assert plan.outputs[0].condition=='auto'
    with pytest.raises(ValidationError):
        TaskRequirements.model_validate({'objective':'说明','outputs':[{'path':'客户说明.md','condition':'create'}]})
    with pytest.raises(ValidationError):
        PlannedOutputs.model_validate({'outputs':[{'path':'客户说明.md','condition':'create','expected':'必须逐字匹配'}]})
    with pytest.raises(ValidationError):
        PlannedOutputs.model_validate({'outputs':[{'path':'客户说明.md','condition':'unknown'}]})
    assert 'create' not in PlannedOutputs.model_json_schema()['$defs']['OutputRequirement']['properties']['condition']['enum']
