"""保留冻结原文，构建有明确用户依据的数值覆盖视图。"""
import csv
import io
import json
import re
import hashlib
from copy import deepcopy
from decimal import Decimal
from pydantic import Field
from agent_harness.tasks.contracts import Strict


class SourceUpdate(Strict):
    table: str = Field(min_length=1,max_length=240,description='原始CSV/TSV来源路径，不是输出或历史草稿')
    column: str = Field(min_length=1,max_length=120,description='实际存在的待变更数值列名')
    where: dict[str,str] = Field(min_length=1,max_length=5,description='用实际列名和原值精确定位一行，不使用SQL或通配符')
    value: str = Field(pattern=r'^-?\d+(?:\.\d+)?$',max_length=40,description='本次用户明确确认的新数值，不推测或自动填零')
    value_source: str = Field(default='',max_length=400,description='数值来自附件时填写冻结来源路径::唯一文本锚点；CSV/TSV用路径::R1.实际列名，R1指第1条数据记录。用户原话直接给数值时留空。')
    quote: str = Field(default='',max_length=1500)
    source_id: str | None = None


def _table(inputs,path):
    if (path not in inputs or not path.lower().endswith(('.csv','.tsv'))
            or path.startswith(('prior-drafts/','prior-output/','current-sources/'))):
        raise ValueError('数值覆盖必须指向冻结原始表格')
    reader=csv.DictReader(io.StringIO(inputs[path]),delimiter='\t' if path.lower().endswith('.tsv') else ',',strict=True)
    columns=reader.fieldnames or []
    if not columns or len(set(columns))!=len(columns):raise ValueError('来源表头无效')
    rows=[]
    for row in reader:
        if len(rows)>=10000 or None in row or None in row.values():raise ValueError('来源表格不完整或超过覆盖预算')
        rows.append(row)
    return columns,rows


def _cell(columns,rows,item):
    if item['column'] not in columns or not set(item['where']).issubset(columns):
        raise ValueError('数值覆盖引用了不存在的来源列')
    found=[i for i,row in enumerate(rows) if all(row[k]==v for k,v in item['where'].items())]
    if len(found)!=1:raise ValueError('数值覆盖必须精确匹配一行，不能扩大范围')
    return found[0]


def _value_evidence(inputs,item,ignore_columns=()):
    from agent_harness.tasks.bound_constraints import ValueLocation,located_values,scalar
    reference=item.get('value_source','')
    if '::' not in reference:raise ValueError('附件数值需要文件路径::明确位置')
    path,anchor=reference.split('::',1)
    if path not in inputs or path.casefold().startswith(('prior-drafts/','prior-output/','current-sources/')):
        raise ValueError('数值依据必须是冻结原始资料，不能使用生成稿')
    if path.lower().endswith(('.csv','.tsv')):
        match=re.fullmatch(r'R([1-9]\d*)\.(.+)',anchor)
        if not match:raise ValueError('表格数值依据须为R记录序号.实际列名')
        columns,rows=_table(inputs,path);index=int(match[1])-1;column=match[2]
        if index>=len(rows) or column not in columns:raise ValueError('数值依据记录或列不存在')
        row=rows[index]
        identity={key:value for key,value in item['where'].items() if key!=item['column'] and key not in ignore_columns}
        original_headers,original_rows=_table(inputs,item['table'])
        original=original_rows[_cell(original_headers,original_rows,item)]
        for key in set(original_headers)&set(columns):
            name=key.casefold()
            stable=(name!='source_id' and name.endswith('_id') or name in {'id','编号','编码','item','sku','项目','物料编码','year','年度','month','月份','period','期间',
                'currency','币种','price_unit','unit','计价单位','单位'})
            if stable and key!=item['column'] and key not in ignore_columns:identity.setdefault(key,original[key])
        if not identity and any(key!=item['column'] and key in ignore_columns for key in item['where']):
            raise ValueError('来源定位需保留编号、项目或期间等稳定对象字段，不能仅用本轮一起变化的计价条件识别对象')
        mismatch=[key for key,value in identity.items() if row.get(key)!=value]
        if mismatch:raise ValueError('新报价记录与待更新对象不一致；不匹配的对象字段：'+', '.join(mismatch))
        value=scalar(row[column],ValueLocation(scope='user',kind='number'))
    else:
        location=ValueLocation(scope='source',path=path,anchor=anchor,kind='number')
        # 完整原文短语可含数值；不能越过短语中的32误读下一项20。
        numbers=re.findall(r'(?<![\d.])-?\d+(?:\.\d+)?(?![\d.])',anchor)
        if numbers:
            if len(numbers)!=1 or inputs[path].count(anchor)!=1:raise ValueError('数值原文短语不唯一或包含多个数值')
            value=Decimal(numbers[0])
        else:value=located_values(location,None,None,'',inputs)[0]
    if value!=Decimal(item['value']):raise ValueError('新数值与冻结资料中的实际值不一致')
    return hashlib.sha256(inputs[path].encode('utf-8')).hexdigest()


def _unique_value_source(inputs,item,generated,ignore_columns=()):
    """补齐唯一可验证的位置，不猜值、不选冲突来源；模型仍负责业务变更提议。"""
    matches=[]
    anchors=[v for k,v in item['where'].items() if k!=item['column'] and k.casefold() not in
             {'unit','单位','计量单位','status','状态'} and not re.fullmatch(r'-?\d+(?:\.\d+)?',v)]
    for path,text in inputs.items():
        if path.casefold() in generated or path.casefold().startswith(('prior-output/','prior-drafts/','current-sources/')):continue
        references=[]
        if path.lower().endswith(('.csv','.tsv')):
            try:
                columns,rows=_table(inputs,path)
                if item['column'] in columns:
                    references=[f'{path}::R{i+1}.{item["column"]}' for i,row in enumerate(rows)
                        if all(row.get(k)==v for k,v in item['where'].items() if k!=item['column'] and k not in ignore_columns)]
            except ValueError:continue
        elif len(text)<=8_000_000:
            references=[path+'::'+anchor for anchor in anchors if len(anchor)>=2 and text.count(anchor)==1]
        for reference in references:
            try:_value_evidence(inputs,{**item,'value_source':reference},ignore_columns)
            except ValueError:continue
            matches.append(reference)
    # 同一文件多个不同对象都匹配仍有歧义，不自行挑选。
    matches=list(dict.fromkeys(matches))
    if len(matches)!=1:raise ValueError(f"新数值缺少唯一可验证的来源位置：{item['table']}::{item['column']}，有效候选{len(matches)}处；需要选择同一对象与期间的明确数值依据")
    return matches[0]


def _changed_columns(inputs,items,tables):
    groups={}
    for item in items:
        path=item['table']
        if path not in tables:tables[path]=_table(inputs,path)
        columns,rows=tables[path];index=_cell(columns,rows,item)
        groups.setdefault((path,index),set()).add(item['column'])
    return groups


def separate_quote_versions(proposals,validated,request,inputs):
    """比较新版报价不等于把其数字塞入旧版；只调整已通过来源验证的模型中间建议。"""
    if not re.search('比较|对比|评审',request):return proposals,[]
    from pathlib import PurePosixPath
    tables={};dropped=set()
    def key(item):
        path=item['table']
        if path not in tables:tables[path]=_table(inputs,path)
        return path,_cell(*tables[path],item),item['column']
    versions={'quote_version','报价版本','版本号','version'}
    for item in validated.get('source_updates',[]):
        if item.get('revision')!=validated.get('revision'):continue
        path=item['table'];name=PurePosixPath(path.replace('\\','/')).name
        if re.search(r'(?:修改|改写|更改|覆盖|更新)[^，,。\n]{0,12}'+re.escape(name),request):continue
        if re.search(re.escape(name)+r'[^，,。\n]{0,12}(?:修改|改写|更改|覆盖|改为|改成)',request):continue
        match=re.fullmatch(r'(.+\.csv|.+\.tsv)::R([1-9]\d*)\.(.+)',item.get('value_source',''),re.I)
        if not match:continue
        source,record,_=match.groups()
        left_headers,left_rows=_table(inputs,path);right_headers,right_rows=_table(inputs,source)
        left=set(left_headers)&versions;right=set(right_headers)&versions
        if len(left)!=1 or len(right)!=1:continue
        old=left_rows[_cell(left_headers,left_rows,item)][next(iter(left))].strip()
        new=right_rows[int(record)-1][next(iter(right))].strip()
        if old and new and old!=new:dropped.add(key(item))
    retained=[item for item in proposals if key(item) not in dropped]
    note=['新旧报价版本不同，已保留两个来源分别比较；未将新版数值覆盖旧版生效数据。原始比较要求继续执行和复核。'] if dropped else []
    return retained,note


def effective_inputs(inputs,contract,*,validate_evidence=True):
    result=dict(inputs);tables={};changed={};seen=set()
    groups=_changed_columns(inputs,contract.get('source_updates',[]),tables)
    for item in contract.get('source_updates',[]):
        path=item['table']
        if path not in tables:tables[path]=_table(inputs,path)
        columns,rows=tables[path];index=_cell(columns,rows,item)
        cell=(path,index,item['column'])
        if cell in seen:raise ValueError('多个生效覆盖指向同一单元格')
        seen.add(cell)
        if rows[index][item['column']]!=item['base_value']:
            raise ValueError('来源基准已变化，不能沿用旧覆盖')
        if validate_evidence and item.get('value_source'):
            if _value_evidence(inputs,item,groups[(path,index)])!=item.get('value_source_sha256'):
                raise ValueError('数值依据文件已变化，需要明确重新绑定')
        if path not in changed:changed[path]=deepcopy(rows)
        changed[path][index][item['column']]=item['value']
    for path,(columns,rows) in tables.items():
        out=io.StringIO();writer=csv.DictWriter(out,columns,delimiter='\t' if path.lower().endswith('.tsv') else ',',lineterminator='\n')
        writer.writeheader();writer.writerows(changed[path]);result[path]=out.getvalue()
    return result


def merge_source_updates(previous,proposals,request,inputs,revision,*,generated_paths=()):
    tables={}
    def identity(item):
        if inputs is None:return json.dumps([item['table'],item['column'],item['where']],sort_keys=True,ensure_ascii=False)
        path=item['table']
        if path not in tables:tables[path]=_table(inputs,path)
        columns,rows=tables[path]
        return (path,item['column'],_cell(columns,rows,item))
    active={identity(v):deepcopy(v) for v in previous.get('source_updates',[])}
    retired=deepcopy(previous.get('superseded_source_updates',[]))
    if not proposals:
        if inputs is not None:effective_inputs(inputs,previous)
        return list(active.values()),retired
    if inputs is None:raise ValueError('缺少冻结来源，不能接受数值覆盖')
    # 基准始终验证；旧证据仅在同一单元格得到本次明确重新绑定后才可替换。
    effective_inputs(inputs,previous,validate_evidence=False)
    groups=_changed_columns(inputs,[*active.values(),*(SourceUpdate.model_validate(raw).model_dump() for raw in proposals)],tables)
    current_ids=set()
    for raw in proposals:
        item=SourceUpdate.model_validate(raw).model_dump()
        generated={p.casefold() for p in [*generated_paths,*previous.get('files',{})]}
        if item['table'].casefold() in generated:raise ValueError('生成表格不能作为原始来源进行覆盖')
        key=identity(item);old=active.get(key)
        columns,rows=tables[item['table']];ignore_columns=groups[(item['table'],_cell(columns,rows,item))]
        if old and Decimal(old['value'])==Decimal(item['value']):
            try:
                proof_unchanged=(not old.get('value_source') or _value_evidence(inputs,old,ignore_columns)==old.get('value_source_sha256'))
            except ValueError:proof_unchanged=False
            if proof_unchanged:
                # 模型重述不等于用户再次确认；保留原依据、版本和哈希。
                continue
        numbers=re.findall(r'(?<![\d.])-?\d+(?:\.\d+)?(?![\d.])',item['quote'])
        if not item['quote'] or item['quote'] not in request:
            raise ValueError('新数值必须有本次用户原话的明确依据')
        proof={}
        if not item['value_source'] and Decimal(item['value']) not in {Decimal(n) for n in numbers}:
            item['value_source']=_unique_value_source(inputs,item,generated,ignore_columns)
        if item['value_source']:
            path=item['value_source'].split('::',1)[0]
            if path.casefold() in generated:raise ValueError('生成稿不能成为原始数值依据')
            if re.search(r'不要|别|不得|禁止|不再|do not|don.t',item['quote'],re.I):
                raise ValueError('否定指令不能授权更新来源数值')
            try:proof['value_source_sha256']=_value_evidence(inputs,item,ignore_columns)
            except ValueError:
                # 同一真实附件内仅纠正不精确的位置；不能换文件、猜数或借生成稿补证据。
                if path not in inputs:raise
                item['value_source']=_unique_value_source({path:inputs[path]},item,generated,ignore_columns)
                proof['value_source_sha256']=_value_evidence(inputs,item,ignore_columns)
        elif Decimal(item['value']) not in {Decimal(n) for n in numbers}:
            raise ValueError(f"来源更新 {item['table']}::{item['column']}={item['value']} 未找到用户原话中的数值；若按附件报价更新，必须填写value_source=实际附件路径::数值前的唯一文本锚点，不得省略依据或改回旧价")
        if key in current_ids:raise ValueError('同一来源单元格不能在本轮重复更新')
        current_ids.add(key)
        columns,rows=_table(inputs,item['table']);index=_cell(columns,rows,item)
        if old:retired.append({**old,'superseded_in':revision})
        active[key]={**item,**proof,'base_value':rows[index][item['column']],'revision':revision}
    effective_inputs(inputs,{'source_updates':list(active.values())})
    return list(active.values()),retired


def effective_source_paths(contract):
    return {item['table']:'current-sources/'+item['table'] for item in contract.get('source_updates',[])}
