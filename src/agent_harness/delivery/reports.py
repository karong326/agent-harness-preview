'依据交付物事实提供兜底报告；不增加模型调用，也不推断成功。'
import csv
import io
import json
import re
from agent_harness.artifacts.document_tools import read_document


def artifact_report(task,workspace):
    summaries=[];limits=[]
    for path in dict.fromkeys(check.path for check in task.checks if check.path):
        if not workspace.path(path).is_file():continue
        try:
            loaded=read_document(workspace,path)
            if workspace.path(path).suffix.lower() in {'.csv','.tsv'}:
                rows=list(csv.reader(io.StringIO(loaded['text']),delimiter='\t' if path.endswith('.tsv') else ','))
                description=f"{max(0,len(rows)-1)} 行数据；列："+'、'.join(rows[0][:8]) if rows else '空表格'
            elif loaded['parser']=='xlsx':
                sheets=json.loads(loaded['text'])['sheets']
                description='工作表：'+'、'.join(sheet['name'] for sheet in sheets)+'；实际内容已加载，公式缓存限制见文件核对记录。'
            else:
                lines=[]
                for line in loaded['text'].splitlines():
                    if re.fullmatch(r'[\s|:\-*_=]+',line or ' '):continue
                    text=re.sub(r'^\s*(?:#{1,6}\s+|>\s*|[-*]\s+)','',line.strip())
                    text=re.sub(r'\*\*(.+?)\*\*',r'\1',text)
                    text=re.sub(r'`([^`]+)`',r'\1',text)
                    if '|' in text:
                        text=' / '.join(x.strip() for x in text.strip('|').split('|'))
                    if text and text not in lines:lines.append(text)
                preview='；'.join(lines)
                description='正文预览：'+preview[:120]+('…' if len(preview)>120 else '')
            summaries.append(f'- {path}：{description}')
        except Exception:
            limits.append(f'{path} 未能加载为可读内容，不能据此提供内容摘要。')
    return {'summary':'交付文件概览（完整内容见文件）：\n'+'\n'.join(summaries),'limitations':limits,'source':'artifact_readback'}
