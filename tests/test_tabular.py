from pathlib import Path
import csv
import pytest
from agent_harness.artifacts.workspace import Workspace
from agent_harness.artifacts.tabular import query_tables


def test_write_text_rejects_misaligned_table_without_replacing_existing_file(tmp_path):
    from types import SimpleNamespace
    from agent_harness.tooling.builtin import build_tools
    workspace = Workspace(tmp_path)
    workspace.write('result.csv', 'name,total\nold,12\n')
    writer = next(t for t in build_tools(SimpleNamespace(commands={}), workspace,
        SimpleNamespace(), 'u', 'r') if t.name == 'write_text')
    with pytest.raises(ValueError, match='第 2 行'):
        writer.invoke({'path':'result.csv', 'content':'name,total\nnew,13,extra\n'})
    assert workspace.path('result.csv').read_text(encoding='utf-8') == 'name,total\nold,12\n'
    assert not workspace.path('new.tsv').exists()
    with pytest.raises(ValueError):
        writer.invoke({'path':'new.tsv','content':'a\tb\n1\t2\t3\n'})
    assert not workspace.path('new.tsv').exists()


def test_write_text_accepts_quoted_multiline_csv_and_bom(tmp_path):
    from types import SimpleNamespace
    from agent_harness.tooling.builtin import build_tools
    workspace = Workspace(tmp_path)
    writer = next(t for t in build_tools(SimpleNamespace(commands={}), workspace,
        SimpleNamespace(), 'u', 'r') if t.name == 'write_text')
    content = '\ufeffname,note\n"a,b","first\nsecond"\n'
    writer.invoke({'path':'result.CSV','content':content})
    assert workspace.path('result.CSV').read_text(encoding='utf-8') == content


def test_registered_tool_loads_and_invokes_through_plugin_contract(tmp_path):
    from types import SimpleNamespace
    from agent_harness.artifacts.tabular import create_tools
    workspace = Workspace(tmp_path)
    workspace.write('a.csv', 'id,amount\n1,12.50\n')
    tools = create_tools(SimpleNamespace(workspace=workspace))
    assert len(tools) == 2 and tools[0].metadata == {'readonly': True}
    assert tools[1].metadata == {'mutating': True}
    assert 'output_path' not in tools[0].args
    result = tools[0].invoke({'tables': {'a': 'a.csv'}, 'sql': 'select decimal_sum(amount) as total from a'})
    assert result['rows'] == [{'total': '12.50'}]
    exported = tools[1].invoke({'tables': {'a': 'a.csv'}, 'sql': 'select * from a', 'output_path': 'details.csv'})
    assert exported['artifact']['path'] == 'details.csv'


def test_full_csv_decimal_totals_and_export_keep_source_rows(tmp_path):
    workspace=Workspace(tmp_path)
    workspace.write('orders.csv','id,amount\n'+''.join(f'{i},0.10\n' for i in range(6000)))
    result=query_tables(workspace,{'orders':'orders.csv'},'select count(*) as n, decimal_sum(amount) as total from orders')
    assert result['rows']==[{'n':6000,'total':'600.00'}]
    result=query_tables(workspace,{'orders':'orders.csv'},'select * from orders','cleaned.csv')
    assert result['row_count']==6000 and result['preview_truncated']
    with workspace.path('cleaned.csv').open(newline='') as stream: rows=list(csv.DictReader(stream))
    assert len(rows)==6000 and rows[-1]['_source_row']=='6001'


@pytest.mark.parametrize('sql',["attach database '/tmp/secret' as secret",'delete from orders',"select load_extension('x')"])
def test_queries_cannot_write_or_access_external_databases(tmp_path,sql):
    workspace=Workspace(tmp_path);workspace.write('orders.csv','id,amount\n1,12\n')
    with pytest.raises(ValueError):query_tables(workspace,{'orders':'orders.csv'},sql)


def test_export_cannot_replace_source_or_escape_workspace(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('orders.csv','id,amount\n1,12\n')
    for output in ['orders.csv','../outside.csv']:
        with pytest.raises(ValueError):query_tables(workspace,{'orders':'orders.csv'},'select * from orders',output)
    assert workspace.path('orders.csv').read_text()=='id,amount\n1,12\n'


def test_joins_and_numeric_validation_are_explicit(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('a.csv','id,amount\n1,12.5\n2,invalid\n')
    workspace.write('b.csv','id,quantity\n1,3\n2,2\n')
    result=query_tables(workspace,{'a':'a.csv','b':'b.csv'},'select a.id, decimal_mul(a.amount,b.quantity) as cost from a join b using(id) where is_decimal(a.amount)')
    assert result['rows']==[{'id':'1','cost':'37.5'}]


def test_long_decimal_values_are_not_silently_rounded(tmp_path):
    workspace=Workspace(tmp_path)
    workspace.write('a.csv','amount\n1234567890123456789012345678.91\n0.09\n')
    result=query_tables(workspace,{'a':'a.csv'},'select decimal_sum(amount) as total from a')
    assert result['rows'][0]['total']=='1234567890123456789012345679.00'
    result=query_tables(workspace,{'a':'a.csv'},'select decimal_mul(amount,1) as same from a limit 1')
    assert result['rows'][0]['same']=='1234567890123456789012345678.91'


def test_large_single_sql_value_is_rejected_before_allocation(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('a.csv','id\n1\n')
    with pytest.raises(ValueError):query_tables(workspace,{'a':'a.csv'},'select hex(zeroblob(1000000000)) as oversized')
