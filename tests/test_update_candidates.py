from agent_harness.tasks.source_evidence import update_candidates


def test_small_source_rows_make_quantity_bindings_possible_without_sending_large_tables():
    sources={'费用.csv':'项目,单位,数量\n餐食,人,8\n交通,次,1\n',
        '大表.csv':'编号,值\n'+''.join(f'R{i:03},3\n' for i in range(300))}
    rows=update_candidates(sources,'人数改成10人')
    assert rows['费用.csv']['rows'][0]['values']=={'项目':'餐食','单位':'人','数量':'8'}
    assert '大表.csv' not in rows


def test_large_source_selection_is_focused_bounded_and_reports_incomplete_coverage():
    content='编号,值\n'+''.join(f'R{i:03},3\n' for i in range(300))
    rows=update_candidates({'表.csv':content},'把R213改为4')
    assert len(rows['表.csv']['rows'])==1
    assert rows['表.csv']['rows'][0]['values']['编号']=='R213'
    assert rows['表.csv']['complete'] is False
