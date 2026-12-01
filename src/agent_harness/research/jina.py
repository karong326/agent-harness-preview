"""通过认证的Jina服务搜索和读取来源，证据按账号共享。搜索返回正文仅是来源观察，不保证内容正确；不完整正文继续标为不完整，不自动回退浏览器或重复读取。"""
import json
import os
import re
from urllib.parse import quote, urlsplit

import httpx

from agent_harness.research.browser import validate_url, page_status


def observations(store):
    context = getattr(store, 'context', None)
    if not context:
        return list(store.records.values())
    return [store.get(event['data']['evidence_id'])
            for event in context.ledger.events(context.run_id)
            if event['type'] == 'web_evidence']


def snapshot(store, row):
    return store.get(row['evidence_id']) if row.get('evidence_id') else row


def window(record, offset=0):
    text = record.get('text', '')
    links = record.get('links', [])
    return record | {'text': text[offset:offset+14000], 'offset': offset,
                     'links': links[:35],
                     'next_offset': offset+14000 if len(text)>offset+14000 else None,
                     'next_link_offset': 35 if len(links)>35 else None}


def page_record(data, requested_url, key):
    url = validate_url(str(data.get('url') or requested_url), resolve=False)
    raw = str(data.get('content') or '')
    text = raw[:160000].replace(key, '[redacted]')
    warning = str(data.get('warning') or '')[:500].replace(key, '[redacted]')
    status = page_status(str(data.get('title') or ''), text, data.get('httpStatus', 200))
    if warning or len(raw)>160000 or (text.strip() and len(text.strip())<200):
        status = 'partial' if status == 'ok' else status
    links = []
    for title, target in re.findall(r'\[([^\]\n]{1,250})\]\((https?://[^\s)]+)\)', text):
        try:
            target = validate_url(target, resolve=False)
        except ValueError:
            continue
        if target not in {item['url'] for item in links}:
            links.append({'id':len(links)+1, 'text':title, 'url':target})
        if len(links)>=180:
            break
    return {'url':url, 'requested_url':requested_url, 'title':str(data.get('title') or '')[:300],
            'text':text, 'links':links, 'status':status, 'page_kind':'page',
            'provider':'jina', 'warning':warning, 'truncated':len(raw)>160000,
            'notice':'服务实际返回的来源正文；请核对相关性、日期与完整性，不得仅凭HTTP成功推定内容正确。'}


class JinaReader:
    def __init__(self, store, settings=None):
        self.store = store
        self.settings = settings or getattr(getattr(store, 'context', None), 'settings', None)

    def request(self, endpoint, requested_url):
        config = getattr(self.settings, 'jina', None)
        key = os.getenv(config.api_key_env if config else 'HARNESS_JINA_API_KEY', '').strip()
        if not config or not config.enabled or not key:
            raise ValueError('Jina读取或搜索已停用或缺少API密钥，未发起请求')
        with httpx.Client(timeout=config.timeout, follow_redirects=False) as client:
            with client.stream('GET', endpoint, headers={'Authorization':'Bearer '+key,
                                                       'Accept':'application/json'}) as response:
                if response.status_code!=200:
                    raise ValueError(f'Jina返回HTTP状态 {response.status_code}')
                content = bytearray()
                for part in response.iter_bytes():
                    content.extend(part)
                    if len(content)>2_000_000:
                        raise ValueError('Jina响应超过大小限制')
        payload = json.loads(content)
        if not isinstance(payload, dict) or payload.get('code')!=200:
            raise ValueError('Jina响应未包含成功结果')
        return payload.get('data'), key

    def read(self, url, offset=0):
        if not 0<=offset<=160000:
            raise ValueError('读取偏移量超出范围')
        validate_url(url)  # Public DNS/IP boundary before sending a URL to an external service.
        rows = observations(self.store)
        for row in reversed(rows):
            if row.get('url')==url and row.get('status')=='ok':
                saved = snapshot(self.store, row)
                if saved.get('page_kind')=='page':
                    return window(saved, offset) | {'reused':True, 'attempted':False}
        host = urlsplit(url).hostname
        failures = 0
        for row in reversed(rows):
            if urlsplit(row.get('requested_url') or row.get('url') or '').hostname != host:
                continue
            if row.get('status')=='ok':
                break
            failures += 1
        limit = getattr(self.settings, 'max_web_reads', 16)
        if len(rows)>=limit or failures>=getattr(self.settings, 'max_web_source_failures', 2):
            return {'url':url, 'status':'blocked', 'text':'', 'links':[], 'attempted':False,
                    'error':'来源失败或网页读取预算已用尽，请使用已保存证据或其他来源。'}
        try:
            data, key = self.request('https://r.jina.ai/'+url, url)
            if not isinstance(data, dict):
                raise ValueError('正文读取结果无效')
            record = page_record(data, url, key) | {'attempted':True}
        except (httpx.HTTPError, ValueError, TypeError) as error:
            record = {'url':url, 'requested_url':url, 'status':'failed', 'text':'', 'links':[], 'attempted':True,
                      'provider':'jina', 'page_kind':'page', 'error':f'Jina读取不可用（{type(error).__name__}）；未接受任何正文。'}
        return window(self.store.save(record), offset)

    def search(self, query):
        if not query.strip() or len(query)>1000:
            raise ValueError('搜索词必须为1至1000个字符')
        endpoint = 'https://s.jina.ai/'+quote(query.strip(), safe='')
        rows = observations(self.store)
        if sum(row.get('provider')=='jina-search' for row in rows)>=4:
            return {'url':'https://s.jina.ai/', 'status':'blocked', 'text':'', 'links':[],
                    'attempted':False, 'error':'Jina搜索预算已用尽'}
        base = {'url':'https://s.jina.ai/', 'provider':'jina-search', 'page_kind':'search',
                'title':'Jina 搜索', 'text':'', 'links':[], 'source_bodies':[], 'status':'failed'}
        try:
            data, key = self.request(endpoint, endpoint)
            if not isinstance(data, list):
                raise ValueError('搜索结果无效')
            for item in data[:5]:
                if not isinstance(item, dict):
                    continue
                try:
                    url = validate_url(str(item.get('url') or ''))
                    record = page_record(item, url, key)
                except ValueError:
                    continue
                saved = self.store.save(record | {'origin':'search_body'})
                base['links'].append({'id':len(base['links'])+1, 'url':url, 'text':record['title']})
                base['source_bodies'].append({'evidence_id':saved['evidence_id'], 'url':url,
                    'status':record['status'], 'title':record['title'], 'excerpt':record['text'][:1800]})
            base['status'] = 'ok' if base['links'] else 'empty'
            base['text'] = json.dumps(base['source_bodies'], ensure_ascii=False)
            base['notice'] = '来源正文已保存；使用证据编号调用web_evidence读取全文。只补读缺失事实，不完整来源不等于已经核验。'
        except (httpx.HTTPError, ValueError, TypeError) as error:
            base['error'] = f'Jina搜索不可用（{type(error).__name__}）；未接受任何搜索结果。'
        return self.store.save(base)
