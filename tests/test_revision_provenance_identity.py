import pytest
from agent_harness.tasks.effective_sources import merge_source_updates,effective_inputs


def sample():
    header='material_id,warehouse,on_hand,unit,source_id\n'
    return {'库存.csv':header+'M1,东仓,10,盒,SNAP-1\n',
            '盘点.csv':header+'M1,东仓,8,盒,COUNT-1\n'}


def proposal():
    return {'table':'库存.csv','column':'on_hand','where':{'material_id':'M1','warehouse':'东仓'},
      'value':'8','value_source':'盘点.csv::R1.on_hand','quote':'按盘点更正更新库存'}


def test_revision_source_id_is_provenance_not_an_implicitly_added_business_key():
    inputs=sample();updates,_=merge_source_updates({},[proposal()],'按盘点更正更新库存',inputs,1)
    assert updates[0]['value_source']=='盘点.csv::R1.on_hand'
    assert 'M1,东仓,8,盒' in effective_inputs(inputs,{'source_updates':updates})['库存.csv']
    assert 'M1,东仓,10,盒' in inputs['库存.csv']


@pytest.mark.parametrize('wrong',['M2,东仓','M1,西仓'])
def test_business_identity_mismatch_still_rejects_revision(wrong):
    inputs=sample();inputs['盘点.csv']=inputs['盘点.csv'].replace('M1,东仓',wrong)
    with pytest.raises(ValueError):merge_source_updates({},[proposal()],'按盘点更正更新库存',inputs,1)
