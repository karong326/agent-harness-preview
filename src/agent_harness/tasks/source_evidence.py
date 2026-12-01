"""从冻结来源提取可定位的值状态；不推断业务口径或授权。

零值与空值是不同的来源事实。此索引供执行与复核共同使用，
不能单凭索引证明成果正确，也不能覆盖用户后续的明确修改。
"""
from collections import Counter,deque
import csv
import hashlib
import io
import re
from decimal import Decimal, InvalidOperation


def pricing_floors(inputs,*,max_rows=30,max_records=10000,include_nonbinding=False):
    """计算明确列出的最低采购量，不替用户选报价版本、税率或业务周期。"""
    result={'rows':[],'complete':True,'errors':[]}
    aliases=[{'quantity','数量'},{'unit_price','单价'},{'minimum_quantity','最低购买量','最低采购量'}]
    for path,text in inputs.items():
        if not path.lower().endswith(('.csv','.tsv')) or path.startswith(('prior-output/','prior-drafts/','current-sources/')):continue
        pending=[];regular=[]
        try:
            reader=csv.DictReader(io.StringIO(text),delimiter='\t' if path.endswith('.tsv') else ',',strict=True)
            headers=reader.fieldnames or []
            selected=[set(headers)&group for group in aliases]
            if not all(len(group)==1 for group in selected):continue
            if len(set(headers))!=len(headers):raise ValueError('重复列名')
            columns=[next(iter(group)) for group in selected]
            for record,row in enumerate(reader,1):
                if record>max_records:raise ValueError('超过行数预算')
                if None in row or None in row.values():raise ValueError('列数不完整')
                quantity,price,minimum=[Decimal(row[column]) for column in columns]
                if any(not v.is_finite() or v<0 for v in (quantity,price,minimum)):raise ValueError('数值无效')
                if minimum<=quantity and not include_nonbinding:continue
                billed=max(minimum,quantity)
                evidence={'path':path,'line':record+1,'source':{k:v[:160] for k,v in row.items()},
                    'billable_quantity':format(billed,'f'),'amount':format(billed*price,'f'),
                    'calculation':'按max(实际需求量,明确最低购买量)乘单价计费，未推定税率、报价批准状态或采用周期'}
                if minimum>quantity:pending.append(evidence)
                elif len(regular)<max_rows:regular.append(evidence)
                else:result['complete']=False
                if len(result['rows'])+len(pending)>max_rows:raise ValueError('超过证据条数预算')
            if len(regular)>max_rows-len(result['rows'])-len(pending):result['complete']=False
            pending.extend(regular[:max_rows-len(result['rows'])-len(pending)])
            result['rows'].extend(pending)
        except (csv.Error,ValueError,InvalidOperation):
            result['complete']=False;result['errors'].append({'path':path,'reason':'价格来源不完整或超过预算，未采用该文件的部分计算'})
    return result


def update_candidates(inputs,request,*,budget=6000,max_rows=40):
    """给变更规划提供可定位行，小表完整提供，大表按当前对象选择。"""
    result={};remaining=max_rows
    for path,content in inputs.items():
        if remaining<=0 or budget<=0:break
        if not path.lower().endswith(('.csv','.tsv')) or path.startswith(('prior-output/','prior-drafts/','current-sources/')):continue
        try:
            reader=csv.DictReader(io.StringIO(content),delimiter='\t' if path.lower().endswith('.tsv') else ',',strict=True)
            rows=[];complete=True
            for index,row in enumerate(reader):
                if index>=10000:complete=False;break
                if None in row or None in row.values():raise ValueError('来源列不完整')
                rows.append((index+2,row))
            small=complete and len(rows)<=20;selected=[]
            for line,row in rows:
                if not small and not any(2<=len(value)<=80 and value in request and not re.fullmatch(r'[\d.\-]+',value) for value in row.values()):continue
                values={k:v[:200] for k,v in row.items()};size=sum(len(k)+len(v) for k,v in values.items())
                if size>budget or remaining<=0:complete=False;break
                selected.append({'line':line,'values':values});budget-=size;remaining-=1
            if selected:result[path]={'rows':selected,'complete':complete and len(selected)==len(rows)}
        except (csv.Error,ValueError,TypeError):continue
    return result


def source_passages(inputs, *, focus='', budget=6000):
    '从冻结正文检索可定位原文。仅是有界证据选取，不是完整覆盖或语义结论。'
    identifier = r'(?<![A-Za-z0-9])[A-Za-z]{1,12}\d{2,}(?![A-Za-z0-9])'
    identifiers = set(re.findall(identifier, focus))
    candidates = []
    for path, content in inputs.items():
        if not path.lower().endswith(('.md', '.txt')) or path.startswith(('prior-output/', 'prior-drafts/')):
            continue
        digest = hashlib.sha256(content.encode('utf-8')).hexdigest()
        seen = set()
        for line, text in enumerate(content.splitlines(), 1):
            if line > 10000:
                break
            text = text.strip()
            if not text or text in seen:
                continue
            seen.add(text)
            # 对过长单行分片，保留原行号；不让某一段吞没全部证据预算。
            for offset in range(0, len(text), 800):
                fragment = text[offset:offset + 800]
                matched = identifiers & set(re.findall(identifier, fragment))
                candidates.append((len(matched), {'path': path, 'line': line,
                    'offset': offset, 'sha256': digest, 'text': fragment}))
        if len(candidates) >= 10000:
            break
    selected = []
    for _, item in sorted(candidates, key=lambda value: value[0], reverse=True):
        if len(item['text']) > budget:
            continue
        selected.append(item)
        budget -= len(item['text'])
        if budget <= 0 or len(selected) >= 40:
            break
    return selected


def table_catalog(inputs, *, max_records=10000):
    '扫描完整冻结表，提供行数、低基数分类及末尾预览；不代替业务查询。'
    result=[]
    for path,content in inputs.items():
        if not path.lower().endswith(('.csv','.tsv')) or path.startswith(('prior-output/','prior-drafts/')):continue
        if len(result)>=20:break
        entry={'path':path,'records':0,'complete':True};result.append(entry)
        try:
            reader=csv.reader(io.StringIO(content),delimiter='\t' if path.lower().endswith('.tsv') else ',',strict=True)
            columns=next(reader)
            if not columns or len(set(columns))!=len(columns):raise ValueError('列名无效')
            entry['columns']=columns[:32];counts={key:Counter() for key in columns[:12]};tail=deque(maxlen=2)
            for row in reader:
                if not row:continue
                if len(row)!=len(columns):raise ValueError('列数不一致')
                if entry['records']>=max_records:entry['complete']=False;break
                entry['records']+=1
                tail.append({key:value[:160] for key,value in zip(columns[:8],row[:8])})
                for key,value in zip(columns[:12],row[:12]):
                    counter=counts.get(key)
                    if counter is None:continue
                    try:Decimal(value);numeric=True
                    except InvalidOperation:numeric=False
                    if numeric or len(value)>80:counts.pop(key,None);continue
                    counter[value]+=1
                    if len(counter)>12:counts.pop(key,None)
            entry['counts']={key:dict(value) for key,value in counts.items() if value and len(value)<entry['records']}
            entry['tail']=list(tail) if entry['records']>100 else []
        except (csv.Error,ValueError,StopIteration):
            entry.update(complete=False,error='来源无法可靠解析');entry.pop('counts',None);entry.pop('tail',None)
    return result


def source_evidence(inputs, *, max_cells=100, max_records=10000):
    tables = []
    remaining = max_cells
    for path, content in inputs.items():
        if not path.lower().endswith(('.csv', '.tsv')) or path.startswith(('prior-output/', 'prior-drafts/')):
            continue
        if len(tables) >= 20:
            return {'tables': tables, 'complete': False}
        table = {'path': path, 'sha256': hashlib.sha256(content.encode('utf-8')).hexdigest(),
                 'cells': [], 'complete': True}
        tables.append(table)
        try:
            reader = csv.reader(io.StringIO(content), delimiter='\t' if path.lower().endswith('.tsv') else ',', strict=True)
            headers = next(reader)
            if not headers or len(set(headers)) != len(headers):
                raise ValueError('列名为空或重复')
            for record, row in enumerate(reader, 1):
                if record > max_records:
                    table['complete'] = False
                    break
                if not row:
                    continue
                if len(row) != len(headers):
                    raise ValueError('列数不一致')
                for index, raw in enumerate(row):
                    state = 'blank' if not raw.strip() else None
                    if state is None:
                        try:
                            value = Decimal(raw.strip())
                            if value.is_finite() and value == 0:
                                state = 'zero'
                        except InvalidOperation:
                            pass
                    if state is None:
                        continue
                    if remaining <= 0:
                        table['complete'] = False
                        break
                    table['cells'].append({'record': record, 'column': headers[index],
                        'column_index': index, 'state': state, 'raw': raw,
                        'identity': {headers[0]: row[0]}})
                    remaining -= 1
                if not table['complete']:
                    break
        except (csv.Error, ValueError, StopIteration):
            remaining += len(table['cells'])
            table.update(cells=[], complete=False, error='来源表无法可靠解析，不使用部分结果作为事实。')
    return {'tables': tables, 'complete': all(table['complete'] for table in tables)}


def missing_source_units(inputs, content, path):
    """定位明确保留的明细行中丢失的计量单位；不推断换算、聚合或模糊行映射。"""
    unit_headers={'unit','单位','计量单位'}
    def rows(text,name):
        if len(text)>8_000_000:return []
        reader=csv.reader(io.StringIO(text),delimiter='\t' if name.lower().endswith('.tsv') else ',',strict=True)
        header=next(reader,[])
        units=[i for i,h in enumerate(header) if h.strip().lower() in unit_headers]
        if len(units)!=1 or units[0]==0:return []
        result=[]
        for index,row in enumerate(reader,1):
            if index>10000:return []
            if not row:continue
            if len(row)!=len(header):return []
            result.append((row[0].strip(),row[units[0]].strip(),index+1))
        return result
    candidates={}
    try:
        for name,text in inputs.items():
            if not name.lower().endswith(('.csv','.tsv')) or name.startswith(('prior-output/','prior-drafts/')):continue
            for key,unit,line in rows(text,name):
                if key:candidates.setdefault(key,[]).append((unit,name,line))
        output=rows(content,path)
        counts=Counter(key for key,_,_ in output)
        gaps=[]
        for key,unit,line in output:
            source=candidates.get(key,[])
            if not unit and counts[key]==1 and len(source)==1 and source[0][0]:
                expected,name,source_line=source[0]
                gaps.append({'item':key,'expected_unit':expected,'source':name,'source_line':source_line,'artifact':path,'artifact_line':line})
        return gaps
    except (csv.Error,ValueError):
        return []  # 格式错误由现有结构检查处理，不能用部分行推断。
