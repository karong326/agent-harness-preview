from agent_harness.tasks.work_contract import compile_model_contract, merge_contract


def test_csv_column_heading_is_not_compiled_as_a_single_numeric_value():
    request='首年预算一万元，比较这几家，明细用CSV。'
    proposal={'requirements':[{'topic':'首年预算','quote':'首年预算一万元，'}],
      'file_changes':[{'path':'比较.csv','mode':'create','quote':'明细用CSV。'}],
      'constraints':[{'topic':'首年预算','operation':'lte','kind':'number',
        'target':'比较.csv::首年合计','references':['@user'],'quote':'首年预算一万元，'}]}
    compiled=compile_model_contract(proposal,request,{},[],{})
    assert compiled['constraints']==[]
    assert any('表格' in item for item in compiled['deferred_checks'])
    contract=merge_contract({},request,compiled,[],source_inputs={})
    assert any(item['quote']=='首年预算一万元，' for item in contract['active'])


def test_internal_csv_exact_row_constraints_remain_supported():
    request='首年预算一万元。'
    rule={'topic':'首年预算','operation':'lte','quote':request,
      'target':{'scope':'artifact','path':'比较.csv','kind':'number','column':'首年合计','where':{'供应商':'A'}},
      'references':[{'scope':'user','kind':'number'}]}
    compiled=compile_model_contract({'requirements':[{'topic':'首年预算','quote':request}],
      'file_changes':[{'path':'比较.csv','mode':'create','quote':request}],
      'constraints':[rule]},request,{},[],{})
    assert len(compiled['constraints'])==1
