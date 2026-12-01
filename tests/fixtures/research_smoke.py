"""显式联网的网页调查冒烟测试，不使用模型、不登录、不下单。

从项目真实工具工厂创建搜索与页面读取工具，证据保存在独立 runtime/research-smoke。
传入关键词后只搜索一次、读取一个实际结果及一个观察到的购买链接；打印精简状态。
这是诊断脚本，不把网络可用性或零售价格作为离线回归测试的固定断言。
"""
import json
import sys
from pathlib import Path

from agent_harness.tasks.contracts import Check, ModelConfig, Settings, Task
from agent_harness.extensions.plugins import ToolContext
from agent_harness.research import create_tools
from agent_harness.engine.runtime import Harness
from agent_harness.artifacts.workspace import Workspace


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    root = Path(__file__).resolve().parents[2] / 'runtime' / 'research-smoke'
    h = Harness(Settings(data_dir=str(root), skills_dir=str(root/'skills'), console_events=False,
                         model=ModelConfig(model='not-used',base_url='http://localhost/v1')))
    run_id = h.create(Task(user_id='browser-smoke', objective='Read public shopping pages; no model call.',
                         checks=[Check(kind='exists',path='smoke.json')]))
    ws = Workspace(h.ledger.artifact_root(run_id))
    tools = {t.name:t for t in create_tools(ToolContext(ws,h.ledger,run_id,'browser-smoke'))}
    query = sys.argv[1] if len(sys.argv)>1 else 'DDR5 单条32GB 台式机'
    result = tools['web_open'].invoke({'url':query}) if query.startswith('https://') else tools['web_search'].invoke({
        'query':query, 'source':sys.argv[2] if len(sys.argv)>2 else 'smzdm'})
    outputs = [result]
    links = result.get('links',[])
    link = next((v for v in links if '/p/' in v['url'] and 'smzdm.com' in v['url']),None)
    if link:
        detail = tools['web_follow'].invoke({'evidence_id':result['evidence_id'],'link_id':link['id']})
        outputs.append(detail)
        buy = next((v for v in detail.get('links',[]) if 'go.smzdm.com' in v['url'] or '去购买' in v['text']),None)
        if buy:
            outputs.append(tools['web_follow'].invoke({'evidence_id':detail['evidence_id'],'link_id':buy['id']}))
    ws.write('smoke.json',json.dumps(outputs,ensure_ascii=False,indent=2))
    h.ledger.status(run_id,'succeeded' if outputs and all(r.get('status')=='ok' for r in outputs) else 'failed')
    print(json.dumps({'run_id':run_id,'workspace':str(ws.root),'pages':[
        {k:r.get(k) for k in ('url','title','status','http_status','error','evidence_id','path')} |
        {'text_preview':r.get('text','')[:900], 'links':r.get('links',[])[:10]} for r in outputs]},ensure_ascii=False,indent=2))
