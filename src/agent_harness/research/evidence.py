"""网页证据落盘与有来源的采购调查报告。

browser 抓取后调用 save，原文、链接、时间保存在任务目录，哈希另记入 ledger。
工具 write_purchase_report 调用 report：先核对冻结的候选链接清单及每条来源在
本次 Run 的取证记录，再核对证据未改动、报价引用和商品链接；受阻或未入选
来源单列待确认。最后用 Decimal 计算参考金额，生成 JSON、Markdown 和转义后的
可点击 HTML。
这里验证的是来源与计算，不把页面标价、模型选型或库存推断视作结算事实。
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import uuid
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from agent_harness.infrastructure.storage import now


class PurchaseItem(BaseModel):
    model_config = ConfigDict(extra='forbid')
    title: str = Field(min_length=1, max_length=300)
    specification: str = Field(min_length=1, max_length=1000)
    url: str = Field(max_length=4000)
    evidence_id: str = Field(pattern=r'^[0-9a-f]{32}$')
    quote: str = Field(min_length=8, max_length=4000)
    unit_price: Decimal | None = Field(default=None, ge=0, le=100_000_000, decimal_places=2)
    quantity: int = Field(default=1, ge=1, le=100_000, strict=True)
    currency: Literal['CNY', 'USD', 'HKD', 'EUR', 'JPY'] = 'CNY'
    conditions: list[str] = Field(default_factory=list, max_length=30)
    unknowns: list[str] = Field(min_length=1, max_length=30)
    reason: str = Field(min_length=1, max_length=2000)


class EvidenceStore:
    def __init__(self, context):
        self.context = context

    def save(self, record: dict) -> dict:
        evidence_id = uuid.uuid4().hex
        record = record | {'evidence_id': evidence_id, 'observed_at': now()}
        path = f'.evidence/web/{evidence_id}.json'
        artifact = self.context.workspace.write(path, json.dumps(record, ensure_ascii=False, indent=2))
        self.context.ledger.emit(self.context.run_id, 'web_evidence', evidence_id=evidence_id,
                                 url=record.get('url'), requested_url=record.get('requested_url'), status=record.get('status'), **artifact)
        return record | artifact

    def get(self, evidence_id: str) -> dict:
        if not re.fullmatch(r'[0-9a-f]{32}', evidence_id):
            raise ValueError('证据编号无效')
        with self.context.ledger.connect() as db:
            rows = db.execute('SELECT payload FROM events WHERE run_id=? AND kind=? ORDER BY seq DESC',
                              (self.context.run_id, 'web_evidence')).fetchall()
        entry = next((r for row in rows if (r := json.loads(row['payload'])).get('evidence_id') == evidence_id), None)
        if entry is None:
            raise ValueError('该证据未在当前任务中记录')
        data = self.context.workspace.path(entry['path']).read_bytes()
        if hashlib.sha256(data).hexdigest() != entry['sha256']:
            raise ValueError('证据内容指纹不一致，请重新采集页面')
        return json.loads(data) | {k: entry[k] for k in ('path', 'sha256', 'bytes')}

    def _candidate_observations(self) -> dict[str, dict]:
        """为任务冻结链接清单要求真实且经内容指纹核验的观察记录。"""
        original = self.context.ledger.run(self.context.run_id)['task']['inputs'].get('candidate-links.json')
        if original is None:
            return {}
        if self.context.workspace.path('candidate-links.json').read_text(encoding='utf-8') != original:
            raise ValueError('候选链接在任务创建后发生变化')
        urls = json.loads(original)['urls']
        with self.context.ledger.connect() as db:
            rows = db.execute('SELECT payload FROM events WHERE run_id=? AND kind=? ORDER BY seq',
                              (self.context.run_id, 'web_evidence')).fetchall()
        observed = {}
        for row in rows:
            evidence_id = json.loads(row['payload'])['evidence_id']
            record = self.get(evidence_id)
            url = record.get('requested_url') or record['url']
            if url in urls:
                observed[url] = record
        missing = [url for url in urls if url not in observed]
        if missing:
            raise ValueError(f'未观察到候选来源：{missing[0]}')
        return observed

    def validate_report_evidence(
        self, *, evidence_id: str, url: str, quote: str, title: str,
        specification: str, unit_price: Decimal | None, currency: str,
        normalized_claim: bool = False,
    ) -> tuple[dict, str]:
        """根据已核验内容指纹的详情页观察记录校验一项报告声明。采购与比较报告共用同一来源边界；这里只校验页面事实，数量、建议和比较决策由相应报告层负责。"""
        source = self.get(evidence_id)
        if source['status'] != 'ok':
            raise ValueError('访问受限、失败或不完整的页面不能作为商品确认依据')
        if source.get('page_kind') == 'search':
            raise ValueError('搜索结果只是线索，不能作为商品证据；请打开详情页')
        availability_text = ' '.join(source.get('text','')[:2000].split())
        if any(marker in availability_text for marker in (
                '已过期或售罄','该商品已过期','优惠已结束','活动已结束','商品已售罄')):
            raise ValueError('不可用或已过期的商品页面不能进入采购报告')
        parts = urlsplit(url)
        if parts.scheme not in ('http', 'https') or parts.username or parts.password or url != source['url']:
            raise ValueError('商品网址必须与所引用的最终页面网址一致')
        normalize = (lambda value: ' '.join(value.split()).casefold()) if normalized_claim else (lambda value: ' '.join(value.split()))
        normalized_quote = normalize(quote)
        normalized_text = normalize(source['text'])
        if normalized_quote not in normalized_text:
            raise ValueError('引用原文不存在于已记录的页面中')
        normalized_title = normalize(title)
        normalized_specification = normalize(specification)
        if normalized_title not in normalized_quote and normalized_title != ' '.join(source.get('title', '').split()):
            raise ValueError('标题必须与已记录的页面标题或商品原文片段匹配')
        if normalized_specification not in normalized_quote:
            raise ValueError('规格必须取自所引用的商品原文片段')
        if unit_price is not None:
            markers = {'CNY':(r'人民币|RMB|CNY|￥',r'人民币|RMB|CNY|元'),
                       'USD':(r'USD|US\$|美元',r'USD|美元'), 'HKD':(r'HKD|HK\$|港币',r'HKD|港元|港币'),
                       'EUR':(r'EUR|€|欧元',r'EUR|€|欧元'), 'JPY':(r'JPY|日元',r'JPY|日元|円')}
            if currency not in markers:
                raise ValueError('不支持该币种')
            number = r'(?<![\d.])[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?(?![\d.])'
            prefix, suffix = markers[currency]
            pattern = r'(?<![A-Za-z])(?:' + prefix + r')\s*(' + number + ')|(' + number + r')\s*(?:' + suffix + r')(?![A-Za-z])'
            numbers = set()
            for match in re.finditer(pattern, normalized_quote, re.I):
                before, after = normalized_quote[max(0,match.start()-20):match.start()], normalized_quote[match.end():match.end()+8]
                is_periodic = bool(re.match(r'\s*(?:/\s*(?:月|期|年)|每月|每期|月起)', after))
                explicit_unit = bool(re.search(r'(单价|每件|每条|每个|每套|每盒|折合|折)\s*[:：]?\s*$', before)
                                     or re.match(r'\s*/\s*(件|条|个|套|盒)', after))
                spec_end = normalized_quote.rfind(normalized_specification, 0, match.start())
                bridge = normalized_quote[spec_end + len(normalized_specification):match.start()] if spec_end >= 0 else None
                adjacent_variant = bridge is not None and bool(re.fullmatch(
                    r'\s*(?:[：:，,。;；-]\s*)?(?:售价|价格|现价|标价|到手价)?\s*', bridge))
                if not is_periodic and (explicit_unit or adjacent_variant):
                    numbers.add(Decimal((match[1] or match[2]).replace(',', '')))
            if unit_price not in numbers:
                raise ValueError('引用原文必须明确包含单价和币种，否则使用null')
        return source, normalized_quote

    def report(self, items: list[dict]) -> dict:
        if not 1 <= len(items) <= 20:
            raise ValueError('请提供1至20个有证据支持的候选')
        observed = self._candidate_observations()
        checked = []
        included_urls = set()
        for raw in items:
            item = PurchaseItem.model_validate(raw)
            source, quote = self.validate_report_evidence(
                evidence_id=item.evidence_id, url=item.url, quote=item.quote,
                title=item.title, specification=item.specification,
                unit_price=item.unit_price, currency=item.currency,
            )
            requested_url = source.get('requested_url') or source['url']
            latest = observed.get(requested_url)
            if latest and latest['status'] == 'ok' and latest['evidence_id'] != item.evidence_id:
                raise ValueError('请使用该候选来源最新的可读证据')
            if any(not condition.strip() or ' '.join(condition.split()) not in ' '.join(source['text'].split()) for condition in item.conditions):
                raise ValueError('适用条件必须来自来源原文，不得编造参与资格')
            included_urls.add(requested_url)
            checked.append(item.model_dump(mode='json') | {
                'unit_price': f'{item.unit_price:.2f}' if item.unit_price is not None else None,
                'estimated_total': f'{item.unit_price * item.quantity:.2f}' if item.unit_price is not None else None,
                'price_status': 'page_displayed' if item.unit_price is not None else 'unverified',
                'observed_at': source['observed_at'], 'evidence_path': source['path'],
                'evidence_sha256': source['sha256'],
            })
        unverified = [{'url': url, 'status': record['status'] if record['status'] != 'ok' else 'not_selected'}
                      for url, record in observed.items() if url not in included_urls]
        warning = '页面显示价与参考乘算，不是结算承诺；规格、优惠资格、运费、库存和购买数量限制需逐项确认。'
        if unverified:
            warning += ' 部分来源未核实或未入选，不能据此下单。'
        if any(url in included_urls and record['status'] != 'ok' for url, record in observed.items()):
            warning += ' 部分入选来源后续重读受阻或失败，仅有较早页面证据，价格需重查。'
        data = {'generated_at': now(), 'status': 'research_only', 'warning': warning,
                'items': checked, 'unverified_sources': unverified}
        markdown = ['# 商品调查清单', '', warning, '']
        cards = []
        for i, row in enumerate(checked, 1):
            price = row['unit_price'] if row['unit_price'] is not None else '未核实'
            total = row['estimated_total'] if row['estimated_total'] is not None else '未核实'
            lines = [f"规格：{row['specification']}", f"页面单价：{price} {row['currency']}；数量：{row['quantity']}；参考乘算：{total}",
                     f"价格条件原文：{'；'.join(row['conditions']) or '未提取，必须核对页面原文'}", f"待确认：{'；'.join(row['unknowns'])}",
                     f"选入理由（模型分析）：{row['reason']}", f"原文证据：{row['quote']}", f"采集时间：{row['observed_at']}",
                     f"证据文件：{row['evidence_path']}"]
            markdown.extend([f"## {i}. {row['title']}", '', row['url'], '', *lines, ''])
            cards.append(f'<section><h2>{i}. {html.escape(row["title"])}</h2>' +
                         ''.join(f'<p>{html.escape(line)}</p>' for line in lines) +
                         f'<a href="{html.escape(row["url"], quote=True)}" target="_blank" rel="noopener noreferrer">查看证据页面（价格和下单条件需复核） ↗</a></section>')
        if unverified:
            markdown.extend(['## 待确认来源', ''])
            for row in unverified:
                markdown.append(f"- {row['url']}（{row['status']}）")
            cards.append('<section><h2>待确认来源</h2>' + ''.join(
                f'<p><a href="{html.escape(row["url"], quote=True)}" target="_blank" rel="noopener noreferrer">{html.escape(row["url"])}</a>：{html.escape(row["status"])}</p>'
                for row in unverified) + '</section>')
        page = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' +
            '<title>商品调查清单</title><style>body{font:16px/1.7 sans-serif;max-width:960px;margin:40px auto;padding:0 20px;color:#234}section{border-top:1px solid #ddd;padding:20px 0}p{overflow-wrap:anywhere}a{color:#17694f}</style>' +
            '<h1>商品调查清单</h1><p>' + html.escape(warning) + '</p>' + ''.join(cards) + '</html>')
        artifacts = [self.context.workspace.write('purchase-list.json', json.dumps(data, ensure_ascii=False, indent=2)),
                     self.context.workspace.write('purchase-report.md', '\n'.join(markdown)),
                     self.context.workspace.write('purchase-report.html', page)]
        sources = [{'path':r['evidence_path'], 'sha256':r['evidence_sha256']} for r in checked]
        sources.extend({'path':r['path'], 'sha256':r['sha256']} for r in observed.values())
        if observed:
            frozen = self.context.workspace.describe(self.context.workspace.path('candidate-links.json'))
            sources.append({'path':frozen['path'], 'sha256':frozen['sha256']})
        self.context.ledger.emit(self.context.run_id, 'purchase_report', items=len(checked), artifacts=artifacts, status='research_only')
        self.context.ledger.emit(self.context.run_id, 'artifact_attested', artifacts=artifacts, sources=sources)
        return {'status': 'research_only', 'warning': warning, 'artifacts': artifacts}
