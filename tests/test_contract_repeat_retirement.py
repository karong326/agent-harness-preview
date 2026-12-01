import pytest
from agent_harness.tasks.work_contract import merge_contract


def test_multiple_current_clauses_can_retire_the_same_old_requirement_once():
    old={'revision':1,'active':[{'id':'old-budget','topic':'预算','quote':'预算十八万','revision':1}]}
    change={'requirements':[
      {'topic':'预算','quote':'预算改成十二万','replaces':['old-budget']},
      {'topic':'预算','quote':'汇总里也写十二万','replaces':['old-budget']}]}
    value=merge_contract(old,'预算改成十二万，汇总里也写十二万。',change,[])
    assert [x['id'] for x in value['superseded']]==['old-budget']
    assert len(value['active'])==2


def test_unknown_or_previously_retired_requirement_still_cannot_be_replaced():
    old={'active':[],'superseded':[{'id':'old','topic':'预算','quote':'十八万'}]}
    with pytest.raises(ValueError,match='当前要求 ID'):
        merge_contract(old,'预算十二万',{'requirements':[{'topic':'预算','quote':'预算十二万','replaces':['old']}]},[])
