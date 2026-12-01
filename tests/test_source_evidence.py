from agent_harness.tasks.source_evidence import source_evidence


def test_billing_evidence_also_covers_actual_demand_above_the_minimum():
    from agent_harness.tasks.source_evidence import pricing_floors
    text='vendor,quantity,unit_price,minimum_quantity\n云杉,24,175,20\n'
    result=pricing_floors({'报价.csv':text},include_nonbinding=True)
    assert result['complete']
    assert result['rows'][0]['billable_quantity']=='24'
    assert result['rows'][0]['amount']=='4200'


def test_minimum_purchase_is_computed_from_source_not_repeated_as_prose():
    from agent_harness.tasks.source_evidence import pricing_floors
    text='vendor,year,quantity,unit_price,minimum_quantity,currency\n甲,1,80,125,120,CNY\n甲,2,160,125,120,CNY\n'
    value=pricing_floors({'报价.csv':text})
    assert value['complete'] and len(value['rows'])==1
    row=value['rows'][0]
    assert row['line']==2 and row['billable_quantity']=='120' and row['amount']=='15000'
    assert row['source']['quantity']=='80'


def test_invalid_or_partial_floor_sources_are_explicit_and_cannot_supply_partial_facts():
    from agent_harness.tasks.source_evidence import pricing_floors
    header='数量,单价,最低购买量\n'
    result=pricing_floors({'坏.csv':header+'80,125,120\n1,2,3,extra\n'})
    assert not result['complete'] and not result['rows']
    result=pricing_floors({'未知.csv':header+'80,,120\n'})
    assert not result['complete'] and not result['rows']
    assert not pricing_floors({'prior-drafts/旧.csv':header+'80,125,120\n'})['rows']


def test_table_catalog_counts_full_sources_and_keeps_tail_exceptions():
    from agent_harness.tasks.source_evidence import table_catalog
    text='id,state\n'+''.join(f'I{i},confirmed\n' for i in range(1,121))+'I121,draft\n'
    value=table_catalog({'issues.csv':text})[0]
    assert value['records']==121 and value['complete']
    assert value['counts']['state']=={'confirmed':120,'draft':1}
    assert value['tail'][-1]=={'id':'I121','state':'draft'}


def test_table_catalog_never_calls_limited_or_malformed_input_complete():
    from agent_harness.tasks.source_evidence import table_catalog
    value=table_catalog({'rows.csv':'id,state\n1,a\n2,b\n'},max_records=1)[0]
    assert not value['complete'] and value['records']==1
    invalid=table_catalog({'bad.csv':'id,state\n1,a,extra\n'})[0]
    assert not invalid['complete'] and 'counts' not in invalid


def test_zero_and_blank_are_distinct_located_facts():
    result = source_evidence({'fees.csv': '项目,单价,备注\n会议室,0,免费\n打印,,待报价\n水,0.00,已有\n'})
    cells = result['tables'][0]['cells']
    assert [(x['record'], x['column'], x['state'], x['raw']) for x in cells] == [
        (1, '单价', 'zero', '0'), (2, '单价', 'blank', ''), (3, '单价', 'zero', '0.00')]
    assert cells[0]['identity'] == {'项目': '会议室'}
    assert result['tables'][0]['complete']


def test_bounded_catalog_explicitly_reports_incomplete_and_ignores_old_outputs():
    result = source_evidence({'prior-output/old.csv': 'x\n0\n', 'data.tsv': 'x\ty\nA\t0\nB\t\n'}, max_cells=1)
    assert len(result['tables']) == 1
    assert not result['tables'][0]['complete']
    assert len(result['tables'][0]['cells']) == 1


def test_malformed_csv_is_not_silently_used_as_fact():
    result = source_evidence({'bad.csv': 'a,b\nx,0,extra\n'})
    assert not result['tables'][0]['complete']
    assert result['tables'][0]['cells'] == []


def test_source_passages_retrieve_middle_identifier_with_location_and_deduplication():
    from agent_harness.tasks.source_evidence import source_passages
    text = ('背景介绍' * 20 + '\n') * 200 + 'E03和E08从第二周起转去其他项目，台账未重新分配他们的任务。\n' * 5 + '一般说明\n' * 200
    result = source_passages({'人员说明.md': text, 'prior-output/旧稿.md': 'E03已经离职'},
                             focus='核对E03和E08的资源安排', budget=80)
    matches = [item for item in result if 'E03' in item['text']]
    assert len(matches) == 1
    assert matches[0]['line'] == 201
    assert matches[0]['path'] == '人员说明.md'
    assert matches[0]['text'] in text
    assert all(not item['path'].startswith('prior-output/') for item in result)
    assert sum(len(item['text']) for item in result) <= 80
