'版本化的用户义务及每次修订可强制执行的交付物边界。\n\n模型提出解释；仅本模块可以合并或终止义务。\n输入文档和模型报告绝不成为授权来源。\n'
import hashlib
import json
import os
import tempfile
import unicodedata
import re
from copy import deepcopy
from typing import Literal
from pydantic import Field
from agent_harness.tasks.contracts import Strict, Finding
from agent_harness.tasks.effective_sources import SourceUpdate
from agent_harness.tasks.bound_constraints import BoundConstraint


class RequirementDelta(Strict):
    topic: str = Field(min_length=1, max_length=160)
    quote: str = Field(default='', max_length=1500)
    source_id: str | None = None
    replaces: list[str] = Field(default_factory=list, max_length=30)


class FileChange(Strict):
    path: str = Field(min_length=1, max_length=240)
    mode: Literal['modify', 'preserve', 'create']
    quote: str = Field(default='', max_length=1500)
    source_id: str | None = None
    independent: bool = Field(default=False,description='用户要求另存独立新文件时为true，不能复用已有安排或报告的文件路径')


class ContractDelta(Strict):
    requirements: list[RequirementDelta] = Field(min_length=1, max_length=60)
    file_changes: list[FileChange] = Field(default_factory=list, max_length=30)
    source_updates: list[SourceUpdate] = Field(default_factory=list,max_length=20)
    constraints: list[BoundConstraint] = Field(default_factory=list,max_length=30)
    deferred_checks: list[str] = Field(default_factory=list,max_length=30,description='仅后端填写：未能可靠编译的自动检查建议，仍需按原始业务要求进行内容复核')


def user_sources(request,previous=None):
    '为精确用户文本片段编号；不允许模型改写、模糊匹配或推断。'
    parts=[x.group(0).strip() for x in re.finditer(r'[^\n。！？；，]+[。！？；，]?',request)]
    catalog={f'U{index}':part for index,part in enumerate(parts,1) if part}
    # 恢复的需求接收内容可能再次包含完整的早前用户指令。
    # 仅当该稳定 ID 所属的精确引文出现在本次请求中时，才允许使用。
    for entry in (previous or {}).get('active',[]):
        if entry.get('quote') and entry['quote'] in request:
            catalog[entry['id']]=entry['quote']
    return catalog


def bind_sources(proposal,request,previous=None):
    catalog=user_sources(request,previous)
    value=deepcopy(proposal.model_dump() if hasattr(proposal,'model_dump') else proposal)
    for group in ('requirements','file_changes','source_updates','constraints'):
        for item in value.get(group,[]):
            key=item.get('source_id')
            if key is not None:
                if key not in catalog:raise ValueError('未知的当前用户来源：'+key)
                item['quote']=catalog[key]
    return value


def compile_model_contract(proposal,request,previous,existing_paths,source_inputs,*,request_date=None):
    """模型的自动检查是建议；只有有来源且可执行的条件才能约束业务。"""
    from agent_harness.tasks.bound_constraints import expand_compact_constraints,located_values
    from agent_harness.tasks.effective_sources import effective_inputs
    from agent_harness.conversations.task_requirements import artifact_path
    value=deepcopy(proposal);suggestions=value.pop('constraints',[])
    value.pop('deferred_checks',None)
    value=bind_sources(value,request,previous)
    if not (previous or {}).get('active'):
        # A first contract has no prior obligation the model can replace.
        for item in value.get('requirements', []):
            item.pop('replaces', None)
    from agent_harness.tasks.file_scope import quote_file_targets
    changes=[];scope_notes=[]
    for change in value.get('file_changes',[]):
        quote=change.get('quote','')
        path=change.get('path')
        if change.get('mode')=='preserve' and path in existing_paths:
            # 保留已存在的独立文件不是再次“新建独立文件”。
            # 仅清理本次创建意图；原文件的独立交付标记由merge继续保留。
            change['independent']=False
        if change.get('mode')=='write':
            change['mode']='modify' if path in existing_paths else 'create'
            if (path in existing_paths and change.get('independent')
                and not re.search(r'另存|新建|新文件|新的|独立|副本|单独|备份|旧版',quote)):
                change['independent']=False
        elif (change.get('mode')=='modify' and path not in existing_paths
              and (previous or {}).get('files',{}).get(path,{}).get('mode')=='create'):
            change['mode']='create'  # 兼容旧模式：已声明但尚未生成的产物。
        targets=quote_file_targets(quote,existing_paths)
        if (change.get('path') in existing_paths and change.get('mode') in {'modify','create'}
            and targets is not None and change['path'] not in targets):
            scope_notes.append('文件范围：'+change['path']+' 的引文仅指向 '+ '、'.join(sorted(targets))+'；未授权改写，按原样保留。')
            continue
        if (change.get('mode')=='create' and change.get('path') in existing_paths
            and re.search(r'更新|修改|调整|补|增加|加上|改|放一起|写清|写明|整理|汇总',quote)
            and not re.search(r'不要|不得|禁止|别|另存|新建|新文件|新的|独立|副本|单独|备份|旧版',quote)):
            # 输出已经存在、当前原话明确要求编辑：create是模型工作流参数错误，
            # 编译成modify；明确另存与保护仍走严格边界，不能自动覆盖。
            change.update(mode='modify',independent=False)
        changes.append(change)
    value['file_changes']=changes
    # 来源更新、文件权限和用户要求的错误不能降级绕过。
    base=merge_contract(previous,request,value,existing_paths,source_inputs=source_inputs,request_date=request_date)
    from agent_harness.tasks.effective_sources import separate_quote_versions
    updates,version_notes=separate_quote_versions(value.get('source_updates',[]),base,request,source_inputs or {})
    if version_notes:
        value['source_updates']=updates
        base=merge_contract(previous,request,value,existing_paths,source_inputs=source_inputs,request_date=request_date)
    inputs=effective_inputs(source_inputs or {},base)
    constraints=[];deferred=[*scope_notes,*version_notes]
    generated={p.casefold() for p in [*existing_paths,*(previous or {}).get('files',{})]}
    chinese=len(re.findall(r'[\u3400-\u9fff]',request))>=max(2,len(re.findall(r'[A-Za-z]+',request))*2)
    inherited_labels={(x['target'].get('path'),x['target'].get('anchor')) for x in (previous or {}).get('constraints',[])}
    old_topics={(x['topic'],x['target']['path']) for x in (previous or {}).get('constraints',[])}
    for raw in suggestions:
        topic=str(raw.get('topic','自动检查'))[:160]
        try:
            expanded=expand_compact_constraints({'constraints':[raw]},source_inputs)
            candidate=bind_sources(expanded,request,previous)['constraints'][0]
            rule=BoundConstraint.model_validate(candidate)
            if artifact_path(rule.target.path) not in base['files']:raise ValueError('检查目标未登记为交付文件')
            if (rule.target.kind!='text' and rule.target.path.lower().endswith(('.csv','.tsv'))
                and not rule.target.column):
                raise ValueError('表格数值须用真实列名和唯一行条件定位，不能把列标题当单个值；该要求继续由表格对账及内容复核检查')
            anchor=rule.target.anchor
            if (chinese and anchor and not re.search(r'[\u3400-\u9fff]',anchor) and anchor.casefold() not in request.casefold()
                and (rule.target.path,anchor) not in inherited_labels
                and anchor not in (source_inputs or {}).get(rule.target.path,'')
                and not rule.target.path.lower().endswith(('.csv','.tsv'))):
                raise ValueError('新成果标签须使用用户语言，不能强迫中文文档包含虚构英文内部字段')
            for location in rule.references:
                if location.scope=='source' and (location.path.casefold() in generated or
                    location.path.casefold().startswith(('prior-output/','prior-drafts/','current-sources/'))):
                    raise ValueError('历史生成稿不能作为原始业务依据；请使用实际来源或用户确认')
                if location.scope!='artifact':located_values(location,None,None,rule.quote,inputs)
            constraints.append(rule.model_dump(exclude_defaults=True,exclude_none=True))
        except (ValueError,KeyError,TypeError) as error:
            # 不能用无效的新建议撤销或越过已有硬检查。
            target=raw.get('target',{})
            path=target.split('::',1)[0] if isinstance(target,str) else target.get('path')
            reason=error.errors(include_input=False)[0]['msg'] if hasattr(error,'errors') else str(error)
            if (topic,path) in old_topics:reason='保留既有硬检查，不采纳本次无效替换；'+reason
            deferred.append(topic+'：'+reason[:220])
    return {**value,'constraints':constraints,'deferred_checks':deferred[:30]}


def explicit_preserve_all(request):
    "仅识别独立、明确的全体成稿保留指令；有其他编辑要求时不猜例外范围。"
    clauses=[x.strip() for x in re.split(r'[。！？；，,\n]',request) if x.strip()]
    pattern=r'(?:最终版|最终文件|已交付文件|所有现有文件|全部现有文件)(?:都|均)?(?:先|暂时)?(?:别|不要|不得|不能|不)(?:修改|改动|重写|覆盖|动|改)(?:了)?'
    protected=[x for x in clauses if re.fullmatch(pattern,x)]
    if not protected:return None
    for clause in clauses:
        if clause in protected:continue
        if re.fullmatch(r'(?:保留|留下)(?:能|可)编辑(?:的)?版本(?:就好|即可|就行)?',clause):
            continue  # 格式偏好，不是要求编辑现有文件。
        # 例如“但费用.csv修改预算”属于有例外的请求，留给现有范围规划处理。
        if re.search(r'修改|更新|重写|调整|改成|改为|改动|编辑|覆盖',clause):return None
    return protected[-1]


def merge_contract(previous, request, proposal, existing_paths, *, source_inputs=None,request_date=None):
    from agent_harness.conversations.task_requirements import artifact_path
    previous=previous or {}
    # 接受任何状态变更前先校验来源绑定。缺失条目
    # 继续保留；仅明确指定的 ID 才能由新请求引文取代。
    active={x['id']:dict(x) for x in previous.get('active',[])}
    retired=list(previous.get('superseded',[]))
    version=previous.get('revision',0)+1
    values=proposal.model_dump() if hasattr(proposal,'model_dump') else proposal
    from agent_harness.tasks.effective_sources import merge_source_updates
    updates,old_updates=merge_source_updates(previous,values.get('source_updates',[]),request,source_inputs,version,generated_paths=existing_paths)
    if not values.get('requirements'):
        raise ValueError('任务合同需要当前用户要求')
    retiring=set()
    additions=[]
    preservation=explicit_preserve_all(request)
    archive_only=bool(preservation and '归档' in request)
    normalize=lambda value:''.join(unicodedata.normalize('NFKC',value).casefold().split())
    for raw in values['requirements']:
        item=RequirementDelta.model_validate(raw)
        if not item.quote.strip() or item.quote not in request:
            raise ValueError('要求引文不在当前用户请求中')
        for key in item.replaces:
            if key not in active:
                raise ValueError('替代操作必须引用一个当前要求 ID；未找到：'+key[:80])
        if (archive_only and not re.search(r'归档|恢复|备份|重命名|移动|文件保护',item.topic)
                and (item.replaces or any(normalize(old['topic'])==normalize(item.topic) for old in active.values()))):
            # 归档且保留成稿不改变既有内容要求。沿用原 ID/来源，当前原话仍独立必检。
            continue
        for key in item.replaces:
            if normalize(active[key]['topic'])!=normalize(item.topic):
                # 主题不一致不能证明替代关系；保留旧义务并追加新要求。
                # 不因模型改写主题名称而中止业务，也不允许终止无关义务。
                continue
            retiring.add(key)
        identifier='req-'+hashlib.sha256((str(version)+'\0'+item.topic+'\0'+item.quote).encode()).hexdigest()[:20]
        additions.append({'id':identifier,'topic':item.topic,'quote':item.quote,'revision':version})
    for key in retiring:
        retired.append({**active.pop(key),'superseded_in':version})
    active.update({x['id']:x for x in additions})
    if len(active)>100:
        raise ValueError('当前生效要求过多；请明确整合，不得丢弃义务')
    files={artifact_path(p):{**previous.get('files',{}).get(artifact_path(p),{}),'mode':'preserve'} for p in existing_paths}
    seen=set()
    for raw in values.get('file_changes',[]):
        item=FileChange.model_validate(raw);path=artifact_path(item.path)
        from agent_harness.tasks.file_scope import quote_file_targets
        targets=quote_file_targets(item.quote,existing_paths)
        if item.mode=='modify' and targets is not None and path not in targets:
            raise ValueError('文件修改引文指向其他文件，不能授权改写：'+path)
        if path.casefold() in seen:raise ValueError('文件范围重复')
        seen.add(path.casefold())
        if not item.quote.strip() or item.quote not in request:raise ValueError('文件变更引文不在当前用户请求中')
        if item.mode=='modify' and path not in files:raise ValueError('modify 需要已有交付物')
        if item.mode=='create' and path in files:raise ValueError(f'create 不能替换已有交付物：{path}；更新使用modify，明确另存应选择新路径')
        if item.independent and (item.mode!='create' or path in files):raise ValueError('独立新交付物必须使用另一个新文件路径')
        files[path]={**files.get(path,{}),'mode':item.mode,'quote':item.quote}
        if item.independent:files[path].update(independent=True,independent_quote=item.quote)
    if preservation:
        # 用户的明确保留边界高于模型提出的宽泛修改；归档旧稿不能授权改最终版。
        for path in existing_paths:
            files[artifact_path(path)]={**files.get(artifact_path(path),{}),'mode':'preserve','quote':preservation}
    constraints={(normalize(x['topic']),x['target']['path']):deepcopy(x) for x in previous.get('constraints',[])}
    old_constraints=deepcopy(previous.get('superseded_constraints',[]))
    from agent_harness.tasks.bound_constraints import budget_period,is_budget_cap,budget_change,located_values
    # 只有单一总体预算的明确周期变更才自动退役；无关年份、分项或多预算不猜。
    budget_update=budget_change(request)
    new_period=budget_update[2] if budget_update else None
    notes=list(values.get('deferred_checks',[]))
    for key,old in list(constraints.items()):
        path=old['target']['path']
        if not budget_update or not is_budget_cap(old) or files.get(path,{}).get('mode')=='preserve':continue
        old_period=old.get('period_months') or budget_period(old.get('quote','')) or budget_period('预算 '+old['topic'])
        if new_period and old_period and old_period!=new_period:
            old_constraints.append({**constraints.pop(key),'superseded_in':version,'reason':'用户明确变更预算周期'})
            for summary_key,summary in list(constraints.items()):
                if summary['target']['path']==path and summary['topic'].startswith('预算汇总：'):
                    old_constraints.append({**constraints.pop(summary_key),'superseded_in':version,'reason':'预算周期变更，依赖旧范围的汇总检查退役'})
            notes.append('预算周期已变更：'+path+'；旧周期检查已退役，新范围须绑定实际成果，原始预算要求仍需内容复核。')
        elif new_period is None or old_period==new_period:
            # 同一费用目标仅变预算值时，可直接替换用户依据，不等待模型重抄检查。
            from agent_harness.tasks.bound_constraints import ValueLocation
            try:previous_value=located_values(ValueLocation.model_validate(old['references'][0]),None,None,old['quote'],{})[0]
            except ValueError:continue
            if previous_value!=budget_update[1]:
                old_constraints.append({**old,'superseded_in':version,'reason':'用户明确调整预算金额'})
                constraints[key]={**old,'quote':budget_update[0],'revision':version}
                constraints[key].pop('source_id',None)
    from agent_harness.tasks.bound_constraints import located_values
    from types import SimpleNamespace
    from agent_harness.tasks.effective_sources import effective_inputs
    inputs=effective_inputs(source_inputs or {},{'source_updates':updates}) if source_inputs is not None else {}
    for raw in values.get('constraints',[]):
        rule=BoundConstraint.model_validate(raw)
        if not rule.quote or rule.quote not in request:raise ValueError('程序约束必须绑定当前用户要求')
        if artifact_path(rule.target.path) not in files:raise ValueError('程序约束目标未登记为交付文件')
        for reference in rule.references:
            if reference.scope!='artifact':
                try:located_values(reference,SimpleNamespace(),None,rule.quote,inputs)
                except ValueError as error:raise ValueError(f'程序约束“{rule.topic}”的依据无法定位：{error}') from error
        key=(normalize(rule.topic),rule.target.path)
        data=rule.model_dump(exclude_defaults=True,exclude_none=True)
        data.pop('period_months',None)
        if is_budget_cap(data):
            period=budget_period(rule.quote) or new_period
            for old_key,old in list(constraints.items()):
                if is_budget_cap(old) and old['target']['path']==rule.target.path:
                    old_constraints.append({**constraints.pop(old_key),'superseded_in':version})
                    period=period or old.get('period_months')
            if period:data['period_months']=period
            notes=[note for note in notes if not note.startswith('预算周期已变更：'+rule.target.path+'；')]
        if key in constraints:old_constraints.append({**constraints[key],'superseded_in':version})
        constraints[key]={**data,'revision':version}
    # 已有预算上限且交付费用工作簿时，汇总不仅是一句说明。
    # 使用同一已校验依据，预算和余额必须在实际单元格中可读、可计算。
    caps={}
    if not re.search(r'(?:不需|无需|不用|不要).{0,5}(?:汇总|余额|预算行)',request):
        for rule in constraints.values():
            target=rule['target'];path=target['path']
            if (rule['operation']=='lte' and target.get('kind')=='number' and path.lower().endswith('.xlsx')
                and files.get(path,{}).get('mode')!='preserve' and re.search('合计|总额|总计|小计',target.get('anchor',''))
                and is_budget_cap(rule) and len(rule['references'])==1 and rule['references'][0]['scope']=='user'):
                if path not in caps or rule.get('revision',0)>caps[path].get('revision',0):caps[path]=rule
    for path,cap in caps.items():
        budget={'scope':'artifact','path':path,'anchor':'预算','kind':'number'}
        if cap['target'].get('sheet'):budget['sheet']=cap['target']['sheet']
        if cap['target'].get('unit'):budget['unit']=cap['target']['unit']
        balance={**budget,'anchor':'余额'}
        for topic,operation,target,refs in [('预算汇总：预算','eq',budget,cap['references']),
            ('预算汇总：余额','subtract',balance,[budget,cap['target']])]:
            key=(normalize(topic),path)
            constraints[key]=BoundConstraint.model_validate({'topic':topic,'operation':operation,'target':target,
                'references':refs,'quote':cap['quote'],**({'source_id':cap['source_id']} if cap.get('source_id') else {})}).model_dump(exclude_defaults=True,exclude_none=True)
    if len(constraints)>100:raise ValueError('当前生效程序约束超过100项')
    history=deepcopy(previous.get('request_history',[]))
    if not history and previous.get('request'):
        history.append({'revision':previous.get('revision',0),'text':previous['request']})
    if not history or history[-1]['text']!=request:
        history.append({'revision':version,'text':request})
    from agent_harness.tasks.calendar_context import update_weekend_window
    calendar=update_weekend_window(previous,request,request_date,version)
    return {**({'calendar_window':calendar} if calendar else {}),
            'revision':version,'active':list(active.values()),'superseded':retired,
            'source_updates':updates,'superseded_source_updates':old_updates,
            'constraints':list(constraints.values()),'superseded_constraints':old_constraints,
            'deferred_checks':notes,
            'invariants':[{'id':'invariant-factual-status','topic':'事实状态与依据',
                'kind':'correctness','quote':'不得把报价、建议、待确认或未执行的事项写成已预订、已安排或已完成；已执行状态必须有来源或实际操作回执依据。'},
                {'id':'invariant-source-value-state','topic':'来源值与未知状态','kind':'correctness',
                 'quote':'对照冻结来源中实际使用的值：已知零值不能改为空白，未知值不能填零；数值、单位和适用对象不能混用。明确的后续用户变更优先。source_value_states 是来源定位索引，不是完整验收结论。'},
                {'id':'invariant-date-provenance','topic':'日期的对象与依据','kind':'correctness',
                 'quote':'日期必须属于所描述的具体事项；记录、讨论或文件标题的日期不能擅自作为活动日期。没有具体日期依据时保留日期待定，不能通过标注暂定来补造某一天；仅用户要求推荐日期时可提出明确标为建议的选项。后续明确确认优先。'},
                {'id':'invariant-numeric-scope','topic':'数量单位与汇总口径','kind':'correctness',
                 'quote':'金额汇总必须明确纳入范围。可选、未决定项目与基础方案费用分开，不得无说明地纳入基础合计；未知报价不可视为零。保留实际使用的来源单位，数量乘单价需口径一致；后续明确变更优先。不涉及金额或数量的交付不强加费用要求。'},
                *request_review_items(history),
                *[{'id':'independent-'+hashlib.sha256(path.encode()).hexdigest()[:20],
                   'topic':'独立交付：'+path,'kind':'correctness','artifact_path':path,
                   'quote':'此文件须单独承载用户指定的独立用途，与同条要求中明确要求分开的其他用途分离；不能只在综合文档内按章节分开。原话：'+meta.get('independent_quote',meta.get('quote',''))}
                  for path,meta in files.items() if meta.get('independent') and meta.get('mode')!='preserve']],
            'files':files,'request':request,'request_history':history}



def request_review_items(history):
    """逐轮保留原始要求的复核槽位，防止模型拆解或替代遗漏业务要求。"""
    items=[]
    for entry in history:
        text=entry.get('text','').strip()
        if not text:continue
        revision=entry.get('revision',0)
        identifier='request-'+hashlib.sha256((str(revision)+'\0'+text).encode()).hexdigest()[:20]
        items.append({'id':identifier,'topic':f'第{revision}轮原始要求（以后续明确变更为准）',
                      'quote':text,'revision':revision})
    return items


def policy_path(area):
    # 位于智能体可见工作区之外，由新建的 Workspace 对象和
    # 任务级 MCP 进程共享。这是文件工具守卫，并非操作系统沙箱。
    return area.root.parent / 'artifact-policy.json'


def install_file_policy(area, contract, *, source_paths=()):
    if not contract:return
    path=policy_path(area)
    if path.exists():return  # 恢复时必须保留原始指纹
    preserved={}
    for name,rule in contract.get('files',{}).items():
        if rule['mode']!='preserve':continue
        source=area.path(name)
        if not source.is_file():raise ValueError('要求保留的交付物缺失：'+name)
        preserved[name]=area.describe(source)['sha256']
    from agent_harness.tasks.effective_sources import effective_source_paths
    for name in effective_source_paths(contract).values():
        source=area.path(name)
        if not source.is_file():raise ValueError('生效来源视图缺失：'+name)
        preserved[name]=area.describe(source)['sha256']
    request=contract.get('request','')
    if '归档' in request and explicit_preserve_all(request):
        for name in source_paths:
            if name in contract.get('files',{}) or name.startswith(('prior-drafts/','prior-output/')):continue
            source=area.path(name)
            if source.is_file():preserved[name]=area.describe(source)['sha256']
    index=area.path('prior-drafts/版本索引.json')
    if index.is_file():preserved['prior-drafts/版本索引.json']=area.describe(index)['sha256']
    value={'preserved':preserved,'revision':contract['revision'] if 'revision' in contract else 1}
    write_file_policy(area,value)


def write_file_policy(area,value):
    path=policy_path(area)
    fd,temp=tempfile.mkstemp(dir=path.parent,prefix='.artifact-policy-')
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as stream:
            json.dump(value,stream,ensure_ascii=False);stream.flush();os.fsync(stream.fileno())
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):os.unlink(temp)


def preserved_findings(area):
    path=policy_path(area)
    if not path.exists():return []
    result=[]
    for name,expected in json.loads(path.read_text(encoding='utf-8'))['preserved'].items():
        target=area.path(name)
        actual=area.describe(target)['sha256'] if target.is_file() else None
        result.append(Finding(check='保持文件不变：'+name,passed=actual==expected,
            evidence=json.dumps({'path':name,'expected_sha256':expected,'actual_sha256':actual},ensure_ascii=False),
            feedback='文件指纹一致。' if actual==expected else '本轮要求保持不变的文件发生变化或缺失，不能交付。'))
    return result
