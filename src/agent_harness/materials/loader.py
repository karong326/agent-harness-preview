'按文件格式加载资料；复杂文档解析复用 MedEvidence 适配器。'
import json
from datetime import date, datetime
from pathlib import Path
from unicodedata import category

TEXT_SUFFIXES = {'.txt', '.md', '.csv', '.tsv', '.json', '.yaml', '.yml', '.xml', '.log'}
REMOTE_SUFFIXES = {'.pdf', '.doc', '.docx', '.ppt', '.pptx', '.xls', '.html', '.htm'}
SUPPORTED_SUFFIXES = TEXT_SUFFIXES | REMOTE_SUFFIXES | {'.xlsx'}
MAX_PARSED_BYTES = 8_000_000


def _local_document(path):
    if path.suffix.lower()=='.docx':
        from docx import Document
        from docx.table import Table
        with __import__('zipfile').ZipFile(path) as archive:
            if sum(item.file_size for item in archive.infolist())>200_000_000:
                raise ValueError('文档解压内容超过200 MB')
        document=Document(path);parts=[]
        for block in document.iter_inner_content():
            if isinstance(block,Table):
                rows=[[cell.text.replace('|',r'\|').replace('\n','<br>') for cell in row.cells] for row in block.rows]
                if rows:
                    parts.append('')
                    parts.append('| '+' | '.join(rows[0])+' |')
                    parts.append('| '+' | '.join('---' for _ in rows[0])+' |')
                    parts.extend('| '+' | '.join(row)+' |' for row in rows[1:])
                    parts.append('')
            else: parts.append(block.text)
        return '\n'.join(parts),'docx'
    if path.suffix.lower()=='.pdf':
        from pypdf import PdfReader
        reader=PdfReader(path)
        if reader.is_encrypted:raise ValueError('文档受密码保护')
        if len(reader.pages)>500:raise ValueError('本地PDF加载最多500页，请拆分资料')
        parts=[f'\n[第 {index+1} 页]\n'+(page.extract_text() or '') for index,page in enumerate(reader.pages)]
        if not any((page.extract_text() or '').strip() for page in reader.pages):return '', 'pdf'
        return '\n'.join(parts),'pdf'
    if path.suffix.lower() in {'.html','.htm'}:
        from trafilatura import extract
        return extract(path.read_bytes(),include_tables=True,include_links=True) or '', 'html'
    return '', ''


def _spreadsheet(path):
    from zipfile import ZipFile
    with ZipFile(path) as archive:
        if sum(item.file_size for item in archive.infolist()) > 200_000_000:
            raise ValueError('表格解压内容超过 200 MB，请拆分后添加')
    from openpyxl import load_workbook
    formulas = load_workbook(path, read_only=True, data_only=False)
    cached = load_workbook(path, read_only=True, data_only=True)
    sheets = []; count = 0
    try:
        for sheet, values in zip(formulas.worksheets, cached.worksheets):
            if (sheet.max_row or 0) * (sheet.max_column or 0) + count > 200_000:
                raise ValueError("表格超过 200000 单元格解析上限，请拆分后添加")
            cells = []
            for row, cache_row in zip(sheet.iter_rows(), values.iter_rows()):
                count += len(row)
                if count > 200_000:
                    raise ValueError('表格超过 200000 单元格解析上限，请拆分后添加')
                for cell, cache in zip(row, cache_row):
                    if cell.value is None: continue
                    value = cell.value
                    item = {'address': cell.coordinate, 'number_format': cell.number_format}
                    if cell.data_type == 'f':
                        item.update(formula=value, cached_value=cache.value)
                    else:
                        item['value'] = value
                    cells.append(item)
            sheets.append({'name': sheet.title, 'cells': cells})
        return json.dumps({'sheets': sheets,
            'warning':'公式未重新计算；cached_value 为 null 表示缺少缓存结果，不能当作零。'},
            ensure_ascii=False, default=lambda value: value.isoformat() if isinstance(value,(date,datetime)) else str(value))
    finally:
        formulas.close(); cached.close()


def load_material(path: Path, token: str, *, remote=None):
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError('不支持此文件格式')
    if suffix in TEXT_SUFFIXES:
        try: text = path.read_bytes().decode('utf-8-sig')
        except UnicodeDecodeError: raise ValueError('文本不是有效的 UTF-8 编码，请转换编码后添加') from None
        if '\0' in text: raise ValueError('文本中包含二进制内容')
        parser = 'text'; extension = ''
    elif suffix == '.xlsx':
        text = _spreadsheet(path); parser = 'xlsx'; extension = '.json'
    else:
        text=''; parser=''
        if remote is None and suffix in {'.docx','.pdf','.html','.htm'}:
            try:text,parser=_local_document(path)
            except (ValueError, OSError, __import__('zipfile').BadZipFile):
                if not token:raise ValueError('本地文档解析失败；MinerU 尚未配置，不能继续解析') from None
        if text.strip():
            extension='.md'
        else:
            if not token: raise ValueError('MinerU 尚未配置，暂不能解析此类文档')
            if remote is None:
                from agent_harness.materials.mineru_loader import MinerUClient
                remote = lambda source, credential: MinerUClient(credential).parse(source)
            text = remote(path, token); parser = 'mineru'; extension = '.md'
    text = ''.join(c for c in text if c in '\n\r\t' or category(c) != 'Cc')
    if not text.strip(): raise ValueError('没有解析到可用内容，请检查文档是否为空或受密码保护')
    if len(text.encode('utf-8')) > MAX_PARSED_BYTES:
        raise ValueError('解析内容超过 8 MB，请拆分资料后添加；未静默截断')
    return {'text': text, 'parser': parser, 'input_path': path.name + extension}
