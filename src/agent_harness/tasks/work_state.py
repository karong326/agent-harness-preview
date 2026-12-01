"""执行、复核和回复共用同一份带来源的当前工作状态。"""
import hashlib
import json
from copy import deepcopy
from datetime import datetime,timezone
from agent_harness.tasks.effective_sources import effective_inputs


def contract_digest(contract):
    return hashlib.sha256(json.dumps(contract,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def current_contract(task,ledger=None,run_id=None):
    base=task.get('work_contract',{}) if isinstance(task,dict) else task.work_contract
    contract=base
    if ledger is not None and run_id is not None:
        # 调用方可能已投影过一次；校验基准始终取不可变的原任务。
        frozen=ledger.run(run_id)['task'].get('work_contract',{})
        contract=frozen
        event=ledger.latest_event_of_kind(run_id,'work_contract_updated')
        if event is not None:
            data=event['data'];contract=data['work_contract']
            if data['base_digest']!=contract_digest(frozen) or contract.get('files',{})!=frozen.get('files',{}):
                raise ValueError('工作状态更新与冻结任务不一致，不能扩大文件权限')
    # 兼容本次已创建的运行：诊断元数据不是用户交付义务。
    if 'invariants' in contract:
        return {**contract,'invariants':[x for x in contract['invariants'] if not x.get('id','').startswith('deferred-')]}
    return contract


def active_task(task,ledger=None,run_id=None):
    return task.model_copy(update={'work_contract':current_contract(task,ledger,run_id)})


async def synchronize_human_state(harness,provider,user_id,run_id,decision):
    """回答已持久化才更新事实；审批不走模型，重复恢复不重复规划。"""
    if not getattr(provider,'supports_source_updates',False):return
    ledger=harness.ledger
    record=ledger.run_for_user(run_id,str(user_id))
    if record is None:raise PermissionError('任务无权访问')
    pending=(ledger.latest_event_of_kind(run_id,'interrupt') or {}).get('data',{}).get('requests',[])
    choices=decision if isinstance(decision,dict) else {pending[0]['id']:decision} if len(pending)==1 else {}
    questions=[item for item in pending if item['id'] in choices and item.get('value',{}).get('type','question')=='question']
    if not questions:return
    from agent_harness.tasks.contracts import Task
    task=Task.model_validate(record['task']);contract=current_contract(task,ledger,run_id)
    if not (contract.get('source_updates') or contract.get('constraints') or
            any(p.lower().endswith(('.csv','.tsv')) for p in task.inputs)):return
    for item in questions:
        answer=choices[item['id']]
        if not isinstance(answer,str) or not answer.strip():raise ValueError('人工答复不能为空')
        ledger.record_human_response(run_id,request_id=item['id'],request_type='question',decision=answer,
            question=str(item.get('value',{}).get('question',''))[:2000],steps=item.get('value',{}).get('steps',[]))
    digest=contract_digest({item['id']:choices[item['id']] for item in questions})
    previous=ledger.latest_event_of_kind(run_id,'work_contract_updated')
    if previous and previous['data'].get('response_digest')==digest:return
    from agent_harness.engine.control import check_stop
    check_stop(ledger,run_id)
    request='\n'.join(choices[item['id']] for item in questions)
    outputs=[{'path':p,'condition':'auto'} for p in dict.fromkeys(c.path for c in task.checks)]
    ledger.emit(run_id,'work_state_sync',detail='正在将你的答复并入当前任务依据；沿用原任务和现有文件。')
    proposal=await provider({'requirements':{'objective':task.objective,'inputs':list(task.inputs),
         'outputs':outputs,'quality_requirements':task.rubric},'_source_inputs':task.inputs,
         'context':{'attachments':task.inputs,'questions':[x.get('value',{}).get('question','') for x in questions]},
         'contract_context':{'previous':contract,'current_request':request,'existing_paths':list(contract.get('files',{}))},
         'state_only':True})
    check_stop(ledger,run_id)
    from agent_harness.conversations.task_requirements import PlannedOutputs
    from agent_harness.tasks.work_contract import merge_contract
    plan=PlannedOutputs.model_validate(proposal)
    if plan.work_delta is None:raise ValueError('人工答复缺少工作状态更新')
    allowed=set(contract.get('files',{})) | {c.path for c in task.checks}
    if any(x.path not in allowed for x in [*plan.outputs,*plan.work_delta.file_changes]):
        raise ValueError('答复新增了交付范围，请使用补充或调整要求；原任务和答复已保留')
    # 在途恢复不扩大冻结的工具权限；增加交付物走显式修订入口。
    delta=plan.work_delta.model_copy(update={'file_changes':[]})
    updated=merge_contract(contract,request,delta,list(contract.get('files',{})),source_inputs=task.inputs)
    updated['files']=deepcopy(contract.get('files',{}))
    ledger.emit(run_id,'work_contract_updated',base_digest=contract_digest(task.work_contract),
        work_contract=updated,response_digest=digest,request_ids=[x['id'] for x in questions])
    if updated.get('source_updates'):
        ledger.emit(run_id,'source_values_updated',updates=updated['source_updates'],revision=updated['revision'])


def refresh_source_views(task,workspace):
    """只重建可由冻结来源纯计算得到的视图；不重放业务文件操作。"""
    import os,tempfile
    from agent_harness.tasks.effective_sources import effective_source_paths
    from agent_harness.tasks.work_contract import policy_path,write_file_policy
    inputs=effective_inputs(task.inputs,task.work_contract)
    views=effective_source_paths(task.work_contract)
    reserved={p.casefold() for p in [*task.inputs,*task.work_contract.get('files',{}),
               *(c.path for c in task.checks)]}
    for source,name in views.items():
        if name.casefold() in reserved:raise ValueError('生效视图与原文件或交付范围冲突')
        target=workspace.path(name);content=inputs[source].encode('utf-8')
        if target.is_file() and target.read_bytes()==content:continue
        target.parent.mkdir(parents=True,exist_ok=True)
        fd,temporary=tempfile.mkstemp(dir=target.parent,prefix='.harness-tmp-')
        try:
            with os.fdopen(fd,'wb') as writer:writer.write(content);writer.flush();os.fsync(writer.fileno())
            os.replace(temporary,target)
        finally:
            if os.path.exists(temporary):os.unlink(temporary)
    policy=policy_path(workspace)
    if policy.exists() and views:
        value=json.loads(policy.read_text(encoding='utf-8'))
        for name in views.values():value['preserved'][name]=workspace.describe(workspace.path(name))['sha256']
        value['revision']=task.work_contract.get('revision',value.get('revision',1))
        write_file_policy(workspace,value)


def work_reply_state(ledger,run_id,user_id):
    record=ledger.run_for_user(run_id,str(user_id))
    if record is None:return None
    from agent_harness.validation.checks import reference_input_paths
    from agent_harness.artifacts.workspace import Workspace
    task=record['task'];contract=current_contract(task,ledger,run_id)
    inputs=effective_inputs(task.get('inputs',{}),contract)
    references=reference_input_paths(task,ledger,run_id)
    budget=10000;sources={}
    for path,text in sorted(inputs.items(),key=lambda item:len(item[1])):
        if path in references or path.startswith(('prior-drafts/','prior-output/','current-sources/')):continue
        if budget<=0:break
        maximum=min(budget,3000);fragment=text[:maximum]
        if len(fragment)<len(text) and '\n' in fragment:fragment=fragment.rsplit('\n',1)[0]
        sources[path]={'text':fragment,'truncated':len(fragment)<len(text),
                       'sha256':hashlib.sha256(text.encode()).hexdigest()}
        budget-=len(fragment)
    area=Workspace(ledger.artifact_root(run_id));artifacts=[]
    for path in dict.fromkeys(c.get('path') for c in task.get('checks',[]) if c.get('path')):
        file=area.path(path)
        artifacts.append({'path':path,'exists':file.is_file(),**(area.describe(file) if file.is_file() else {})})
    quotes=list(dict.fromkeys(str(item.get('quote',''))[:512] for item in contract.get('active',[])))[-40:]
    return {'run_id':run_id,'status':record['status'],'created_at':record.get('created'),
            'as_of_utc':datetime.now(timezone.utc).isoformat(),'requirements':quotes,
            'current_request':task.get('current_request',''),'source_updates':contract.get('source_updates',[]),
            'source_paths':[p for p in inputs if p not in references and not p.startswith(('prior-drafts/','prior-output/','current-sources/'))],
            'artifacts':artifacts,'sources':sources,
            'authority':'工作状态和文件存在性来自程序回执；业务事实以所列冻结来源及生效更新为依据。生成稿和历史助手答复不是事实来源。截断来源不能支持完整统计。规划周次不自动等于当前周次；未确认的业务决策仍待确认。'}


def reply_context(context,state,*,supplied_paths=()):
    def without_narrative(turn):
        return turn.model_copy(update={'answer':None})
    attachments={p:entry['text'] for p,entry in state.get('sources',{}).items()}
    for path,text in context.attachments.items():
        if path.startswith(('prior-drafts/','prior-output/','current-sources/')):continue
        if path in supplied_paths or path not in state.get('source_paths',list(attachments)):attachments[path]=text
    return context.model_copy(update={'work_state':state,'summary':'','attachments':attachments,
        'current_work':without_narrative(context.current_work) if context.current_work else None,
        'recent_turns':[without_narrative(turn) for turn in context.recent_turns]})
