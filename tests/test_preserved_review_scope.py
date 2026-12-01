import json
from test_harness import ScriptModel
from agent_harness.validation.checks import invoke_review


def test_model_reconciliation_does_not_reopen_preserved_table_scope():
    schemas=[]
    class Reviewer(ScriptModel):
        def with_structured_output(self,schema,**kwargs):schemas.append(schema);return self
        def invoke(self,prompt):
            wire=json.loads(prompt.split('\n',1)[1])
            assert wire['table_artifacts']==[]
            assert 'table_checks' not in schemas[-1].model_fields
            return schemas[-1].model_validate({'results':{'C1':{
              'status':'satisfied','evidence_refs':['A2L1'],'feedback':'已局部修正说明','correction':''}}})
    payload={'objective':'只改说明，表格不变',
      'work_contract':{'active':[{'id':'r1','quote':'只改说明，表格不变'}],
        'files':{'费用.csv':{'mode':'preserve'},'说明.md':{'mode':'modify'}}},
      'input_content':{'原始报价.csv':'名称,金额\n甲,20\n'},
      'artifact_content':{'费用.csv':'名称,金额\n甲,20\n','说明.md':'只修正预算差额说明'},
      'frozen_checks':[{'kind':'exists','path':'费用.csv'},{'kind':'exists','path':'说明.md'}]}
    result=invoke_review(Reviewer(responses=[]),'Review\n'+json.dumps(payload),lambda *a,**k:None,grounded=True)
    assert result.passed
