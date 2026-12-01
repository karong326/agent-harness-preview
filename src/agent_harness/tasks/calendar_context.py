"""冻结两日周末出行的日期解释；只核对有明确标签的实际行程日期。"""
from copy import deepcopy
from datetime import date,timedelta
import re
from agent_harness.tasks.contracts import Finding


def update_weekend_window(previous,request,request_date,revision):
    old=previous.get('calendar_window')
    # 不把询问开放规则（例如周一是否闭馆）当成更改出行日期。
    replacement=bool(re.search(r'日期.{0,8}(?:改|换)|不是.{0,12}(?:周末|日期)|改到|改成.{0,10}(?:周末|月|日)',request))
    if old and not replacement:return deepcopy(old)
    history='\n'.join(x.get('text','') for x in previous.get('request_history',[]))
    context=history+'\n'+request
    if not (re.search(r'两天|两日|2天',context) and re.search(r'行程|出行|旅游|旅行|游玩|去.{1,12}两天',context)):
        return None
    relative=re.search(r'再下一个周末|下下个周末|下个周末',request)
    if not relative or not request_date:return None
    base=date.fromisoformat(request_date)
    days=(5-base.weekday())%7 or 7
    start=base+timedelta(days=days+(7 if relative.group()!='下个周末' else 0))
    return {'start':start.isoformat(),'end':(start+timedelta(days=1)).isoformat(),
            'reference_date':base.isoformat(),'quote':request,'revision':revision,
            'assumption':True,'source':'relative_weekend'}


def weekend_findings(task,workspace):
    window=task.work_contract.get('calendar_window') or {}
    if not window:return []
    start=date.fromisoformat(window['start']);end=date.fromisoformat(window['end'])
    findings=[]
    for path in sorted({c.path for c in task.checks if c.path}):
        if task.work_contract.get('files',{}).get(path,{}).get('mode')=='preserve':continue
        source=workspace.path(path)
        if not source.is_file() or source.stat().st_size>8_000_000:continue
        # 文档加载失败仍由统一的存在性/解析检查报告。
        try:
            from agent_harness.artifacts.document_tools import read_document
            text=read_document(workspace,path)['text']
        except (ValueError,OSError,UnicodeError):continue
        checked=[];invalid=[]
        for line in text.splitlines():
            label=re.sub(r'^[^A-Za-z0-9\u3400-\u9fff]+','',line)
            date_label=re.match(r'(?:(?:活动|出行|行程|旅行)日期|日期)[\s*]*[:：|]',label)
            day_heading=line.lstrip().startswith('#') and re.match(r'(?:第[一二三四五六七八九十0-9]+天|Day\s*\d+)',label,re.I)
            if not date_label and not day_heading:continue
            for match in re.finditer(r'(?:(\d{4})[年/-])?(\d{1,2})[月/-](\d{1,2})日?',label):
                years=[int(match[1])] if match[1] else sorted({start.year,end.year})
                candidates=[]
                for year in years:
                    try:candidates.append(date(year,int(match[2]),int(match[3])))
                    except ValueError:pass
                if not candidates:continue
                checked.append(line[:300])
                if not any(start<=d<=end for d in candidates):invalid.append(line[:300])
        if checked:
            expected=f'{start.isoformat()} 至 {end.isoformat()}'
            findings.append(Finding(check='日期范围核对：'+path,passed=not invalid,
                evidence='\n'.join(dict.fromkeys(checked)),
                feedback=('实际行程日期偏离已采用的周末解释：'+expected+'；依据：'+window['quote']+
                          '。普通内容修改不改变出行日期；明确变更时使用新基准。') if invalid else ''))
    return findings
