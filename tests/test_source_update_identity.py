import pytest
from agent_harness.tasks.effective_sources import merge_source_updates,effective_inputs


def inputs():
    header='vendor_id,year,item,quantity,unit_price,minimum_quantity\n'
    return {'旧报价.csv':header+'A,1,license,80,138,80\nA,2,license,160,138,80\n',
            '新报价.csv':header+'A,1,license,80,125,120\nA,2,license,160,125,120\n'}


def changes():
    return [
      {'table':'旧报价.csv','column':'unit_price','where':{'vendor_id':'A','year':'1','item':'license','minimum_quantity':'80'},
       'value':'125','quote':'按新报价更新','value_source':'新报价.csv::R1.unit_price'},
      {'table':'旧报价.csv','column':'minimum_quantity','where':{'vendor_id':'A','year':'1','item':'license','unit_price':'138'},
       'value':'120','quote':'按新报价更新','value_source':'新报价.csv::R1.minimum_quantity'}]


def test_same_row_conditions_can_change_together_without_becoming_false_identity_conflicts():
    source=inputs();updates,_=merge_source_updates({},changes(),'按新报价更新',source,1)
    result=effective_inputs(source,{'source_updates':updates})
    assert 'A,1,license,80,125,120' in result['旧报价.csv']
    assert source==inputs()


def test_implicit_locator_uses_stable_object_and_period_even_when_two_columns_changed():
    proposal=[{**p,'value_source':''} for p in changes()]
    updates,_=merge_source_updates({},proposal,'按新报价更新',inputs(),1)
    assert all(x['value_source'].startswith('新报价.csv::R1.') for x in updates)


@pytest.mark.parametrize('mutate', ['vendor','year'])
def test_relaxed_mutable_conditions_do_not_allow_another_vendor_or_period(mutate):
    source=inputs();proposal=changes()
    if mutate=='vendor':source['新报价.csv']=source['新报价.csv'].replace('A,','B,')
    else:
        source['新报价.csv']='vendor_id,year,item,quantity,unit_price,minimum_quantity\nA,2,license,160,125,120\n'
    with pytest.raises(ValueError):merge_source_updates({},proposal,'按新报价更新',source,1)


def test_comparing_explicit_quote_versions_keeps_both_sources_instead_of_mixing_their_rows():
    from agent_harness.tasks.work_contract import compile_model_contract,merge_contract
    source={}
    for path,text in inputs().items():
        rows=text.splitlines();version='Q1' if path=='旧报价.csv' else 'Q2'
        source[path]=rows[0]+',quote_version\n'+''.join(row+','+version+'\n' for row in rows[1:])
    request='按新报价更新比较'
    delta={'requirements':[{'topic':'新旧报价比较','quote':request}],
      'file_changes':[{'path':'比较.csv','mode':'create','quote':request}],
      'source_updates':[{**p,'quote':request} for p in changes()]}
    result=compile_model_contract(delta,request,{},[],source)
    assert not result['source_updates'] and any('版本' in note for note in result['deferred_checks'])
    actual=merge_contract({},request,result,[],source_inputs=source)
    assert not actual['source_updates'] and actual['active'][0]['quote']==request
    request='按新报价修改旧报价.csv并比较'
    delta['requirements'][0]['quote']=request;delta['file_changes'][0]['quote']=request
    delta['source_updates']=[{**p,'quote':request} for p in changes()]
    explicit=compile_model_contract(delta,request,{},[],source)
    assert len(explicit['source_updates'])==2


def test_omitting_vendor_from_where_cannot_bind_another_vendor_with_the_same_quantity():
    source=inputs();source['新报价.csv']=source['新报价.csv'].replace('A,','B,')
    proposal=changes()
    for item in proposal:
        item['where'].pop('vendor_id');item['where']['quantity']='80'
    with pytest.raises(ValueError):merge_source_updates({},proposal,'按新报价更新',source,1)
