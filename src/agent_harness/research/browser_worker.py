"""一次网页读取的可终止子进程。

browser.py 通过 stdin 传入受控 URL/channel，并设置整个进程树的 60 秒截止时间。
本模块启动无痕 Edge，所有页面 HTTP 请求经已检查的公网 IP 发出，TLS 校验使用
原域名 SNI；重定向交回浏览器并重新检查目标。结果通过 stdout JSON 返回父进程。
无账号状态、无表单/购买工具；不处理验证码，异常返回明确失败。本机代理若使用
RFC 2544 fake-IP，则先用公共 DoH 证明原域名解析为公网，再沿系统代理读取。
"""
import json
import sys
import time
from urllib.parse import urlsplit

import httpx
from playwright.sync_api import sync_playwright, TimeoutError as BrowserTimeout

from agent_harness.research.browser import SNAPSHOT_JS, page_status, pinned_target, validate_url


def fetch_snapshot(url: str, channel: str) -> dict:
    record = {'url':url, 'title':'', 'text':'', 'links':[], 'status':'failed'}
    validate_url(url)
    deadline = time.monotonic() + 45
    traffic = 0
    blocked = 0
    with (sync_playwright() as engine,
          httpx.Client(trust_env=False, follow_redirects=False) as direct_client,
          httpx.Client(trust_env=True, follow_redirects=False) as proxy_client):
        browser = engine.chromium.launch(channel=channel, headless=True, timeout=15000,
            args=['--force-webrtc-ip-handling-policy=disable_non_proxied_udp'])
        try:
            context = browser.new_context(locale='zh-CN', viewport={'width':1360,'height':900},
                                          accept_downloads=False, service_workers='block')
            def read_request(route):
                nonlocal traffic, blocked
                request = route.request
                if request.resource_type in ('media','font','image') or request.method not in ('GET','HEAD','OPTIONS'):
                    blocked += 1
                    return route.abort()
                try:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or traffic >= 15_000_000:
                        raise TimeoutError('页面资源预算已用尽')
                    target, host, sni, via_proxy = pinned_target(request.url)
                    client = proxy_client if via_proxy else direct_client
                    headers = {k:v for k,v in request.headers.items() if k.lower() not in ('host','accept-encoding','connection')}
                    headers['Host'] = host
                    with client.stream(request.method, target, headers=headers, extensions={'sni_hostname':sni},
                                       timeout=min(8,remaining)) as response:
                        content = bytearray()
                        for chunk in response.iter_bytes():
                            content.extend(chunk)
                            if len(content) > 3_000_000 or time.monotonic() > deadline:
                                raise ValueError('响应大小或耗时超过限制')
                        traffic += len(content)
                        response_headers = {k:v for k,v in response.headers.items() if k not in ('content-encoding','content-length','transfer-encoding')}
                        route.fulfill(status=response.status_code,headers=response_headers,body=bytes(content))
                except Exception:
                    blocked += 1
                    route.abort()
            context.route('**/*',read_request)
            context.route_web_socket('**/*',lambda connection:connection.close())
            page = context.new_page()
            page.set_default_timeout(10000)
            response = page.goto(url,wait_until='domcontentloaded',timeout=30000)
            try:
                page.wait_for_load_state('networkidle',timeout=2000)
            except BrowserTimeout:
                pass
            validate_url(page.url)
            record.update(page.evaluate(SNAPSHOT_JS))
            record.update(url=page.url,http_status=response.status if response else None,blocked_requests=blocked)
            parts = urlsplit(page.url)
            record['page_kind'] = 'search' if parts.hostname == 'search.smzdm.com' or (parts.hostname in ('www.bing.com','cn.bing.com') and parts.path == '/search') else 'page'
            has_results = not (record['page_kind'] == 'search' and parts.hostname in ('www.bing.com','cn.bing.com')
                               and record.get('root_selector') not in ('#b_results','.b_results'))
            record['status'] = page_status(record['title'],record['text'],record['http_status'],search_has_results=has_results)
            if record['status'] != 'ok':
                record['error'] = '页面受限、为空或不可用。请使用公开替代来源或用户提供的资料，不得绕过登录或验证。'
            record['reading_limits'] = '已禁用图片、媒体、WebSocket及非GET页面请求，动态内容可能不完整。'
            from agent_harness.research.extraction import extract_main_content
            record=extract_main_content(page.content(),record)
            return record
        finally:
            browser.close()


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    try:
        args = json.loads(sys.stdin.read(8000))
        result = fetch_snapshot(args['url'],args['channel'])
    except Exception as error:
        result = {'status':'failed','error':f'{type(error).__name__}: {error}'}
    print(json.dumps(result,ensure_ascii=False))
