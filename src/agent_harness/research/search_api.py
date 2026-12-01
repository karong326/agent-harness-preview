"""使用认证搜索获取有数量限制的线索，不得以摘要替代页面证据。"""
import json
import os
import httpx
from agent_harness.research.browser import validate_url

ENDPOINT='https://api.tavily.com/search'


def run_api_search(store,config,query):
    failure={'url':ENDPOINT,'title':'Tavily 搜索','status':'failed','text':'','links':[],
             'page_kind':'search','attempted':False}
    if not config.enabled or config.provider!='tavily':
        return {**failure,'error':'搜索服务尚未启用。'}
    key=os.environ.get(config.api_key_env,'').strip()
    if not key:return {**failure,'error':'搜索服务尚未配置密钥，未发起请求。'}
    if not query.strip() or len(query)>1000:raise ValueError('搜索词必须为1至1000个字符')
    context=getattr(store,'context',None)
    records=([e['data'] for e in context.ledger.events(context.run_id) if e['type']=='web_evidence']
             if context else list(store.records.values()))
    attempts=[r for r in records if r.get('url')==ENDPOINT]
    if len(attempts)>=config.max_searches:
        return {**failure,'status':'blocked','error':'本轮搜索次数已达上限，未重复请求；请使用已取得的线索。'}
    try:
        with httpx.Client(timeout=20,follow_redirects=False) as client:
            response=client.post(ENDPOINT,headers={'Authorization':'Bearer '+key},json={
                'query':query.strip(),'search_depth':'basic','max_results':config.max_results,
                'include_answer':False,'include_raw_content':False,'include_images':False})
        if response.status_code!=200:
            return store.save({**failure,'attempted':True,'error':f'搜索服务返回 HTTP {response.status_code}，没有取得可用线索。'})
        if len(response.content)>1_000_000:raise ValueError('搜索响应超过限制')
        payload=response.json();leads=[]
        if not isinstance(payload,dict) or not isinstance(payload.get('results'),list):raise ValueError('搜索响应无效')
        for item in payload.get('results',[])[:config.max_results]:
            if not isinstance(item,dict):continue
            try:url=validate_url(str(item['url']),resolve=False)
            except (ValueError,KeyError,TypeError):continue
            leads.append({'title':str(item.get('title',''))[:300],'url':url,'snippet':str(item.get('content',''))[:1200]})
        text=json.dumps(leads,ensure_ascii=False).replace(key,'[redacted]')
        safe=json.loads(text)
        return store.save({'url':ENDPOINT,'requested_url':ENDPOINT,'title':'Tavily 搜索结果',
            'status':'ok' if safe else 'empty','page_kind':'search','attempted':True,'text':text,
            'links':[{'id':i,'url':x['url'],'text':x['title']} for i,x in enumerate(safe)],
            'notice':'这些是搜索服务实际返回的线索与摘要，不是已读取的原网页事实；继续打开来源核验。'})
    except (httpx.HTTPError,ValueError,TypeError,KeyError) as error:
        return store.save({**failure,'attempted':True,'error':f'搜索服务请求未完成（{type(error).__name__}），未取得可核验线索。'})
