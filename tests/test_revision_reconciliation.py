import json
from types import SimpleNamespace
from agent_harness.tasks.contracts import Task,Check
from agent_harness.artifacts.workspace import Workspace
from agent_harness.validation.checks import verify
from test_harness import ScriptModel


def test_revision_stale_comparison_repairs_review_not_correct_artifact(tmp_path):
    schemas=[];prompts=[]
    class Reviewer(ScriptModel):
        def with_structured_output(self,schema,**kwargs):schemas.append(schema);return self
        def invoke(self,prompt):
            prompts.append(prompt)
            columns=['item','price','quantity'] if len(prompts)==1 else ['item','price']
            return schemas[-1].model_validate({'results':{'C1':{'status':'satisfied',
                'evidence_refs':['A1L2'],'feedback':'数量按最新用户要求改为10，单价保留原报价','correction':''}},
                'table_checks':[{'artifact_path':'output.csv','purpose':'核对未变更的单价；人数按当前要求',
                    'source':{'table':'t1','fields':[{'columns':columns}]},
                    'artifact':{'table':'result','fields':[{'columns':columns}]}}]})
    area=Workspace(tmp_path);area.write('output.csv','item,price,quantity\n午餐,35,10\n')
    original=area.path('output.csv').read_bytes();events=[]
    task=Task(user_id='u',objective='数量改为10，单价不变',current_request='数量改为10，单价不变',
        inputs={'input.csv':'item,price,quantity\n午餐,35,8\n'},checks=[Check(kind='exists',path='output.csv')],
        rubric='核对当前人数和报价',work_contract={'revision':2,'active':[{'id':'qty','quote':'数量改为10，单价不变'}]})
    result=verify(task,area,SimpleNamespace(),lambda k,**d:events.append((k,d)),Reviewer(responses=[]))
    assert result.passed
    assert len(prompts)==2 and '最新用户' in prompts[1]
    assert area.path('output.csv').read_bytes()==original
    assert any(k=='review_retry' for k,d in events)
