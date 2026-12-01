'与来源绑定的要求及提取事实的保守比较。'
from collections import defaultdict
from decimal import Decimal,InvalidOperation
import hashlib
import json
import unicodedata
from agent_harness.tasks.contracts import Finding


def requirement_sources(payload):
    values=[('history',payload.get('objective','')),('current',payload.get('current_request',''))]
    values += [('answer',item.get('answer','')) for item in payload.get('human_inputs',[])]
    return {f'R{index}':{'role':role,'text':text,'order':index}
            for index,(role,text) in enumerate(values,1) if text and str(text).strip()}


def requirement_version(payload):
    return hashlib.sha256(json.dumps({'sources':requirement_sources(payload),'checks':payload.get('frozen_checks',payload.get('checks',[])),
        'rubric':payload.get('rubric',''),'work_contract':payload.get('work_contract',{})},ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()


def _key(value):
    return ''.join(unicodedata.normalize('NFKC',str(value)).casefold().split())


def resolve_requirements(proposals,sources):
    entries=[]
    for item in proposals:
        item=item.model_dump() if hasattr(item,'model_dump') else dict(item)
        ref=item['source_ref'];quote=item['quote']
        if ref not in sources or not quote.strip() or quote not in sources[ref]['text']:
            raise ValueError('要求必须引用其真实用户来源：'+item.get('topic',''))
        if not item['topic'].strip():raise ValueError('要求需要稳定主题')
        entries.append({**item,'role':sources[ref]['role'],'_order':(sources[ref]['order'],sources[ref]['text'].rfind(quote))})
    active={};superseded=[]
    for entry in sorted(entries,key=lambda x:x['_order']):
        key=_key(entry['topic']);previous=active.get(key)
        if previous and previous['quote']!=entry['quote']:
            superseded.append({**previous,'replaced_by':entry['source_ref']})
        active[key]=entry
    clean=lambda item:{key:value for key,value in item.items() if not key.startswith('_')}
    return {'active':[clean(x) for x in active.values()],'superseded':[clean(x) for x in superseded],
            'coverage':'extracted_only; 原始用户指令和冻结检查仍是权威依据'}


def compare_facts(facts,refs):
    groups=defaultdict(list)
    for raw in facts:
        item=raw.model_dump() if hasattr(raw,'model_dump') else dict(raw)
        if not item['evidence_refs'] or any(ref not in refs for ref in item['evidence_refs']):
            raise ValueError('事实必须引用当前交付物证据')
        if item['assertion']!='current' or item['value']=='unknown':continue
        group=tuple(_key(item[key]) for key in ('entity','attribute','scope','version','kind','unit'))
        if not group[0] or not group[1]:raise ValueError('事实需要实体和属性')
        groups[group].append(item)
    conflicts=[]
    for values in groups.values():
        for index,left in enumerate(values):
            for right in values[index+1:]:
                a,b=left['value'],right['value']
                conflict=False
                if left['kind']=='state':
                    conflict={a,b}=={'pending','completed'}
                elif left['kind']=='number':
                    try:conflict=Decimal(a)!=Decimal(b) and Decimal(a).is_finite() and Decimal(b).is_finite()
                    except InvalidOperation:raise ValueError('数值事实需要明确的十进制值')
                if conflict:
                    selected=list(dict.fromkeys([*left['evidence_refs'],*right['evidence_refs']]))
                    conflicts.append(Finding(check='内容一致性：'+left['entity']+'／'+left['attribute'],passed=False,
                        evidence='；'.join(refs[ref]['path']+'：'+refs[ref]['text'] for ref in selected),
                        feedback='同一事项、属性和适用范围存在不同的当前陈述，请核实并统一相关内容。'))
    return conflicts
