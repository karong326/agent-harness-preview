"""隔离、只读的公共网页读取器和搜索地址适配。

research 工具调用 read，每次启动独立无痕 Edge context，读取 DOM 可见文本与链接，
随后关闭整个浏览器；不接入个人用户目录，不提交表单，不点击购买或运行模型代码。
全进程串行门限制资源占用；导航、DNS、响应与读取均有边界。save 将成功或失败证据
交给 evidence.py；调用结果提供分页片段和证据 ID，web_follow 仅追踪已观察到的 href。
URL 检查不替代操作系统网络沙箱；需要企业级隔离时应增加受控出口代理。
"""
from __future__ import annotations

import ipaddress
import json
import os
import signal
import socket
import subprocess
import sys
import threading
from functools import lru_cache
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx

_browser_gate = threading.Lock()
_FAKE_IP_NETWORK = ipaddress.ip_network('198.18.0.0/15')


def _doh_addresses(host: str) -> list[str]:
    """当本地代理替换为虚拟IP时，通过固定的公开DoH解析域名。"""
    with httpx.Client(trust_env=True, follow_redirects=False, timeout=6) as client:
        response = client.get('https://cloudflare-dns.com/dns-query',
                              params={'name':host,'type':'A'}, headers={'Accept':'application/dns-json'})
    response.raise_for_status()
    if len(response.content) > 100_000:
        raise ValueError('DNS响应过大')
    return [row['data'] for row in response.json().get('Answer',[]) if row.get('type') == 1]


@lru_cache(maxsize=256)
def _resolve_hostname(host: str, port: int) -> tuple[tuple[str,...], bool]:
    addresses = tuple(dict.fromkeys(row[4][0] for row in socket.getaddrinfo(
        host, port, type=socket.SOCK_STREAM)))
    proxy_fake_ip = bool(addresses) and all(ipaddress.ip_address(ip) in _FAKE_IP_NETWORK for ip in addresses)
    if proxy_fake_ip:
        addresses = tuple(dict.fromkeys(_doh_addresses(host)))
    if not addresses or any(not ipaddress.ip_address(ip).is_global for ip in addresses):
        raise ValueError('禁止访问私有、回环和保留网络地址')
    return addresses, proxy_fake_ip


def validate_url(url: str, *, resolve: bool = True) -> str:
    if len(url) > 4000 or any(ord(c) < 32 for c in url) or '\\' in url:
        raise ValueError('网址无效')
    parts = urlsplit(url)
    if parts.scheme not in ('https', 'http') or not parts.hostname or parts.username or parts.password:
        raise ValueError('仅允许不含凭据的公开HTTP(S)网址')
    if parts.port not in (None, 80, 443):
        raise ValueError('仅允许标准网页端口')
    try:
        addresses = [str(ipaddress.ip_address(parts.hostname))]
    except ValueError:
        if not resolve:
            return urlunsplit(parts)
        addresses, _ = _resolve_hostname(parts.hostname.encode('idna').decode('ascii'),
                                         parts.port or (443 if parts.scheme == 'https' else 80))
    if not addresses or any(not ipaddress.ip_address(ip).is_global for ip in addresses):
        raise ValueError('禁止访问私有、回环和保留网络地址')
    return urlunsplit(parts)


def pinned_target(url: str) -> tuple[str, str, str, bool]:
    """解析一次并连接已检查的 IP；Host/SNI 仍保留原域名以正确校验证书。"""
    validate_url(url, resolve=False)
    parts = urlsplit(url)
    host = parts.hostname.encode('idna').decode('ascii')
    addresses, via_proxy = _resolve_hostname(host, parts.port or (443 if parts.scheme == 'https' else 80))
    if via_proxy:
        return urlunsplit(parts), parts.netloc, host, True
    address = next((a for a in addresses if ':' not in a), addresses[0])
    netloc = f'[{address}]' if ':' in address else address
    if parts.port:
        netloc += f':{parts.port}'
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, '')), parts.netloc, host, False


def search_url(query: str, source: str) -> str:
    if not query.strip() or len(query) > 300:
        raise ValueError('搜索词必须为1至300个字符')
    if source == 'smzdm':
        return 'https://search.smzdm.com/?' + urlencode({'c':'home', 's':query.strip()})
    if source == 'bing':
        return 'https://www.bing.com/search?' + urlencode({'q':query.strip()})
    raise ValueError('支持的搜索来源：smzdm、bing')


def page_status(title: str, text: str, http_status: int | None, *, search_has_results: bool = True) -> str:
    """只根据实际页面信号判定可读/受限，不把挑战页当成功商品证据。"""
    gate = any(word in title + text[:2000] for word in (
        '安全检测', '安全验证', '滑动验证', '访问过于频繁', '验证码验证',
        'Access Denied', '验证您是真人', 'Checking your browser'))
    login = any(word in title.lower() for word in ('登录', 'login', 'sign in'))
    if gate or login or http_status in (202, 401, 403, 429):
        return 'blocked'
    if http_status and http_status >= 400:
        return 'failed'
    if any(marker in title.lower() for marker in ('404', 'page not found', '页面不存在', '页面已经不存在', '页面未找到')):
        return 'failed'
    if not search_has_results:
        return 'empty'
    return 'ok' if text.strip() else 'empty'


# 仅执行预先编写的固定DOM提取；工具输入绝不转换为JavaScript。
SNAPSHOT_JS = """() => {
  const choice = ['#b_results', '.b_results', '#feed-main-list', '.feed-main-list', 'main', 'article']
    .map(selector => ({selector, element:document.querySelector(selector)}))
    .find(row => row.element && row.element.getClientRects().length && row.element.innerText.trim());
  const root = choice?.element || document.body;
  const text = root ? root.innerText.slice(0, 160000) : '';
  const seen = new Set(), links = [];
  for (const a of (root || document).querySelectorAll('a[href]')) {
    if (!a.getClientRects().length || !/^https?:/.test(a.href) || seen.has(a.href)) continue;
    const title = (a.innerText || a.getAttribute('title') || a.querySelector('img')?.alt || '').trim();
    if (!title) continue;
    seen.add(a.href);
    links.push({id: links.length + 1, text: title.slice(0, 250), url: a.href});
    if (links.length >= 180) break;
  }
  return {title:document.title, text, links, root_selector:choice?.selector || 'body', truncated:text.length >= 160000};
}"""


class BrowserReader:
    def __init__(self, store):
        self.store = store

    def read(self, url: str, offset: int = 0) -> dict:
        if not 0 <= offset <= 160000:
            raise ValueError('读取偏移量超出范围')
        # 在保存可能含凭证的网址前，先拒绝不安全的目标。
        validate_url(url, resolve=False)
        context=getattr(self.store,'context',None)
        settings=context.settings if context else None
        limit=settings.max_web_reads if settings else 16
        source_limit=settings.max_web_source_failures if settings else 2
        observations=([e['data'] for e in context.ledger.events(context.run_id) if e['type']=='web_evidence']
                      if context else list(self.store.records.values()))
        hostname=urlsplit(url).hostname
        failures=0
        for row in reversed(observations):
            if urlsplit(row.get('requested_url') or row.get('url') or '').hostname!=hostname:
                continue
            if row.get('status')=='ok':
                break
            failures+=1
        if len(observations)>=limit or failures>=source_limit:
            reason='read_budget' if len(observations)>=limit else 'source_failures'
            if context:context.ledger.emit(context.run_id,'web_read_limited',source=hostname,reason=reason)
            return {'url':url,'status':'blocked','error':'未发起新请求：网页读取预算已用尽或来源已多次失败。请使用已有证据或其他相关来源，说明未确认的事实，不要重复不可用的查询。',
                    'text':'','links':[],'attempted':False,'limit_reason':reason}
        record = {'requested_url':url, 'url':url, 'title':'', 'text':'', 'links':[], 'status':'failed'}
        if not _browser_gate.acquire(timeout=60):
            return {'error':'浏览器忙，请稍后重试'}
        try:
            channel = os.getenv('HARNESS_BROWSER_CHANNEL', 'msedge')
            if channel not in ('msedge', 'chrome', 'chromium'):
                raise ValueError('HARNESS_BROWSER_CHANNEL必须为msedge、chrome或chromium')
            options = {'creationflags':subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {'start_new_session':True}
            process = subprocess.Popen([sys.executable, '-m', 'agent_harness.research.browser_worker'],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, encoding='utf-8', **options)
            try:
                output, _ = process.communicate(json.dumps({'url':url,'channel':channel}), timeout=60)
            except subprocess.TimeoutExpired:
                if os.name == 'nt':
                    subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'], capture_output=True, timeout=10)
                else:
                    os.killpg(process.pid, signal.SIGKILL)
                process.communicate(timeout=10)
                raise TimeoutError('浏览器操作超过60秒，所属进程树已终止') from None
            if process.returncode != 0:
                raise RuntimeError('浏览器工作进程异常退出，未接受任何来源内容')
            record.update(json.loads(output))
        except Exception as error:
            record['error'] = f'{type(error).__name__}: {error}'
        finally:
            _browser_gate.release()
        saved = self.store.save(record)
        # 完整的有界快照保存在磁盘上，模型上下文只接收小段内容。
        return saved | {'text': saved['text'][offset:offset + 14000],
                        'links': saved['links'][:35], 'next_link_offset':35 if len(saved['links']) > 35 else None,
                        'offset':offset, 'next_offset': offset + 14000 if len(saved['text']) > offset + 14000 else None,
                        'notice':'仅进行公开访客页面观察，搜索卡片和页面价格不等于结算验证。读取已保存来源或后续正文时，使用evidence_id和next_offset调用web_evidence，不要猜测/task文件系统前缀。'}
