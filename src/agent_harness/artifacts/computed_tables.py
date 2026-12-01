"""将查询导出的数值表绑定冻结来源；在验收时重算，不信任工作区伪回执。"""
import hashlib
import json
from tempfile import TemporaryDirectory

from agent_harness.tasks.contracts import Finding
from agent_harness.artifacts.workspace import Workspace


def query_work_table(context,tables,sql,output_path=None):
    from agent_harness.artifacts.tabular import query_tables
    ledger=getattr(context,'ledger',None);run_id=getattr(context,'run_id',None)
    if ledger is None or run_id is None:
        return query_tables(context.workspace,tables,sql,output_path)
    from agent_harness.tasks.effective_sources import effective_inputs,effective_source_paths
    from agent_harness.tasks.work_state import current_contract
    from agent_harness.validation.checks import reference_input_paths
    task=ledger.run(run_id)['task'];contract=current_contract(task,ledger,run_id)
    inputs=effective_inputs(task.get('inputs',{}),contract)
    excluded=set(reference_input_paths(task,ledger,run_id))
    relative=lambda path:context.workspace.path(path).relative_to(context.workspace.root).as_posix()
    index={relative(path).casefold():path for path in inputs}
    if output_path:
        original=index.get(relative(output_path).casefold())
        if original is not None and original not in excluded:raise ValueError('导出不能覆盖冻结来源文件')
    aliases={relative(value).casefold():key for key,value in effective_source_paths(contract).items()}
    canonical={name:aliases.get(relative(path).casefold(),index.get(relative(path).casefold(),relative(path))) for name,path in tables.items()}
    bound=all(path in inputs and path not in excluded for path in canonical.values())
    with TemporaryDirectory(prefix='harness-computation-') as root:
        frozen=Workspace(root)
        for path in canonical.values():
            if path in inputs and path not in excluded:frozen.write(path,inputs[path])
            else:
                source=context.workspace.path(path)
                if source.stat().st_size>8_000_000:raise ValueError('输入表格超过8 MB')
                frozen.write_bytes(path,source.read_bytes())
        result=query_tables(frozen,canonical,sql,output_path,output_workspace=context.workspace)
    if bound and output_path and result['row_count'] and result['read_tables'] and (result['read_columns'] or 'count' in result['functions']):
        ledger.emit(run_id,'table_computation',sources=canonical,sql=sql,columns=result['columns'],
            artifact=result['artifact'],revision=contract.get('revision',0),
            source_sha256={path:hashlib.sha256(inputs[path].encode('utf8')).hexdigest() for path in canonical.values()})
        result['program_binding']='已绑定冻结生效来源；验收时程序重算，公式及业务口径仍须审阅'
    return result


def inherit_table_computations(ledger,source_run_id,run_id,user_id,paths):
    """只继承服务端已验证复制的同名成果计算，不跨账号、不扩展交付范围。"""
    original=ledger.run_for_user(source_run_id,str(user_id));current=ledger.run_for_user(run_id,str(user_id))
    if original is None or current is None:raise PermissionError('无权继承其他账号的计算记录')
    declared={check['path'] for check in current['task'].get('checks',[]) if check.get('path')}
    existing={e['data'].get('artifact',{}).get('path') for e in ledger.events(run_id) if e['type']=='table_computation'}
    for binding in computation_evidence(ledger,source_run_id,(set(paths)&declared)-existing):
        if all(path in current['task'].get('inputs',{}) for path in binding['sources'].values()):
            ledger.emit(run_id,'table_computation',**{**binding,'inherited_from_run':source_run_id})


def computed_table_checks(task,workspace,ledger,run_id,*,check_cancel=lambda:None):
    if ledger is None or run_id is None:return [],set()
    from agent_harness.tasks.effective_sources import effective_inputs
    from agent_harness.artifacts.tabular import query_tables
    inputs=effective_inputs(task.inputs,task.work_contract)
    delivered={check.path for check in task.checks if check.path}
    latest={}
    for event in ledger.events(run_id):
        if event['type']=='table_computation':
            data=event['data'];path=data.get('artifact',{}).get('path')
            if path in delivered:latest[path]=data
    findings=[];covered=set()
    for path,binding in latest.items():
        if task.work_contract.get('files',{}).get(path,{}).get('mode')=='preserve':continue
        check_cancel();evidence={}
        try:
            if any(source not in inputs for source in binding['sources'].values()):
                raise ValueError('计算来源不在当前冻结输入中')
            with TemporaryDirectory(prefix='harness-recompute-') as root:
                frozen=Workspace(root)
                for source in binding['sources'].values():frozen.write(source,inputs[source])
                index=0;expected_path='.harness/recomputed-table-'+str(index)+workspace.path(path).suffix
                while expected_path in inputs:
                    index+=1;expected_path='.harness/recomputed-table-'+str(index)+workspace.path(path).suffix
                expected=query_tables(frozen,binding['sources'],binding['sql'],expected_path)
                check_cancel()
                actual=workspace.describe(workspace.path(path))
                passed=actual['sha256']==expected['artifact']['sha256']
                evidence={'path':path,'rows':expected['row_count'],'columns':expected['columns'],
                    'purpose':'按当前生效来源重算已绑定表格',
                    'expected_sha256':expected['artifact']['sha256'],'actual_sha256':actual['sha256']}
                if passed:covered.add(path)
                feedback='程序重算与实际表格一致；公式选择、版本及业务口径仍需内容复核。' if passed else '数值表与当前生效来源重算结果不一致；请用查询重新导出，不要手工抄改计算列。'
        except (ValueError,OSError,KeyError,TypeError) as error:
            passed=False;feedback='绑定的表格计算未能重现：'+str(error)[:400]
        findings.append(Finding(check='numeric:computed:'+path,passed=passed,
            evidence=json.dumps(evidence,ensure_ascii=False),feedback=feedback))
    return findings,covered


def computation_evidence(ledger,run_id,paths):
    if ledger is None or run_id is None:return []
    latest={}
    for event in ledger.events(run_id):
        if event['type']=='table_computation':
            data=event['data'];path=data.get('artifact',{}).get('path')
            if path in paths:latest[path]=data
    return list(latest.values())
