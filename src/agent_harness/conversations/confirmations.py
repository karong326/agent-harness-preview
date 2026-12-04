"""Explicit, pre-run user decisions stored with the owning conversation turn."""
import hashlib
import json
import re

# A clause starts at a sentence boundary. Suppress quoted examples and code before
# matching directives; preserve the original text for the scope shown to the user.
_QUOTED = re.compile(r'''(?s:```.*?```|`[^`\n]*`|“[^”]*”|‘[^’]*’|「[^」]*」|"[^"\n]*"|(?<!\w)'[^'\n]*'(?!\w))''')
_SENTENCES = re.compile(r'[^。！？；\n!?;]+')
_BOUNDARY = re.compile(r'(?<!\d)\.(?=\s|$)')
_ZH_ASK = re.compile(
    r'^(?:请)?(?:在?(?:开始|执行|操作)(?:之)?前[，, ]*)?(?:请|务必|必须)?(?:先)?'
    r'(?:向我(?:询问|确认)|询问我|问(?:一下)?我(?:的)?|(?:跟|和|与)我确认|让我确认)(?P<subject>.+?)'
    r'(?:[，,\s]*(?:并且|并|然后)?(?:请)?(?:等待|等到|等)(?:我的?|本人)(?:的)?(?:答复|回答|回复|确认|同意)|'
    r'[，,\s]*(?:收到|得到|获得)(?:我的?)(?:同意|确认|答复|回复)|[，, ]*我(?:回复|答复|确认)后再|[，,\s]*(?:确认后|再(?:开始|执行|动手)))')
_EN_ASK = re.compile(
    r'^(?:(?P<before>before (?:you (?:start|begin|proceed)|starting|proceeding|execution))[, ]+)?'
    r'(?:please )?(?:first )?(?:ask me (?:for |about |to (?:confirm|specify) )?|confirm with me |check with me (?:about |on )?)'
    r'(?P<subject>.+?)(?:(?:,? and |,? then |, )?(?:wait for my (?:answer|reply|response|confirmation))'
    r'| before (?:you (?:start|begin|proceed)|starting|proceeding|executing|execution)|$)', re.I)
_APPROVAL = re.compile(
    r'^(?:please )?(?:wait for|get|obtain|ask for|request) my (?:explicit )?(?:approval|permission|authorization|confirmation) before (?P<en>.+)'
    r'|^(?:请|必须|务必)?(?:先)?(?:等(?:待|到)?|得到|获得)(?:我(?:的)?)(?:批准|授权|确认|同意)(?:后)?[，, ]*(?:再|才(?:能|可)?)(?P<zh>.+)',re.I)
_UNTIL = re.compile(r"^(?:do not|don't) (?:start|begin|proceed|execute) until I (?P<verb>confirm|approve) (?P<subject>.+)$", re.I)
_PLAN = re.compile(
    r'^(?:请|务必|必须)?(?:在)?(?:执行前|开始前)?[，, ]*(?:请)?(?:先)?'
    r'(?:给我看|给我|列出|展示|提供|提交|拟定|让我确认|让我审批|向我展示|把)(?:.{0,24}?)(?:计划|方案)'
    r'.{0,50}?(?:等我确认|等我批准|等我同意|等待我的(?:确认|批准|同意)|经我确认|供我确认|'
    r'我确认后|确认后再|批准后再|同意后再|让我(?:确认|批准))'
    r'|^(?:before (?:you start|starting|proceeding),? )?(?:please )?(?:first )?'
    r'(?:show|share|present|submit|give|draft|provide|propose) .{0,36}?plan\b.{0,70}?'
    r'(?:my (?:explicit )?(?:approval|confirmation)|until I (?:approve|confirm)|for (?:me to approve|approval))',re.I)
_STOP = re.compile(
    r'^(?:先别执行|别执行|先不要执行|不要执行|取消(?:执行|任务)?|停止执行)'
    r'(?:[，,。！! .]|$)|^(?:stop|cancel|do not proceed|don.t proceed)(?:[,.! ]|$)', re.I)
_DENY = re.compile(r'^(?:不同意|不批准|拒绝(?:执行)?)(?:[，,。！! .]|$)|^(?:no|deny|reject)(?:[,.! ]|$)', re.I)
_CONTROL = {'approve', 'deny', 'reject', 'retry', 'skip', 'stop', '批准', '拒绝', '重试', '跳过'}
_NO_INFORMATION = {'不知道', '不清楚', '暂未确定', "i don't know", 'not sure', 'unsure', 'unknown'}
_YES = re.compile(r'(?:approve[d]?|yes|i approve(?: (?:this|the) (?:plan|action))?|confirm(?:ed)?|proceed|同意|批准|确认|可以执行|同意(?:按(?:此|该)计划)?执行|确认执行)[。.!！]?',re.I)


def directives(text):
    masked = _QUOTED.sub(lambda match: ' ' * len(match[0]), text)
    for sentence in _SENTENCES.finditer(masked):
        line = sentence[0]
        start = 0
        for stop in [*(_BOUNDARY.finditer(line)), None]:
            end = stop.start() if stop else len(line)
            clause = line[start:end].strip()
            original = text[sentence.start()+start:sentence.start()+end].strip()
            start = stop.end() if stop else end
            if not clause:
                continue
            if _PLAN.match(clause):
                yield 'plan', original, original
                continue
            until = _UNTIL.fullmatch(clause)
            if until:
                if until['verb'].lower() == 'approve':
                    yield 'action', original, original
                else:
                    yield 'information', until['subject'], f"Please confirm {until['subject']} before starting."
                continue
            approval = _APPROVAL.match(clause)
            if approval:
                yield 'action', original, original
                continue
            zh = _ZH_ASK.match(clause)
            en = _EN_ASK.match(clause)
            if not zh and not (en and (en['before'] or en.end('subject') < en.end())):
                continue
            subject = (zh or en)['subject'].strip(' ,，')
            topics = re.split(r'、|以及|和| and ',subject,flags=re.I)
            for topic in filter(None,topics):
                question = f'执行前，请确认{topic}。' if zh else f'Before starting, please specify {topic}.'
                yield 'information', topic, question
            if re.search(r'(?:我的?(?:同意|批准)|my (?:approval|permission))', clause,re.I):
                yield 'action', original, original


def _digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def _plan_preview(raw, frozen, request):
    """Build the proposal from exactly the task and checks the executor will receive."""
    checks = frozen.get('checks',[])
    paths = list(dict.fromkeys(c['path'] for c in checks if c.get('path')))
    criteria = []
    outputs = {row['path']:row for row in raw.get('outputs',[])}
    for check in checks:
        path = check.get('path','')
        kind = check.get('kind','')
        condition = {'sha256':'精确内容','json_schema':'JSON 结构','exists':'文件存在',
                     'contains':'包含指定文本','command':'命令验证'}.get(kind,kind)
        expected = outputs.get(path,{}).get('expected') or check.get('expected') or check.get('command')
        criteria.append(f'{path}：{condition}' + (f'（{expected}）' if expected else ''))
    if frozen.get('rubric'):
        criteria.append(frozen['rubric'])
    inputs = list(frozen.get('inputs',{}))
    steps = ['读取并核对资料：'+'、'.join(inputs)] if inputs else []
    for item in frozen.get('work_contract',{}).get('active',[]):
        if item.get('quote'):
            steps.append(item['quote'])
    steps.extend('按要求生成 '+path for path in paths)
    steps.append('逐项验收：'+'；'.join(criteria))
    return {'goal':raw.get('objective') or frozen.get('objective') or request,'steps':steps,'outputs':paths,'acceptance':criteria}


def is_denial(answer):
    text = answer.strip()
    return bool(_STOP.match(text) or _DENY.match(text))


def confirmation_items(turn, summary=None):
    """Merge newly discovered directives with the durable item registry."""
    if summary is None:
        summary = turn.execution_summary or {}
    version = summary.get('requirements_version', 1)
    raw = summary.get('_request_requirements') or {}
    request = summary.get('_planning_request') or turn.question
    previous = {row['id']: row for row in summary.get('_confirmation_items', [])}
    definitions = {key:(row['kind'],row['subject'],row['prompt'])
                   for key,row in previous.items()}
    # Attachments and historical answer appendices never introduce instructions.
    for source in (request, raw.get('quality_requirements', '')):
        for kind, subject, prompt in directives(source):
            key = hashlib.sha256((kind+'\\0'+subject).encode()).hexdigest()
            definitions.setdefault(key,(kind,subject,prompt))
    items = []
    for key, (kind, subject, prompt) in definitions.items():
        row = dict(id=key, kind=kind, subject=subject, prompt=prompt, question=prompt,
                   version=version, status='pending')
        if kind in {'action','plan'}:
            frozen = summary.get('_request_task') or {}
            scope = {'action':subject,'request':request,'version':version,
                     'inputs':raw.get('inputs',{}),'outputs':raw.get('outputs',[]),
                     'conditions':raw.get('quality_requirements',''),
                     'contract':frozen.get('work_contract',{})}
            facts = [item for item in summary.get('_clarification_answers',[]) if item.get('answer')]
            scope['answers'] = facts
            if kind == 'plan' and frozen:
                row['plan'] = _plan_preview(raw,frozen,request)
                row['plan_digest'] = _digest(row['plan'])
                scope['plan_digest'] = row['plan_digest']
            digest = _digest(scope)
            row['action_scope'] = digest
            details = [prompt]
            if kind=='plan' and 'plan' in row:
                plan=row['plan']
                details.extend(['目标：'+plan['goal'],'步骤：',*(f'{n}. {step}' for n,step in enumerate(plan['steps'],1)),
                                '交付：'+'、'.join(plan['outputs']), '验收：'+'；'.join(plan['acceptance'])])
            if facts:
                details.extend(item['question']+' '+item['answer'] for item in facts)
            details += [f'要求版本 {version}，操作标识 {digest[:12]}。']
            if summary.get('revision_of'):
                details.append('本轮变更：'+request)
            if scope['inputs']:
                details.append('资料：'+'、'.join(scope['inputs']))
            if scope['outputs']:
                details.append('交付：'+'、'.join(item['path'] for item in scope['outputs']))
            details.append('同意请回复“批准”或“approve”，拒绝请回复“不同意”或“reject”。')
            row['question'] = '\n'.join(details)
        old = previous.get(key,{})
        if old.get('version') == version and old.get('action_scope') == row.get('action_scope'):
            row.update({k:old[k] for k in ('status','answer','request_id') if k in old})
        items.append(row)
    return items


def next_confirmation(turn):
    return next((item for item in confirmation_items(turn) if item['status']=='pending' and (item['kind']!='plan' or item.get('plan_digest'))), None)


def record_confirmation(summary, pending, answer):
    """Update only the item named by the live request, inside the same row lock."""
    key = pending.get('confirmation_id')
    if key is None:
        return True
    version = summary.get('requirements_version', 1)
    if pending.get('requirements_version') != version:
        return False
    rows = list(summary.get('_confirmation_items', []))
    for i, row in enumerate(rows):
        if row['id'] == key and row['version'] == version and row['status'] == 'pending':
            if row.get('action_scope') != pending.get('action_scope'):
                return False
            if row['kind'] == 'plan':
                preview=pending.get('value',{}).get('plan')
                if not preview or not row.get('plan_digest') or row['plan_digest']!=pending.get('plan_digest') or _digest(preview)!=row['plan_digest']:
                    return False
            text = answer.strip()
            has_approval = any(other['kind'] in {'action', 'plan'} for other in rows)
            denial = _STOP.match(text) or (_DENY.match(text) and (row['kind'] != 'information' or has_approval))
            if not denial and row['kind'] == 'information' and (
                    text.casefold().rstrip('。.!！?？') in _CONTROL | _NO_INFORMATION
                    or (has_approval and _YES.fullmatch(text))):
                return False
            if not denial and row['kind'] in {'action','plan'} and not _YES.fullmatch(answer.strip()):
                return False
            rows[i] = {**row, 'status':'denied' if denial else 'answered', 'answer':answer, 'request_id':pending['id']}
            summary['_confirmation_items'] = rows
            return True
    return False

class ConfirmationError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def check_submission(turn, decision):
    """Classify explicit intake conflicts without consuming any state."""
    summary = turn.execution_summary or {}
    pending = summary.get('pending_input') or {}
    ids = set(decision) if isinstance(decision,dict) else set()
    receipts = summary.get('_confirmation_receipts',{})
    version = summary.get('requirements_version',1)
    if ids & receipts.keys():
        duplicate = len(ids)==1 and receipts[next(iter(ids))]['version']==version
        raise ConfirmationError('confirmation_duplicate' if duplicate else 'confirmation_stale',
                                '这次答复已处理。' if duplicate else '待确认事项已更新。')
    if not pending.get('confirmation_id'):
        return
    if ids != {pending['id']} or pending.get('requirements_version') != version:
        raise ConfirmationError('confirmation_stale','待确认事项已更新，请查看当前事项。')
    expected = next((item for item in confirmation_items(turn) if item['id']==pending['confirmation_id']),{})
    persisted = next((item for item in summary.get('_confirmation_items',[]) if item['id']==pending['confirmation_id']),{})
    if not persisted or expected.get('status')!='pending' or any(
            expected.get(k)!=pending.get(k) or expected.get(k)!=persisted.get(k) for k in ('action_scope','plan_digest')):
        raise ConfirmationError('confirmation_stale','确认范围或计划版本已变更。')
    if expected['kind']=='plan' and (not expected.get('plan_digest') or _digest(pending['value'].get('plan'))!=expected['plan_digest']):
        raise ConfirmationError('confirmation_stale','已有计划与确认凭据不一致。')
    answer = decision[pending['id']]
    if not isinstance(answer,str) or not answer.strip() or len(answer)>20000 or not record_confirmation(dict(summary),pending,answer):
        raise ConfirmationError('confirmation_ambiguous','请针对当前事项提供明确答复。')
