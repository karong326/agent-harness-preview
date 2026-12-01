'持久化进度策略；绝不只凭工具名推断工作停滞。'
import hashlib
import json
import posixpath


def request_fingerprint(tool, arguments):
    return hashlib.sha256(json.dumps([tool,arguments],ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()


def run_events(ledger,run_id):
    after=0
    while True:
        batch=ledger.events(run_id,after=after)
        if not batch:return
        yield from batch
        after=batch[-1]['id']


def evidence_fingerprint(result):
    '比较证据本身，不比较每次调用的 ToolMessage 传输标识符。'
    if isinstance(result,dict) and result.get('type')=='tool' and 'content' in result:
        content=result['content']
        if isinstance(content,list):
            content=[{key:value for key,value in block.items() if key!='id'}
                if isinstance(block,dict) and block.get('type')=='text' and 'text' in block else block
                for block in content]
        result={'content':content,'artifact':result.get('artifact'),'status':result.get('status'),
                'name':result.get('name')}
    return request_fingerprint('result',result)


def stagnant_requests(events, threshold=8, agent='coordinator',file_threshold=None):
    pending={}; results={}
    def target(args):
        value=args.get('path') or args.get('file_path')
        if not isinstance(value,str) or not value:return None
        path=value.replace('\\','/')
        if ':' in path or path.startswith('//') or '..' in path.split('/'):return None
        return posixpath.normpath(path.lstrip('/')).casefold()
    for event in events:
        data=event.get('data',{})
        if event['type']=='human_response' or (event['type']=='phase' and data.get('phase')=='revising'):
            results.clear()
        call=(data.get('agent'),data.get('call_id'))
        if event['type']=='tool_start':
            pending[call]=(data.get('tool'),data.get('args',{}))
            continue
        if event['type']!='tool_end':continue
        info=pending.pop(call,None)
        if (data.get('mutating') and not data.get('failed')
                and data.get('tool') not in {'write_todos','publish_work','publish_result','compact_conversation','remember'}):
            changed=target(info[1]) if info and info[0] in {'write_file','replace_text','write_text','write_document','write_spreadsheet','edit_file'} else None
            if changed:
                results={key:value for key,value in results.items() if value[3] and value[3]!=changed}
            else:results.clear()  # 命令、移动等未绑定单一路径的副作用保持保守失效。
        if data.get('agent')!=agent or not info or data.get('failed'):continue
        tool,args=info;key=request_fingerprint(tool,args)
        digest=evidence_fingerprint(data.get('result'))
        previous,count,_,_=results.get(key,(None,0,tool,None))
        path=target(args) if tool in {'read_file','read_text','read_document'} else None
        results[key]=(digest,count+1 if previous==digest else 1,tool,path)
    return {key:tool for key,(_,count,tool,_) in results.items()
        if count>=(file_threshold if file_threshold is not None and tool in {'read_file','read_text','read_document'} else threshold)}


def valid_plan(event, execution_id=0):
    if event and event.get('id',execution_id)<execution_id:
        return False
    todos=(event or {}).get('data',{}).get('todos',[])
    return bool(todos) and all(isinstance(item.get('content'),str) and item['content'].strip()
                              and item.get('status') in {'pending','in_progress','completed'} for item in todos)
