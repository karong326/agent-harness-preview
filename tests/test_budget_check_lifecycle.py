from agent_harness.tasks.work_contract import merge_contract


def cap(topic,quote,anchor):
    return {'topic':topic,'operation':'lte','quote':quote,
        'target':{'scope':'artifact','path':'比较.md','anchor':anchor,'kind':'number'},
        'references':[{'scope':'user','kind':'number'}]}


def first():
    request='首年预算20万元'
    return merge_contract({},request,{'requirements':[{'topic':'预算','quote':request}],
        'file_changes':[{'path':'比较.md','mode':'create','quote':request}],
        'constraints':[cap('首年费用上限',request,'首年费用合计')]},[],source_inputs={})


def test_budget_change_replaces_old_check_despite_a_different_display_topic():
    previous=first();request='二十万是两年的钱'
    changed=merge_contract(previous,request,{'requirements':[{'topic':'两年预算','quote':request}],
        'file_changes':[{'path':'比较.md','mode':'modify','quote':request}],
        'constraints':[cap('两年总预算控制',request,'两年费用合计')]},['比较.md'],source_inputs={})
    assert len(changed['constraints'])==1
    assert changed['constraints'][0]['target']['anchor']=='两年费用合计'
    assert changed['superseded_constraints'][0]['target']['anchor']=='首年费用合计'
    assert changed['constraints'][0]['period_months']==24


def test_explicit_budget_period_change_cannot_keep_a_stale_cap_when_model_omits_new_target():
    request='预算20万元是两年的总额，先更新比较'
    changed=merge_contract(first(),request,{'requirements':[{'topic':'预算周期','quote':request}],
        'file_changes':[{'path':'比较.md','mode':'modify','quote':request}]},['比较.md'],source_inputs={})
    assert not changed['constraints']
    assert changed['superseded_constraints']
    assert any('预算' in note and '周期' in note for note in changed['deferred_checks'])
    assert any(x['quote']==request for x in changed['active'])


def test_unrelated_year_and_other_number_constraints_do_not_get_retired():
    previous=first();other={'topic':'人数','operation':'eq','quote':'人数80人',
        'target':{'scope':'artifact','path':'比较.md','anchor':'人数','kind':'number'},
        'references':[{'scope':'user','kind':'number'}]}
    previous['constraints'].append(other)
    request='两年后再考虑换系统，当前报价先整理一下'
    changed=merge_contract(previous,request,{'requirements':[{'topic':'整理','quote':request}],
        'file_changes':[{'path':'比较.md','mode':'modify','quote':request}]},['比较.md'],source_inputs={})
    assert len(changed['constraints'])==2


def test_component_budget_cannot_retire_the_overall_budget():
    request='餐饮预算20万元是两年的钱'
    changed=merge_contract(first(),request,{'requirements':[{'topic':'餐饮','quote':request}],
        'file_changes':[{'path':'比较.md','mode':'modify','quote':request}]},['比较.md'],source_inputs={})
    assert changed['constraints'][0]['target']['anchor']=='首年费用合计'
    assert not changed['superseded_constraints']


def test_new_budget_amount_updates_existing_bound_target_without_model_repeating_it():
    request='预算调整到15万元'
    changed=merge_contract(first(),request,{'requirements':[{'topic':'预算金额','quote':request}],
        'file_changes':[{'path':'比较.md','mode':'modify','quote':request}]},['比较.md'],source_inputs={})
    assert len(changed['constraints'])==1 and changed['constraints'][0]['quote']==request
    assert changed['constraints'][0]['target']['anchor']=='首年费用合计'
    assert changed['superseded_constraints']
