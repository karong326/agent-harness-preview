"""网页调查插件的证据、网络边界和交付契约测试。

测试只使用固定网页材料，不拿在线价格当断言；真实联网另做明确标记的冒烟验证。
记录从 EvidenceStore 进入账本，报告必须引用真实存在且未修改的页面片段。
"""
import json

import pytest

def test_web_failure_budget_survives_reader_recreation(evidence, monkeypatch):
    from agent_harness.research.browser import BrowserReader
    for _ in range(2):
        evidence.save({'requested_url':'https://www.bing.com/search?q=old','url':'https://cn.bing.com/search?q=old',
                       'status':'empty','text':'','title':'','links':[]})
    monkeypatch.setattr('agent_harness.research.browser.subprocess.Popen',lambda *a,**k: pytest.fail('must not repeat unavailable source'))
    result=BrowserReader(evidence).read('https://www.bing.com/search?q=different')
    assert not result['attempted'] and result['limit_reason']=='source_failures'
    assert 'evidence_id' not in result
    assert len([e for e in evidence.context.ledger.events(evidence.context.run_id) if e['type']=='web_evidence'])==2

def test_total_web_budget_does_not_reset_on_new_hostname(evidence, monkeypatch):
    from agent_harness.research.browser import BrowserReader
    for _ in range(16):
        evidence.save({'url':'https://example.com/','status':'ok','text':'facts','title':'','links':[]})
    monkeypatch.setattr('agent_harness.research.browser.subprocess.Popen',lambda *a,**k: pytest.fail('budget must prevent network request'))
    assert BrowserReader(evidence).read('https://another.example.com/')['limit_reason']=='read_budget'

def test_soft_404_is_not_accepted_as_source_content():
    from agent_harness.research.browser import page_status
    assert page_status('404,您访问的页面已经不存在!', '导航和推荐文章',200)=='failed'
    assert page_status('Page Not Found','navigation',200)=='failed'
    assert page_status('成都博物馆参观指南','开放与预约信息',200)=='ok'


def test_web_search_uses_configured_priority_and_exact_provider(tmp_path, monkeypatch):
    from agent_harness.research import create_tools
    from agent_harness.tasks.contracts import SearchProviderConfig
    from agent_harness.artifacts.workspace import Workspace
    from agent_harness.research.browser import BrowserReader
    h=Harness(settings(tmp_path))
    run_id=h.create(task())
    cfg=settings(tmp_path,search_providers=[SearchProviderConfig(name='general',url_template='https://example.com/search?q={query}',priority=1)])
    context=ToolContext(Workspace(h.ledger.artifact_root(run_id)),h.ledger,run_id,'alice',settings=cfg)
    monkeypatch.setattr(BrowserReader,'read',lambda self,url:{'url':url,'status':'ok'})
    search=next(t for t in create_tools(context) if t.name=='web_search')
    assert 'general' in search.description
    assert search.invoke({'query':'成都'})['url'].startswith('https://example.com/search?q=')
    with pytest.raises(ValueError,match='未配置或未启用.*general'):
        search.invoke({'query':'成都','source':'unconfigured'})

from agent_harness.extensions.plugins import ToolContext
from agent_harness.engine.runtime import Harness
from test_harness import settings, task


@pytest.fixture
def evidence(tmp_path):
    from agent_harness.research.evidence import EvidenceStore
    h = Harness(settings(tmp_path))
    run_id = h.create(task())
    from agent_harness.artifacts.workspace import Workspace
    return EvidenceStore(ToolContext(Workspace(h.ledger.artifact_root(run_id)), h.ledger, run_id, 'alice'))


@pytest.fixture
def linked_evidence(tmp_path):
    """Create real Run inputs so the candidate list is immutable in the ledger."""
    from agent_harness.research.evidence import EvidenceStore
    from agent_harness.artifacts.workspace import Workspace
    h = Harness(settings(tmp_path))
    urls = ['https://item.jd.com/123.html', 'https://item.jd.com/789.html']
    linked_task = task().model_copy(update={'inputs': {'candidate-links.json': json.dumps({'urls':urls})}})
    run_id = h.create(linked_task)
    return EvidenceStore(ToolContext(Workspace(h.ledger.artifact_root(run_id)), h.ledger, run_id, 'alice'))


def record(evidence):
    return evidence.save({'url':'https://item.jd.com/123.html', 'title':'测试商品',
        'status':'ok', 'text':'测试商品 DDR5 单条32GB。单价 699.00 元。会员领券，库存未知。',
        'links':[{'id':1,'text':'商家链接','url':'https://item.jd.com/456.html'}]})


def item(source):
    return {'title':'测试商品', 'specification':'DDR5 单条32GB',
        'url':source['url'], 'evidence_id':source['evidence_id'],
        'quote':'测试商品 DDR5 单条32GB。单价 699.00 元。会员领券，库存未知。',
        'unit_price':'699.00', 'quantity':2, 'currency':'CNY',
        'conditions':['会员领券'], 'unknowns':['库存','运费'], 'reason':'符合规格 <script>alert(1)</script>，需确认优惠资格'}


def test_report_validates_sources_calculates_exactly_and_escapes_html(evidence):
    source = record(evidence)
    result = evidence.report([item(source)])
    data = json.loads(evidence.context.workspace.path('purchase-list.json').read_text(encoding='utf-8'))
    assert data['items'][0]['estimated_total'] == '1398.00'
    assert data['items'][0]['price_status'] == 'page_displayed'
    assert data['items'][0]['observed_at'] == source['observed_at']
    html = evidence.context.workspace.path('purchase-report.html').read_text(encoding='utf-8')
    assert '<script>' not in html
    assert 'href="https://item.jd.com/123.html"' in html
    assert '不是结算承诺' in html
    assert len(result['artifacts']) == 3


@pytest.mark.parametrize('change',[
    {'quote':'没有出现的证据'}, {'unit_price':'599.00'},
    {'url':'https://item.jd.com/999.html'}, {'quantity':0}, {'quantity':1.5},
    {'title':'杜撰标题'}, {'specification':'DDR4 16GB'}, {'conditions':['全员无门槛']},
])
def test_report_rejects_unproven_claims(evidence, change):
    source = record(evidence)
    with pytest.raises(ValueError):
        evidence.report([item(source) | change])
    assert not evidence.context.workspace.path('purchase-list.json').exists()


def test_modified_or_unknown_evidence_is_rejected(evidence):
    source = record(evidence)
    with pytest.raises(ValueError):
        evidence.get('0' * 32)
    evidence.context.workspace.write(source['path'], '{}')
    with pytest.raises(ValueError, match='内容指纹'):
        evidence.get(source['evidence_id'])


def test_unknown_price_is_not_zero(evidence):
    source = record(evidence)
    evidence.report([item(source) | {'unit_price':None}])
    data = json.loads(evidence.context.workspace.path('purchase-list.json').read_text(encoding='utf-8'))
    assert data['items'][0]['estimated_total'] is None
    assert data['items'][0]['price_status'] == 'unverified'


def test_link_first_report_requires_every_source_observation(linked_evidence):
    """Skipping a supplied link cannot masquerade as a complete investigation."""
    source = record(linked_evidence)
    with pytest.raises(ValueError, match='未观察到'):
        linked_evidence.report([item(source)])
    assert not linked_evidence.context.workspace.path('purchase-list.json').exists()


def test_link_first_report_marks_blocked_source_without_fabricating_price(linked_evidence):
    """A failed candidate remains visible, while verified items remain usable."""
    source = record(linked_evidence)
    other = 'https://item.jd.com/789.html'
    linked_evidence.save({'requested_url':other, 'url':other, 'title':'安全检测中',
                   'status':'blocked', 'text':'', 'links':[]})
    linked_evidence.report([item(source)])
    data = json.loads(linked_evidence.context.workspace.path('purchase-list.json').read_text(encoding='utf-8'))
    assert data['status'] == 'research_only'
    assert data['unverified_sources'] == [{'url':other, 'status':'blocked'}]
    assert len(data['items']) == 1
    html = linked_evidence.context.workspace.path('purchase-report.html').read_text(encoding='utf-8')
    assert other in html
    assert '待确认' in html


def test_link_first_report_rejects_changed_source_list(linked_evidence):
    source = record(linked_evidence)
    linked_evidence.context.workspace.write('candidate-links.json', json.dumps({'urls':[source['url']]}))
    with pytest.raises(ValueError, match='发生变化'):
        linked_evidence.report([item(source)])


def test_link_first_later_block_does_not_contradict_selected_evidence(linked_evidence):
    source = record(linked_evidence)
    second = 'https://item.jd.com/789.html'
    linked_evidence.save({'url':second, 'status':'blocked', 'text':'', 'links':[]})
    linked_evidence.save({'url':source['url'], 'status':'blocked', 'text':'', 'links':[]})
    linked_evidence.report([item(source)])
    data = json.loads(linked_evidence.context.workspace.path('purchase-list.json').read_text(encoding='utf-8'))
    assert data['unverified_sources'] == [{'url':second, 'status':'blocked'}]
    assert '后续重读受阻' in data['warning']


def test_link_first_rejects_stale_selection_when_newer_page_is_readable(linked_evidence):
    old = record(linked_evidence)
    linked_evidence.save({'url':'https://item.jd.com/789.html', 'status':'blocked', 'text':'', 'links':[]})
    record(linked_evidence)
    with pytest.raises(ValueError, match='最新'):
        linked_evidence.report([item(old)])


def test_link_first_attestation_covers_blocked_source_and_frozen_links(linked_evidence):
    from agent_harness.tasks.contracts import Check, Task
    from agent_harness.validation.checks import verify
    ws = linked_evidence.context.workspace
    source = record(linked_evidence)
    blocked = linked_evidence.save({'requested_url':'https://item.jd.com/789.html',
        'url':'https://item.jd.com/789.html', 'status':'blocked', 'text':'', 'links':[]})
    linked_evidence.report([item(source)])
    contract = Task(user_id='alice', objective='report', checks=[Check(kind='recorded_artifact', path='purchase-list.json')])
    kwargs = {'ledger':linked_evidence.context.ledger, 'run_id':linked_evidence.context.run_id}
    assert verify(contract,ws,settings(ws.root),lambda *a,**k:None,**kwargs).passed
    original = ws.path(blocked['path']).read_text(encoding='utf-8')
    ws.write(blocked['path'],'{}')
    assert not verify(contract,ws,settings(ws.root),lambda *a,**k:None,**kwargs).passed
    ws.write(blocked['path'],original)
    ws.write('candidate-links.json',json.dumps({'urls':[source['url']]}))
    assert not verify(contract,ws,settings(ws.root),lambda *a,**k:None,**kwargs).passed


def test_unverified_price_link_does_not_claim_current_price(evidence):
    source = record(evidence)
    evidence.report([item(source) | {'unit_price':None}])
    html = evidence.context.workspace.path('purchase-report.html').read_text(encoding='utf-8')
    assert '查看商品与当前价格' not in html


def test_specification_number_is_not_a_price(evidence):
    source = evidence.save({'url':'https://item.jd.com/123.html', 'title':'Memory',
        'status':'ok', 'text':'测试商品 DDR5 单条32GB，频率6000MHz，页面没有价格。', 'links':[]})
    with pytest.raises(ValueError, match='单价'):
        evidence.report([item(source) | {'quote':source['text'],'unit_price':'32','conditions':[]}])


def test_page_title_and_adjacent_variant_price_are_valid_evidence(evidence):
    source = evidence.save({'url':'https://example.com/shop/phone/sku1',
        'title':'购买 手机X 256GB 白色 - 品牌官网', 'status':'ok', 'page_kind':'page',
        'text':'手机X 256GB 白色\nRMB 6,799\n或 RMB 284/月（24 期）', 'links':[]})
    candidate = item(source) | {'title':source['title'], 'specification':'手机X 256GB 白色',
        'quote':'手机X 256GB 白色\nRMB 6,799', 'unit_price':'6799', 'conditions':[]}
    evidence.report([candidate])
    data = json.loads(evidence.context.workspace.path('purchase-list.json').read_text(encoding='utf-8'))
    assert data['items'][0]['price_status'] == 'page_displayed'
    assert data['items'][0]['estimated_total'] == '13598.00'


@pytest.mark.parametrize('body,quote,price', [
    ('手机X 256GB 白色\n或 RMB 284/月（24 期）', '手机X 256GB 白色\n或 RMB 284/月', '284'),
    ('手机X 256GB 白色\n运费 RMB 10', '手机X 256GB 白色\n运费 RMB 10', '10'),
    ('手机X 256GB 白色\n手机X 512GB 黑色 RMB 8,999',
     '手机X 256GB 白色\n手机X 512GB 黑色 RMB 8,999', '8999'),
])
def test_adjacent_price_does_not_accept_financing_shipping_or_other_variant(evidence, body, quote, price):
    source = evidence.save({'url':'https://example.com/shop/phone/sku1',
        'title':'购买 手机X 256GB 白色 - 品牌官网', 'status':'ok', 'page_kind':'page',
        'text':body, 'links':[]})
    candidate = item(source) | {'title':source['title'], 'specification':'手机X 256GB 白色',
        'quote':quote, 'unit_price':price, 'conditions':[]}
    with pytest.raises(ValueError, match='单价'):
        evidence.report([candidate])


def test_report_tool_exposes_item_contract_without_derived_fields(evidence):
    from agent_harness.research import create_tools
    report = next(tool for tool in create_tools(evidence.context) if tool.name == 'write_purchase_report')
    schema = report.args_schema.model_json_schema()
    item_schema = schema['$defs']['PurchaseItem']
    assert 'evidence_id' in item_schema['properties']
    assert 'price_status' not in item_schema['properties']
    assert 'estimated_total' not in item_schema['properties']
    source = record(evidence)
    response = report.invoke({'items':[item(source)]})
    assert response['status'] == 'research_only'
    assert evidence.context.workspace.path('purchase-list.json').exists()


def test_pinned_request_uses_public_ip_not_second_dns_lookup(monkeypatch):
    from agent_harness.research.browser import pinned_target, _resolve_hostname
    _resolve_hostname.cache_clear()
    monkeypatch.setattr('socket.getaddrinfo',lambda *a,**k:[(2,1,6,'',('93.184.216.34',443))])
    target, host, sni, via_proxy = pinned_target('https://example.com/product?a=1')
    assert target == 'https://93.184.216.34/product?a=1'
    assert host == 'example.com'
    assert sni == 'example.com'
    assert via_proxy is False
    _resolve_hostname.cache_clear()


def test_proxy_fake_ip_requires_public_doh_proof(monkeypatch):
    from agent_harness.research import browser
    browser._resolve_hostname.cache_clear()
    monkeypatch.setattr('socket.getaddrinfo',lambda *a,**k:[(2,1,6,'',('198.18.0.69',443))])
    monkeypatch.setattr(browser,'_doh_addresses',lambda host:['93.184.216.34'])
    target, host, sni, via_proxy = browser.pinned_target('https://example.com/product?a=1')
    assert target == 'https://example.com/product?a=1'
    assert (host,sni,via_proxy) == ('example.com','example.com',True)
    browser._resolve_hostname.cache_clear()


def test_proxy_fake_ip_rejects_private_doh_answer(monkeypatch):
    from agent_harness.research import browser
    browser._resolve_hostname.cache_clear()
    monkeypatch.setattr('socket.getaddrinfo',lambda *a,**k:[(2,1,6,'',('198.18.0.69',443))])
    monkeypatch.setattr(browser,'_doh_addresses',lambda host:['127.0.0.1'])
    with pytest.raises(ValueError,match='私有'):
        browser.pinned_target('https://example.com/')
    browser._resolve_hostname.cache_clear()


def test_search_page_cannot_substantiate_report(evidence):
    source = evidence.save({'url':'https://www.bing.com/search?q=memory','title':'测试商品',
        'status':'ok','page_kind':'search','text':'测试商品 DDR5 单条32GB 单价699元','links':[]})
    with pytest.raises(ValueError, match='搜索结果'):
        evidence.report([item(source)|{'url':source['url'],'quote':source['text'],'conditions':[]}])


def test_expired_or_sold_out_detail_cannot_enter_purchase_report(evidence):
    text = '测试商品 DDR5 单条32GB。单价699元。该商品已过期或售罄。'
    source = evidence.save({'url':'https://item.jd.com/123.html','title':'测试商品',
        'status':'ok','page_kind':'page','text':text,'links':[]})
    with pytest.raises(ValueError,match='不可用'):
        evidence.report([item(source)|{'quote':text,'conditions':[]}])


def test_timed_out_worker_records_failure_and_terminates_only_owned_tree(evidence, monkeypatch):
    import subprocess
    import os
    from agent_harness.research.browser import BrowserReader
    class Hanging:
        pid = 123456
        calls = 0
        def communicate(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise subprocess.TimeoutExpired('worker',60)
            return '', ''
    killed = []
    monkeypatch.setattr(subprocess,'Popen',lambda *a,**k:Hanging())
    if os.name == 'nt':
        monkeypatch.setattr(subprocess,'run',lambda argv,**k:killed.append(argv))
    else:
        monkeypatch.setattr(os,'killpg',lambda pid,sig:killed.append(pid))
    result = BrowserReader(evidence).read('https://example.com/')
    assert result['status'] == 'failed'
    assert '60秒' in result['error']
    assert evidence.get(result['evidence_id'])['status'] == 'failed'
    assert killed == ([['taskkill','/PID','123456','/T','/F']] if os.name == 'nt' else [123456])


def test_security_challenge_is_blocked_even_with_body_text():
    from agent_harness.research.browser import page_status
    assert page_status('', '安全检测中', 202) == 'blocked'
    assert page_status('用户登录', '登录后查看价格', 200) == 'blocked'
    assert page_status('商品页', '', 200) == 'empty'
    assert page_status('商品页', '真实商品介绍', 200) == 'ok'
    assert page_status('搜索', '只有搜索导航', 200, search_has_results=False) == 'empty'


@pytest.mark.parametrize('quote,price,currency',[
    ('测试商品 DDR5 单条32GB 运费10元，商品699元', '10', 'CNY'),
    ('测试商品 DDR5 单条32GB 单价HK$699', '699', 'USD'),
    ('测试商品 DDR5 单条32GB 单价699美元', '699', 'CNY'),
])
def test_shipping_or_wrong_currency_cannot_become_unit_price(evidence, quote, price, currency):
    source = evidence.save({'url':'https://item.jd.com/123.html','title':'测试商品','status':'ok','text':quote,'links':[]})
    with pytest.raises(ValueError, match='单价'):
        evidence.report([item(source) | {'quote':quote, 'unit_price':price, 'currency':currency, 'conditions':[]}])


def test_recorded_artifact_check_rejects_forged_or_modified_report(evidence):
    from agent_harness.tasks.contracts import Check, Task
    from agent_harness.validation.checks import verify
    ws = evidence.context.workspace
    contract = Task(user_id='alice', objective='report', checks=[Check(kind='recorded_artifact', path='purchase-list.json')])
    cfg = settings(ws.root)
    kwargs = {'ledger':evidence.context.ledger,'run_id':evidence.context.run_id}
    ws.write('purchase-list.json','{}')
    assert not verify(contract,ws,cfg,lambda *a,**k:None,**kwargs).passed
    source = record(evidence)
    evidence.report([item(source)])
    assert verify(contract,ws,cfg,lambda *a,**k:None,**kwargs).passed
    ws.write('purchase-list.json','{}')
    assert not verify(contract,ws,cfg,lambda *a,**k:None,**kwargs).passed
    evidence.report([item(source)])
    ws.write(source['path'],'{}')
    assert not verify(contract,ws,cfg,lambda *a,**k:None,**kwargs).passed


@pytest.mark.parametrize('url',['http://127.0.0.1/', 'http://192.168.1.1/', 'http://[::1]/',
    'file:///C:/secret', 'javascript:alert(1)', 'https://user:pass@example.com/', 'http://example.com:8765/'])
def test_network_policy_rejects_private_or_credential_urls(url):
    from agent_harness.research.browser import validate_url
    with pytest.raises(ValueError):
        validate_url(url)


def test_search_encodes_query_and_dns_private_targets_are_rejected(monkeypatch):
    from agent_harness.research.browser import search_url, validate_url
    from urllib.parse import urlsplit, parse_qs
    assert parse_qs(urlsplit(search_url('DDR5 单条32GB & 台式机', 'smzdm')).query)['s'] == ['DDR5 单条32GB & 台式机']
    monkeypatch.setattr('socket.getaddrinfo',lambda *args,**kwargs:[(2,1,6,'',('127.0.0.1',443))])
    with pytest.raises(ValueError):
        validate_url('https://example.com/')


def test_follow_only_uses_recorded_links(evidence, monkeypatch):
    from agent_harness.research import create_tools
    from agent_harness.research.jina import JinaReader
    source = record(evidence)
    seen = []
    monkeypatch.setattr(JinaReader,'read',lambda self,url,offset=0: seen.append(url) or {'url':url})
    tools = {t.name:t for t in create_tools(evidence.context)}
    tools['web_follow'].invoke({'evidence_id':source['evidence_id'],'link_id':1})
    assert seen == ['https://item.jd.com/456.html']
    with pytest.raises(ValueError):
        tools['web_follow'].invoke({'evidence_id':source['evidence_id'],'link_id':99})


def test_dom_snapshot_reads_rendered_content_and_observed_links():
    from pathlib import Path
    if not Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe').exists():
        pytest.skip('installed Edge required for deterministic browser fixture')
    from playwright.sync_api import sync_playwright
    from agent_harness.research.browser import SNAPSHOT_JS
    with sync_playwright() as engine:
        browser = engine.chromium.launch(channel='msedge',headless=True)
        try:
            page = browser.new_page()
            page.set_content('<title>Fixture</title><main><p>DDR5 单条32GB</p>'
                '<a href="https://item.jd.com/123.html">查看商品</a>'
                '<a href="javascript:alert(1)">危险链接</a>'
                '<a style="display:none" href="https://example.com/hidden">隐藏</a>'
                '<script>document.querySelector("p").textContent += " 699元"</script></main>')
            result = page.evaluate(SNAPSHOT_JS)
            assert 'DDR5 单条32GB 699元' in result['text']
            assert result['links'] == [{'id':1,'text':'查看商品','url':'https://item.jd.com/123.html'}]
            page.set_content('<main hidden></main><div>商品详情在 main 外</div><a href="https://item.jd.com/456.html">详情</a>')
            fallback = page.evaluate(SNAPSHOT_JS)
            assert '商品详情在 main 外' in fallback['text']
            assert fallback['links'][0]['url'] == 'https://item.jd.com/456.html'
            page.set_content('<main>搜索导航</main><ol id="b_results"><li>DDR5 32GB 商品结果'
                '<a href="https://www.smzdm.com/p/123/">查看详情</a></li></ol>')
            search = page.evaluate(SNAPSHOT_JS)
            assert 'DDR5 32GB 商品结果' in search['text']
            assert '搜索导航' not in search['text']
            assert search['links'][0]['url'] == 'https://www.smzdm.com/p/123/'
        finally:
            browser.close()
