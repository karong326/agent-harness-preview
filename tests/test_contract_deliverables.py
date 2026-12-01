from agent_harness.tasks.contracts import Task,Check
from agent_harness.engine.runtime import Harness
from test_harness import settings


def test_contract_created_notice_becomes_an_independent_required_file(tmp_path):
    task=Task(user_id='u',objective='安排与独立通知',checks=[Check(kind='exists',path='安排.md')])
    # 与实际规划入口一致：model_copy不会自动执行Pydantic校验。
    task=task.model_copy(update={'work_contract':{'files':{'通知.md':{'mode':'create','quote':'通知单独存一份'}}}})
    h=Harness(settings(tmp_path))
    rid=h.create(task)
    frozen=h.ledger.run(rid)['task']
    assert any(c['kind']=='exists' and c['path']=='通知.md' for c in frozen['checks'])


def test_contract_file_cannot_be_covered_only_by_a_schema_check():
    task=Task(user_id='u',objective='独立文件',checks=[Check(kind='exists',path='安排.md')],
      work_contract={'files':{'通知.md':{'mode':'create'}}})
    assert len(task.checks)==2
    assert Task.model_validate(task.model_dump(by_alias=True)).checks==task.checks


def test_notice_inside_main_document_does_not_satisfy_separate_deliverable(tmp_path):
    from agent_harness.artifacts.workspace import Workspace
    from agent_harness.validation.checks import verify
    area=Workspace(tmp_path/'workspace')
    area.write('安排.md','活动安排\n附：给同事的完整通知')
    task=Task(user_id='u',objective='通知另存一份',checks=[Check(kind='exists',path='安排.md')],
        work_contract={'files':{'通知.md':{'mode':'create'}}})
    result=verify(task,area,settings(tmp_path),lambda *a,**k:None)
    assert not result.passed
    assert any('通知.md' in f.check and not f.passed for f in result.findings)


def test_preserve_scope_does_not_invent_new_deliverables():
    task=Task(user_id='u',objective='保留旧稿',checks=[Check(kind='exists',path='安排.md')],
        work_contract={'files':{'历史说明.md':{'mode':'preserve'}}})
    assert len(task.checks)==1


def test_independent_output_is_also_in_planning_results_and_cannot_reuse_existing_file():
    import pytest
    from agent_harness.tasks.work_contract import merge_contract
    from agent_harness.conversations.task_requirements import PlannedOutputs
    delta={'requirements':[{'topic':'独立说明','quote':'说明单独留一份'}],
       'file_changes':[{'path':'说明.md','mode':'create','independent':True,'quote':'说明单独留一份'}]}
    plan=PlannedOutputs.model_validate({'outputs':[{'path':'安排.md'}],'work_delta':delta})
    assert {o.path for o in plan.outputs}=={'安排.md','说明.md'}
    with pytest.raises(ValueError):merge_contract({},'说明单独留一份',delta,['说明.md'])


def test_updated_constraint_replaces_same_topic_and_keeps_other_obligations():
    from agent_harness.tasks.work_contract import merge_contract
    def proposal(value):return {'requirements':[{'topic':'预算','quote':f'预算{value}元'}],
        'file_changes':[{'path':'费用.xlsx','mode':'create' if value==900 else 'modify','quote':f'预算{value}元'}],
        'constraints':[{'topic':'预算','operation':'eq','target':{'scope':'artifact','path':'费用.xlsx','anchor':'预算','kind':'number'},
            'references':[{'scope':'user','anchor':'预算','kind':'number'}],'quote':f'预算{value}元'}]}
    before=merge_contract({},'预算900元',proposal(900),[],source_inputs={})
    after=merge_contract(before,'预算800元',proposal(800),['费用.xlsx'],source_inputs={})
    assert len(after['constraints'])==1 and after['constraints'][0]['quote']=='预算800元'
    assert after['superseded_constraints'][0]['quote']=='预算900元'
