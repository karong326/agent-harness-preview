import json
import pytest
from agent_harness.artifacts.document_tools import write_document, write_spreadsheet, read_document
from agent_harness.artifacts.workspace import Workspace


def test_named_spreadsheet_rows_are_aligned_by_header_without_guessing(tmp_path):
    w=Workspace(tmp_path)
    write_spreadsheet(w,'费用.csv',['项目','金额','状态'],[{'状态':'已知','金额':0,'项目':'会议室'}])
    assert w.path('费用.csv').read_text(encoding='utf-8')=='项目,金额,状态\n会议室,0,已知\n'
    before=w.path('费用.csv').read_bytes()
    with pytest.raises(ValueError,match='金额'):
        write_spreadsheet(w,'费用.csv',['项目','金额'],[{'项目':'午餐','错列':20}])
    assert w.path('费用.csv').read_bytes()==before

def test_invalid_spreadsheet_rows_identify_fix_without_touching_workbook(tmp_path):
    w=Workspace(tmp_path)
    write_spreadsheet(w,'budget.xlsx',['项目','数量','金额'],[['午餐',10,320]])
    before=w.path('budget.xlsx').read_bytes()
    with pytest.raises(ValueError,match='第2行.*2列.*3列.*null'):
        write_spreadsheet(w,'budget.xlsx',['项目','数量','金额'],[['午餐',10,320],['备注','待确认']])
    assert w.path('budget.xlsx').read_bytes()==before

def test_spreadsheet_updates_one_sheet_without_erasing_other_sheets(tmp_path):
    from openpyxl import load_workbook
    w=Workspace(tmp_path)
    write_spreadsheet(w,'budget.xlsx',['项目','金额'],[['午餐',350]],sheet_name='明细')
    write_spreadsheet(w,'budget.xlsx',['合计','结余'],[[350,550]],sheet_name='汇总')
    receipt=write_spreadsheet(w,'budget.xlsx',['项目','金额'],[['午餐',320]],sheet_name='明细')
    book=load_workbook(w.path('budget.xlsx'))
    assert book.sheetnames==['明细','汇总']
    assert book['明细']['B2'].value==320 and book['汇总']['B2'].value==550
    assert receipt['worksheets']==['明细','汇总']
    book.close()

def test_explicit_workbook_replacement_and_invalid_updates_are_distinct(tmp_path):
    from openpyxl import load_workbook
    w=Workspace(tmp_path)
    write_spreadsheet(w,'budget.xlsx',['旧'],[[1]],sheet_name='旧明细')
    first=w.describe(w.path('budget.xlsx'))
    with pytest.raises(ValueError):
        write_spreadsheet(w,'budget.xlsx',['a','b'],[[1]],sheet_name='汇总')
    assert w.describe(w.path('budget.xlsx'))['sha256']==first['sha256']
    write_spreadsheet(w,'budget.xlsx',['新'],[[2]],sheet_name='新明细',replace_workbook=True)
    book=load_workbook(w.path('budget.xlsx'));assert book.sheetnames==['新明细'];book.close()


def test_word_markdown_table_and_emphasis_become_native_formatting(tmp_path):
    from docx import Document
    w=Workspace(tmp_path)
    write_document(w,'budget.docx','# 预算\n**人数：** 10人\n\n| 项目 | 小计 |\n| --- | ---: |\n| 午餐 | **350** |\n| 茶歇 | 200 |\n\n---\n待确认')
    doc=Document(w.path('budget.docx'))
    assert len(doc.tables)==1
    assert [[c.text for c in row.cells] for row in doc.tables[0].rows]==[['项目','小计'],['午餐','350'],['茶歇','200']]
    assert any(run.bold and run.text=='人数：' for p in doc.paragraphs for run in p.runs)
    assert all('**' not in p.text and p.text!='---' for p in doc.paragraphs)
    assert '350' in read_document(w,'budget.docx')['text']
    assert read_document(w,'budget.docx')['structure']['table_count']==1


def test_word_tabular_readback_can_be_rewritten_without_flattening_tables(tmp_path):
    from docx import Document
    w=Workspace(tmp_path)
    write_document(w,'source.docx','# 安排\n\n| 时间 | 内容 |\n| --- | --- |\n| 10:00 | 分享 |\n| 11:00 | 总结 |')
    text=read_document(w,'source.docx')['text']
    assert '10:00' in text and '分享' in text
    write_document(w,'revised.docx',text+'\n\n负责人待定')
    document=Document(w.path('revised.docx'))
    assert len(document.tables)==1
    assert [[c.text for c in row.cells] for row in document.tables[0].rows]==[
        ['时间','内容'],['10:00','分享'],['11:00','总结']]
    assert any(p.text=='负责人待定' for p in document.paragraphs)


def test_word_rectangular_tab_separated_rows_become_a_real_table(tmp_path):
    from docx import Document
    w=Workspace(tmp_path)
    write_document(w,'agenda.docx','流程\n时间\t内容\n10:00\t分享\n11:00\t总结\n\n负责人待定')
    document=Document(w.path('agenda.docx'))
    assert len(document.tables)==1
    assert document.tables[0].cell(1,1).text=='分享'
    assert any(p.text=='负责人待定' for p in document.paragraphs)


def test_word_roundtrip_preserves_literal_pipes_and_multiline_cells(tmp_path):
    from docx import Document
    w=Workspace(tmp_path)
    original=Document();table=original.add_table(rows=2,cols=2)
    table.cell(0,0).text='项目';table.cell(0,1).text='说明'
    table.cell(1,0).text='A|B';table.cell(1,1).text='第一行\n第二行'
    original.save(w.path('source.docx'))
    write_document(w,'copy.docx',read_document(w,'source.docx')['text'])
    copied=Document(w.path('copy.docx'))
    assert copied.tables[0].cell(1,0).text=='A|B'
    assert copied.tables[0].cell(1,1).text=='第一行\n第二行'


def test_word_single_tabbed_line_is_not_assumed_to_be_a_table(tmp_path):
    from docx import Document
    w=Workspace(tmp_path)
    write_document(w,'note.docx','签名\t待定\n普通说明')
    assert not Document(w.path('note.docx')).tables


def test_pdf_formats_markdown_table_and_bold_without_exposing_markup(tmp_path):
    from pypdf import PdfReader
    w=Workspace(tmp_path)
    write_document(w,'budget.pdf','# 预算\n**人数：** 10人\n| 项目 | 小计 |\n| --- | --- |\n| 午餐 | **350** |\n\n---\n待确认')
    text=''.join(p.extract_text() or '' for p in PdfReader(w.path('budget.pdf')).pages)
    assert '350' in text and '人数' in text
    assert '**' not in text and '|' not in text and '---' not in text
    assert read_document(w,'budget.pdf')['structure']['line_segments']>0
    tables=read_document(w,'budget.pdf')['structure']['detected_grid_tables']
    assert len(tables)==1 and tables[0]['headers']==['项目','小计']
    assert tables[0]['rows']==2 and tables[0]['columns']==2


def test_document_refuses_hand_drawn_text_grid_instead_of_fake_table(tmp_path):
    w=Workspace(tmp_path)
    with pytest.raises(ValueError,match='Markdown'):
        write_document(w,'budget.pdf','费用明细\n┌─────────┬──────┐\n│ 项目 │ 金额 │\n└─────────┴──────┘')


@pytest.mark.parametrize('suffix',['docx','pdf'])
def test_real_document_generation_and_shared_content_readback(tmp_path,suffix):
    w=Workspace(tmp_path)
    receipt=write_document(w,f'会议.{suffix}','# 会议安排\n总时长45分钟。\n\n负责人留待会上确认。')
    assert receipt['bytes']>100
    if suffix=='pdf': assert w.path('会议.pdf').read_bytes().startswith(b'%PDF-')
    result=read_document(w,f'会议.{suffix}')
    assert '45' in result['text'] and '负责人' in result['text']
    assert result['sha256']==receipt['sha256']


def test_spreadsheet_preserves_values_and_refuses_accidental_formulas(tmp_path):
    w=Workspace(tmp_path)
    receipt=write_spreadsheet(w,'清单.xlsx',['物料','数量'],[['001',3],['=2+2',4]])
    result=json.loads(read_document(w,'清单.xlsx')['text'])
    assert result['sheets'][0]['cells'][2]['value']=='001'
    assert any(item.get('value')=='=2+2' for item in result['sheets'][0]['cells'])
    assert receipt['bytes']>100
    with pytest.raises(ValueError):write_document(w,'../escape.docx','wrong')
    with pytest.raises(ValueError):write_spreadsheet(w,'bad.xlsx',['a','b'],[['missing']])


def test_xml_package_code_cannot_be_mistaken_for_human_readable_word_content(tmp_path):
    w=Workspace(tmp_path)
    first=write_document(w,'agenda.docx','# 正常议程\n总时长30分钟。')
    with pytest.raises(ValueError,match='XML|正文'):
        write_document(w,'agenda.docx','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>会议</w:body></w:document>')
    assert w.describe(w.path('agenda.docx'))['sha256']==first['sha256']


def test_binary_revision_preserves_original_files_without_overwriting_new_inputs(tmp_path):
    from agent_harness.artifacts.document_tools import carry_binary_artifacts
    source=Workspace(tmp_path/'before');target=Workspace(tmp_path/'after')
    first=write_document(source,'agenda.docx','# 旧版议程\n30分钟')
    write_spreadsheet(source,'actions.xlsx',['行动','负责人'],[['梳理延期原因','']])
    preserved=carry_binary_artifacts(source,target,['agenda.docx','actions.xlsx'])
    assert target.describe(target.path('agenda.docx'))['sha256']==first['sha256']
    assert len(preserved)==2 and '负责人' in read_document(target,'actions.xlsx')['text']
    new=write_document(target,'agenda.docx','# 新版议程\n20分钟')
    assert not carry_binary_artifacts(source,target,['agenda.docx'])
    assert target.describe(target.path('agenda.docx'))['sha256']==new['sha256']


def test_artifact_readback_uses_the_same_mineru_configuration_as_uploads(tmp_path,monkeypatch):
    w=Workspace(tmp_path);w.write_bytes('scan.pdf',b'fake scan')
    monkeypatch.setenv('HARNESS_MINERU_TOKEN','harness-test-token')
    monkeypatch.setenv('MINERU_TOKEN','other-project-token')
    called=[]
    monkeypatch.setattr('agent_harness.artifacts.document_tools.load_material',lambda path,token:called.append(token) or {'text':'扫描正文','parser':'mineru','input_path':'scan.pdf.md'})
    assert read_document(w,'scan.pdf')['parser']=='mineru'
    assert called==['harness-test-token']


@pytest.mark.parametrize('suffix',['docx','pdf','xlsx'])
def test_content_verifier_reads_loaded_binary_content_instead_of_decoding_bytes(tmp_path,suffix):
    from types import SimpleNamespace
    from agent_harness.validation.checks import verify
    from agent_harness.tasks.contracts import Task,Check,Review,Finding
    w=Workspace(tmp_path);path='result.'+suffix
    if suffix=='xlsx':write_spreadsheet(w,path,['项目','数量'],[['会议',45]])
    else:write_document(w,path,'# 会议安排\n总时长45分钟，负责人待会上确认。')
    class Reviewer:
        def with_structured_output(self,schema):return self
        def invoke(self,prompt):
            payload=json.loads(prompt.split('\n',1)[1]);content=payload['artifact_content'][path]['content']
            assert '45' in content and '会议' in content and '\ufffd' not in content
            if suffix=='docx':
                evidence=json.loads(next(x['evidence'] for x in payload['checks'] if x['check']==f'document:loaded:{path}'))
                assert evidence['structure']['table_count']==0
            return Review(passed=True,findings=[Finding(check='实际内容',passed=True,evidence='会议 45',feedback='')])
    review=verify(Task(user_id='u',objective='Create report',checks=[Check(kind='exists',path=path)],rubric='核对45分钟'),w,SimpleNamespace(),lambda *a,**k:None,Reviewer())
    assert review.passed and any(f.check==f'document:loaded:{path}' for f in review.findings)

@pytest.mark.parametrize('suffix,delimiter',[('.csv',','),('.tsv','\t')])
def test_structured_table_writer_preserves_zero_unknown_and_quoted_cells(tmp_path,suffix,delimiter):
    import csv,io
    w=Workspace(tmp_path)
    write_spreadsheet(w,'fees'+suffix,['项目','单价','备注'],[['水',0,'已有'],['打印',None,'含,分隔符\n及换行']])
    rows=list(csv.reader(io.StringIO(w.path('fees'+suffix).read_text(encoding='utf-8')),delimiter=delimiter))
    assert rows==[['项目','单价','备注'],['水','0','已有'],['打印','','含,分隔符\n及换行']]
    before=w.path('fees'+suffix).read_bytes()
    with pytest.raises(ValueError):write_spreadsheet(w,'fees'+suffix,['项目','单价'],[['合计']])
    assert w.path('fees'+suffix).read_bytes()==before
