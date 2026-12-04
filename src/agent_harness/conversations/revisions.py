"""Focused conversation responsibility extracted from orchestration."""
from __future__ import annotations
import re
from agent_harness.conversations.task_requirements import OutputRequirement
from agent_harness.tasks.file_scope import quote_file_targets


WITHDRAWAL_QUESTION = '请明确要撤销哪个交付文件'
_WITHDRAW = re.compile(
    r'^(?:请|本次|这次|这轮|现在|先|只|明确|把|将|\s)*'
    r'(?:撤销|取消|移除|不再(?:需要)?交付|(?:不用|无需|不要)再?交付|'
    r'(?:drop|withdraw|cancel|remove)\b[^。！？;\n]*)', re.I)
_OUTPUT_NAME = re.compile(r'\.(?:docx|xlsx|pdf|md|txt|csv|tsv|json|html)(?:$|[^a-z0-9])', re.I)
_OUTPUT_WORD = re.compile(r'交付|产物|旧稿|文件|deliverable|output|draft', re.I)
_RESTORE = re.compile(r'^(?:请|本次|这次|这轮|现在|\s)*(?:恢复交付|重新交付|重新加入|restore\b|re-add\b)', re.I)


def restored_outputs(request, paths):
    return {path for clause in re.split(r'[。！？；;，,\n]', request)
            if _RESTORE.match(clause.strip()) for path in (quote_file_targets(clause, paths) or ())}



def revision_withdrawals(request, previous_paths, answers=()):
    """Resolve explicit withdrawal against prior declared outputs before planning."""
    paths = list(dict.fromkeys(previous_paths))
    withdrawn = set()
    ambiguous = False
    for clause in re.split(r'[。！？；;，,\n]', request):
        clause = clause.strip()
        if not _WITHDRAW.match(clause):
            continue
        named = quote_file_targets(clause, paths) or set()
        if not (named or _OUTPUT_NAME.search(clause) or _OUTPUT_WORD.search(clause)):
            continue
        if len(named) == 1:
            withdrawn.update(named)
        else:
            ambiguous = True
    choices = next((item['answer'] for item in reversed(answers)
                    if item['question'].startswith(WITHDRAWAL_QUESTION)), '')
    if ambiguous:
        named = quote_file_targets(choices, paths) or set()
        if len(named) == 1:
            withdrawn.update(named)
        else:
            return withdrawn, WITHDRAWAL_QUESTION + (
                '。前一轮的交付文件为：' + '、'.join(paths) if paths else '。请提供文件路径。')
    # Contradictory directions must be settled before the task is frozen.
    for clause in re.split(r'[。！？；;，,\n]', request):
        if re.match(r'^(?:请|仍然|仍|继续|本次|这次|这轮|\s)*(?:保留|仍需交付|keep\b|preserve\b)', clause.strip(), re.I):
            conflict = withdrawn.intersection(quote_file_targets(clause, paths) or ())
            if conflict and not re.search(r'历史|归档|旧轮次|history|archive', clause, re.I):
                answer = choices.strip()
                named = quote_file_targets(answer, paths) or set()
                if named == conflict and _WITHDRAW.match(answer):
                    continue
                if named == conflict and re.match(r'^(?:请)?(?:保留|继续交付|keep\b)', answer, re.I):
                    withdrawn.difference_update(conflict)
                    continue
                return set(), WITHDRAWAL_QUESTION + '。当前请求同时要求保留和撤销同一文件，请明确最终要求。'
    return withdrawn, ''


def remaining_revision_contract(previous, withdrawn, previous_paths):
    """Retire only obligations tied directly to the withdrawn paths."""
    if not withdrawn:
        return previous
    revision = previous.get('revision', 0) + 1

    def separate(rows, predicate):
        return ([row for row in rows if not predicate(row)],
                [{**row, 'superseded_in': revision, 'reason': '用户明确撤销该交付物'}
                 for row in rows if predicate(row)])

    def withdrawn_requirement(row):
        if row.get('artifact_path') in withdrawn:
            return True
        quote = row.get('quote', '').strip().rstrip('。！？.!?')
        # Retire an atomic deliverable requirement. Unrelated obligations can
        # share one sentence, so a filename mention alone is not sufficient.
        action = (r'(?:(?:请|另|本次|本轮|仍|只|再|\s)|please\s+)*'
                  r'(?:交付|提交|生成|保留|写到|deliver|export|create|provide)\s*')
        return any(re.fullmatch(action + r'[\x60“"「]?' + re.escape(path) + r'[\x60”"」]?', quote, re.I)
                   for path in (quote_file_targets(quote, previous_paths) or ()) if path in withdrawn)

    active, retired = separate(previous.get('active', []), withdrawn_requirement)
    constraints, retired_checks = separate(previous.get('constraints', []),
        lambda row: row.get('target', {}).get('path') in withdrawn)
    return {**previous, 'active': active, 'superseded': [*previous.get('superseded', []), *retired],
            'files': {path: meta for path, meta in previous.get('files', {}).items() if path not in withdrawn},
            'constraints': constraints, 'superseded_constraints': [
                *previous.get('superseded_constraints', []), *retired_checks]}


def restrict_revision_plan(candidate, withdrawn):
    """A planner cannot reintroduce a deterministically withdrawn deliverable."""
    if not withdrawn or not isinstance(candidate, dict):
        return candidate
    names = {path.casefold() for path in withdrawn}
    def retained(path):
        return not isinstance(path, str) or path.replace('\\', '/').casefold() not in names
    result = {**candidate, 'outputs': [
        row for row in candidate.get('outputs', []) if retained(row.get('path'))]}
    if isinstance(result.get('work_delta'), dict):
        delta = result['work_delta']
        def target_path(check):
            target = check.get('target')
            return target.get('path') if isinstance(target, dict) else str(target).split('::', 1)[0]
        result['work_delta'] = {**delta,
            'file_changes': [row for row in delta.get('file_changes', []) if retained(row.get('path'))],
            'constraints': [check for check in delta.get('constraints', []) if retained(target_path(check))]}
    return result


def retry_without_changes(question):
    """只识别没有新业务要求的重试语句，不能吞掉改预算等后续修改。"""
    clauses=[x.strip() for x in re.split(r'[，,。！!；;\n]',question) if x.strip()]
    if not clauses:return False
    first=r'(?:重试(?:刚才(?:的)?(?:任务|更新|请求|工作)?)?|再试一次|重新试试)'
    rest=r'(?:资料和要求沿用|沿用(?:刚才|之前)?(?:的)?(?:资料和要求|资料|要求)|(?:资料|要求)(?:都)?(?:不变|沿用))'
    return bool(re.fullmatch(first,clauses[0]) and all(re.fullmatch(rest,c) for c in clauses[1:]))


def revision_outputs(requirements, previous_outputs, previous_inputs):
    '仅重命名含义明确的输出，保留已有检查条件。'
    if requirements.outputs:
        return requirements.outputs
    # 用户要求的配套格式必须加入不可变验收契约，
    # 不能仅作为未声明的工作区文件出现。只有恰好存在一个
    # 现有文字文档时才推断基础文件名，不能任意命名。
    from pathlib import PurePosixPath
    from agent_harness.conversations.task_requirements import OutputRequirement
    old=[x.model_dump() if hasattr(x,'model_dump') else dict(x) for x in previous_outputs]
    # 明确新增的文件名属于新的交付要求，不能仅作为
    # 对执行者的文字提示。应原样保留全部已有检查。
    named=re.compile(r'(?:命名为|保存为|另存为|叫)[\s“”\"\'‘’`]*'
        r'([^\s“”\"\'‘’`，,。；;<>]+\.(?:docx|xlsx|pdf|md|txt|csv|tsv|json|html))\b',re.I)
    added=False
    for match in named.finditer(requirements.objective):
        context=re.split(r'[。；;\n]',requirements.objective[:match.start()])[-1]
        if (not re.search(r'单独|另外|另存|新增|增加|再[^。；;\n]{0,12}一份',context+match.group(0))
                or not re.search(r'给我|生成|做|保存|另存|导出|输出|交付|新增|增加',context+match.group(0))
                or re.search(r'不要|不需要|无需|别',context)):
            continue
        item=OutputRequirement(path=match.group(1),condition='auto')
        if item.path.casefold() not in {x['path'].casefold() for x in old}:
            old.append(item.model_dump());added=True
    if added:
        previous_outputs=[OutputRequirement.model_validate(x) for x in old]
    # 自然语言中的格式变更会替换当前交付契约。历史文件
    # 保留在修订存储中，不属于当前格式的必需输出。
    sentences=re.split(r'[。；;，,\n]',requirements.objective)
    def requested_format(names):
        return any(re.search(r'(?:用|改成|改为|转成|转为|另存|导出|生成|提供)[^。；;\n]{0,12}(?:'+names+r')',part,re.I)
                   and not re.search(r'(?:不要|不用|无需|别)[^。；;\n]{0,15}(?:'+names+r')',part,re.I)
                   for part in sentences)
    changes={}
    groups=[('Excel|XLSX',{'.csv','.tsv'},'.xlsx'),
            ('Word|DOCX|能编辑的文档|可编辑文档',{'.md','.txt','.html','.pdf'},'.docx'),
            ('Markdown|(?<![A-Za-z])MD(?![A-Za-z])',{'.docx','.pdf','.txt','.html'},'.md'),
            ('CSV',{'.xlsx','.tsv'},'.csv'),
            ('TSV',{'.xlsx','.csv'},'.tsv'),
            ('TXT|纯文本',{'.docx','.pdf','.md','.html'},'.txt')]
    for names,suffixes,target in groups:
        candidates=[x for x in old if PurePosixPath(x['path']).suffix.lower() in suffixes
                    and x.get('condition','auto') in {'auto','exists'}]
        if requested_format(names) and len(candidates)==1:
            changes[candidates[0]['path']]=str(PurePosixPath(candidates[0]['path']).with_suffix(target))
    if changes:
        converted=[OutputRequirement.model_validate({**x,'path':changes.get(x['path'],x['path'])}) for x in old]
        if len({x.path.casefold() for x in converted})==len(converted):
            return converted
    format_request=re.search(r'(?:另存|增加|新增|加一份|导出|生成|保留|convert|export|add)[^。；;\n]{0,30}(?<![A-Za-z])PDF(?![A-Za-z])|(?<![A-Za-z])PDF(?![A-Za-z])[^。；;\n]{0,12}(?:都保留|也保留)',requirements.objective,re.I)
    negative=re.search(r'(?:不要|不需要|无需|别)[^。；;\n]{0,12}(?:PDF|生成)|(?:no|without)\s+(?:a\s+)?PDF',requirements.objective,re.I)
    documents=[x for x in old if PurePosixPath(x['path']).suffix.lower() in {'.docx','.md','.txt','.html'}]
    if format_request and not negative and len(documents)==1:
        path=str(PurePosixPath(documents[0]['path']).with_suffix('.pdf'))
        if not any(x['path'].casefold()==path.casefold() for x in old):
            return [*previous_outputs,OutputRequirement(path=path,condition='exists')]
    mentioned=re.findall(r'[^\s"“”\'‘’（）(),，:：<>]+\.(?:md|txt|csv|tsv|json|html)\b',requirements.objective,re.I)
    rename=bool(re.search(r'文件名.*(?:改成|改为)|(?:rename|renamed)\b',requirements.objective,re.I))
    if rename and len(previous_outputs)==1 and len(set(mentioned))==1:
        from agent_harness.conversations.task_requirements import OutputRequirement
        original=previous_outputs[0]
        value=original.model_dump() if hasattr(original,'model_dump') else dict(original)
        return [OutputRequirement.model_validate({**value,'path':mentioned[0]})]
    return previous_outputs
