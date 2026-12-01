'生成原生文档，并共享与哈希绑定的内容回读。'
import io
import os
import re
from xml.sax.saxutils import escape

from agent_harness.materials.loader import load_material


def read_document(workspace,path):
    source=workspace.path(path)
    if source.stat().st_size>50_000_000:
        raise ValueError('文档超过50 MB加载上限')
    loaded=load_material(source,os.environ.get('HARNESS_MINERU_TOKEN',''))
    if source.suffix.lower()=='.docx' and loaded.get('parser')=='docx':
        from docx import Document
        document=Document(source)
        loaded['structure']={'table_count':len(document.tables),'tables':[
            {'rows':len(table.rows),'columns':len(table.columns),'headers':[cell.text for cell in table.rows[0].cells] if table.rows else []}
            for table in document.tables]}
    elif source.suffix.lower()=='.pdf' and loaded.get('parser')=='pdf':
        from pypdf import PdfReader
        from pypdf.generic import ContentStream
        reader=PdfReader(source)
        segments=rectangles=0
        for page in reader.pages:
            contents=page.get_contents()
            if contents is None:continue
            for _,operator in ContentStream(contents,reader).operations:
                segments+=operator==b'l';rectangles+=operator==b're'
        loaded['structure']={'pages':len(reader.pages),'line_segments':segments,'rectangles':rectangles,
                             'limitation':'绘图计数表示实际图形，不代表语义表格检测或视觉排版验收。'}
        import pdfplumber
        tables=[]
        with pdfplumber.open(source) as pdf:
            for page in pdf.pages[:20]:
                for table in page.find_tables()[:20]:
                    values=table.extract()
                    tables.append({'page':page.page_number,'rows':len(values),
                        'columns':max((len(row) for row in values),default=0),
                        'bbox':list(table.bbox),'headers':[(x or '')[:256] for x in values[0][:32]] if values else [],
                        'preview':[[(x or '')[:256] for x in row[:32]] for row in values[:5]]})
                page.close()
            loaded['structure'].update({'detected_grid_tables':tables,'table_scan_pages':min(20,len(pdf.pages)),
                'table_scan_partial':len(pdf.pages)>20,
                'limitation':'网格表格由 pdfplumber 根据实际几何结构和单元格文本检测；未检测到不代表不存在无边框或扫描表格。预览有范围限制；视觉效果和业务准确性仍需复核。'})
    return {**loaded,**workspace.describe(source)}


def carry_binary_artifacts(source,target,paths):
    copied=[]
    for path in dict.fromkeys(paths):
        file=source.path(path)
        if file.suffix.lower() not in {'.docx','.xlsx','.pdf'} or not file.is_file() or target.path(path).exists():continue
        if file.stat().st_size>8_000_000:raise ValueError('原任务文件超过8 MB修订转移限制')
        receipt=target.write_bytes(path,file.read_bytes())
        if receipt['sha256']!=source.describe(file)['sha256']:raise ValueError('原文件在转移期间发生变化')
        copied.append(receipt)
    return copied


def write_document(workspace,path,content):
    target=workspace.path(path)
    if target.suffix.lower() not in {'.docx','.pdf'}:
        raise ValueError('write_document 支持真正的 DOCX/PDF；Markdown 请使用 write_text')
    if not content.strip() or len(content.encode('utf-8'))>2_000_000:
        raise ValueError('文档内容不能为空，且不得超过 2 MB')
    if re.match(r'^\s*(?:<\?xml[^>]*>\s*)?<(?:w:document|w:body|html)(?:\s|>)',content,re.I):
        raise ValueError('请提供可供用户阅读的正文或Markdown标题段落，不要传入OOXML/XML/HTML文档代码；工具会创建真正的文件格式')
    if re.search(r'^[\s┌┐└┘├┤┬┴┼─━]+[─━]{3}[\s┌┐└┘├┤┬┴┼─━]*$',content,re.M):
        raise ValueError('不要用字符画伪造表格。请使用Markdown竖线表格并提供分隔行，DOCX/PDF工具会自动创建真正的表格。')
    stream=io.BytesIO()
    if target.suffix.lower()=='.docx':
        from docx import Document
        from docx.shared import Pt
        from docx.oxml.ns import qn
        document=Document()
        normal=document.styles['Normal']; normal.font.size=Pt(11)
        normal.font.name='Microsoft YaHei'; normal.element.rPr.rFonts.set(qn('w:eastAsia'),'Microsoft YaHei')
        def inline(paragraph,text):
            for part in re.split(r'(\*\*[^\n]+?\*\*|`[^`\n]+`)',text):
                if part.startswith('**') and part.endswith('**'):
                    paragraph.add_run(part[2:-2]).bold=True
                elif part.startswith('`') and part.endswith('`'):
                    paragraph.add_run(part[1:-1]).font.name='Consolas'
                else:paragraph.add_run(part)
        def cells(line):
            return [x.strip().replace(r'\|','|').replace('<br>','\n')
                    for x in re.split(r'(?<!\\)\|',line.strip().strip('|'))]
        def append_table(rows):
            table=document.add_table(rows=len(rows),cols=len(rows[0]));table.style='Table Grid'
            for ri,row in enumerate(rows):
                for ci,value in enumerate(row):
                    paragraph=table.cell(ri,ci).paragraphs[0];inline(paragraph,value)
                    if ri==0:
                        for run in paragraph.runs:run.bold=True
        lines=content.splitlines();index=0
        while index<len(lines):
            line=lines[index]
            if '\t' in line and index+1<len(lines) and '\t' in lines[index+1]:
                rows=[line.split('\t')];end=index+1
                while end<len(lines) and '\t' in lines[end] and len(lines[end].split('\t'))==len(rows[0]):
                    rows.append(lines[end].split('\t'));end+=1
                if len(rows)>1 and all(cell.strip() for cell in rows[0]):
                    append_table(rows);index=end;continue
            if (index+1<len(lines) and line.strip().startswith('|')
                    and len(cells(line))==len(cells(lines[index+1]))
                    and all(re.fullmatch(r':?-{3,}:?',x) for x in cells(lines[index+1]))):
                rows=[cells(line)];index+=2
                while index<len(lines) and lines[index].strip().startswith('|') and len(cells(lines[index]))==len(rows[0]):
                    rows.append(cells(lines[index]));index+=1
                append_table(rows)
                continue
            heading=re.match(r'^(#{1,6})\s+(.+)$',line)
            if re.fullmatch(r'\s*(?:-{3,}|\*{3,}|_{3,})\s*',line):
                index+=1;continue
            if heading:inline(document.add_heading('',level=min(len(heading[1]),4)),heading[2])
            elif line.startswith('- '):inline(document.add_paragraph(style='List Bullet'),line[2:])
            else:inline(document.add_paragraph(),line)
            index+=1
        document.save(stream)
    else:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        font='STSong-Light'
        if font not in pdfmetrics.getRegisteredFontNames():pdfmetrics.registerFont(UnicodeCIDFont(font))
        normal=ParagraphStyle('Text',fontName=font,fontSize=11,leading=17,wordWrap='CJK')
        heading=ParagraphStyle('Heading',parent=normal,fontSize=16,leading=23,spaceAfter=8)
        story=[]
        def rich(text):
            text=escape(text)
            text=re.sub(r'\*\*(.+?)\*\*',r'<b>\1</b>',text)
            return re.sub(r'`([^`]+)`',r'\1',text)
        def cells(line):return [x.strip() for x in line.strip().strip('|').split('|')]
        lines=content.splitlines();index=0
        while index<len(lines):
            line=lines[index]
            if (index+1<len(lines) and line.strip().startswith('|')
                    and len(cells(line))==len(cells(lines[index+1]))
                    and all(re.fullmatch(r':?-{3,}:?',x) for x in cells(lines[index+1]))):
                rows=[cells(line)];index+=2
                while index<len(lines) and lines[index].strip().startswith('|') and len(cells(lines[index]))==len(rows[0]):
                    rows.append(cells(lines[index]));index+=1
                table=Table([[Paragraph(rich(value),normal) for value in row] for row in rows],
                            colWidths=[(A4[0]-96)/len(rows[0])]*len(rows[0]),repeatRows=1,hAlign='LEFT')
                table.setStyle(TableStyle([('GRID',(0,0),(-1,-1),0.5,colors.HexColor('#CBD5E1')),
                    ('BACKGROUND',(0,0),(-1,0),colors.HexColor('#E8F0FE')),('VALIGN',(0,0),(-1,-1),'TOP'),
                    ('TOPPADDING',(0,0),(-1,-1),6),('BOTTOMPADDING',(0,0),(-1,-1),6)]))
                story.extend([table,Spacer(1,8)]);continue
            if re.fullmatch(r'\s*(?:-{3,}|\*{3,}|_{3,})\s*',line):
                index+=1;continue
            matched=re.match(r'^#{1,6}\s+(.+)$',line)
            story.append(Paragraph(rich(matched[1] if matched else line),heading if matched else normal) if line.strip() else Spacer(1,8))
            index+=1
        SimpleDocTemplate(stream,pagesize=A4,rightMargin=48,leftMargin=48,topMargin=48,bottomMargin=48).build(story)
    return workspace.write_bytes(path,stream.getvalue())


def write_spreadsheet(workspace,path,headers,rows,sheet_name='数据',replace_workbook=False):
    suffix=workspace.path(path).suffix.lower()
    if suffix not in {'.xlsx','.csv','.tsv'}:raise ValueError('表格必须使用 .xlsx、.csv 或 .tsv 扩展名')
    if not headers or len(set(headers))!=len(headers) or len(headers)>100 or len(rows)>10000:
        raise ValueError('表格需要有效列名，最多100列、10000行')
    normalized=[]
    for index,row in enumerate(rows,1):
        if isinstance(row,dict):
            missing=set(headers)-set(row);extra=set(row)-set(headers)
            if missing or extra:
                raise ValueError(f'rows第{index}行的列名不一致；缺少：{sorted(missing)}；多出：{sorted(extra)}。未知值显式填null；未修改现有文件。')
            row=[row[column] for column in headers]
        if len(row)!=len(headers):
            raise ValueError(f'rows第{index}行有{len(row)}列，headers要求{len(headers)}列。'
                             '可改用以表头为键的对象行来避免数列错位；缺失单元格显式填null，不要省略；未修改现有文件。')
        normalized.append(row)
    rows=normalized
    if suffix in {'.csv','.tsv'}:
        import csv
        stream=io.StringIO(newline='')
        writer=csv.writer(stream,delimiter='\t' if suffix=='.tsv' else ',',lineterminator='\n')
        writer.writerow(headers);writer.writerows(rows)
        content=stream.getvalue()
        if len(content.encode('utf-8'))>2_000_000:raise ValueError('文件超过工具的 2 MB 大小上限')
        return workspace.write(path,content)
    if not sheet_name or len(sheet_name)>31 or re.search(r'[\\/*?:\[\]]',sheet_name):raise ValueError('无效的工作表名称')
    from openpyxl import Workbook,load_workbook
    from openpyxl.styles import Font,PatternFill
    target=workspace.path(path)
    if target.is_file() and not replace_workbook:
        if target.stat().st_size>50_000_000:raise ValueError('现有工作簿超过50 MB更新上限')
        workbook=load_workbook(io.BytesIO(target.read_bytes()))
        existing=next((name for name in workbook.sheetnames if name.casefold()==sheet_name.casefold()),None)
        position=workbook.sheetnames.index(existing) if existing else len(workbook.sheetnames)
        if existing:workbook.remove(workbook[existing])
        sheet=workbook.create_sheet(sheet_name,position)
    else:
        workbook=Workbook();sheet=workbook.active;sheet.title=sheet_name
    for row in [headers,*rows]:
        sheet.append(row)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value,str):cell.data_type='s'
    for cell in sheet[1]:cell.font=Font(bold=True);cell.fill=PatternFill('solid',fgColor='E8F0FE')
    sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
    for column in sheet.columns:sheet.column_dimensions[column[0].column_letter].width=min(45,max(12,max(len(str(c.value or '')) for c in column)+2))
    names=workbook.sheetnames
    stream=io.BytesIO();workbook.save(stream);workbook.close()
    return {**workspace.write_bytes(path,stream.getvalue()),'sheet':sheet_name,'worksheets':names}


def document_tools(workspace):
    from langchain_core.tools import tool
    @tool('read_document')
    def read(path:str)->dict:
        '加载工作区文档的真实内容及来源和哈希。支持 PDF、DOCX、XLSX、HTML 和文本；扫描件或旧格式使用已配置的 MinerU。绝不能根据文件名推断内容。'
        result=read_document(workspace,path)
        full=result['text'];result['text']=full[:24000];result['truncated']=len(full)>24000
        return result
    @tool('write_document')
    def document(path:str,content:str)->dict:
        '根据供人阅读的文本创建真正的 DOCX/PDF。两种格式均会将带分隔行的 Markdown 竖线表格转换为原生表格，并应用标题和粗体格式。绝不要手绘 ASCII/Unicode 网格表格或提供 XML/文件包代码。read_document 返回原生 DOCX 表格数量和表头；不要根据扁平文本反复重新生成。PDF 独立生成，不是 Word 排版的精确转换。'
        return write_document(workspace,path,content)
    @tool('write_spreadsheet')
    def spreadsheet(path:str,headers:list[str],rows:list[list[str|int|float|None]|dict[str,str|int|float|None]],sheet_name:str='数据',replace_workbook:bool=False)->dict:
        '按 headers 和 rows 写入 XLSX、CSV 或 TSV，优先使用本工具生成表格。宽表优先用以表头为键的对象行，程序按headers排列；对象键必须完整匹配表头。也兼容相同列数的数组行。程序处理引号、分隔符和换行；0保留为0，未知值显式用null。CSV/TSV替换整个表；XLSX仅替换同名sheet_name，保留其他工作表；仅明确丢弃其他表时设置replace_workbook=true。公式文本不计算，请提供计算后的值。费用须区分已纳入、可选和待报价，保持来源单位；不要把可选项混入基础合计。'
        return write_spreadsheet(workspace,path,headers,rows,sheet_name,replace_workbook)
    document.metadata={'mutating':True};spreadsheet.metadata={'mutating':True};read.metadata={'readonly':True}
    return [read,document,spreadsheet]
