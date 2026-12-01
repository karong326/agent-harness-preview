"""通过既有 tool_factories 接入网页调查，不改 Agent 状态图。

create_tools 接收 plugins.ToolContext，创建共享证据仓库。搜索、读取、追踪链接是
只读网络工具；生成报告仅写入当前 workspace，参与 Harness 写入回执保护。
原始证据由浏览器产生，工具参数不能冒充证据来源；采购事实和价格仍需后续核验。
"""
from typing import Literal

from langchain_core.tools import tool

from agent_harness.research.browser import search_url
from agent_harness.research.jina import JinaReader
from agent_harness.research.evidence import EvidenceStore, PurchaseItem
from agent_harness.research.comparison import ComparisonCandidate, ComparisonRequest
from agent_harness.research.comparison_report import ComparisonReportStore
from agent_harness.research.search import SearchProviderRegistry, SearchRequest, TemplateSearchProvider


def create_tools(context):
    store = EvidenceStore(context)
    reader = JinaReader(store, context.settings)

    @tool
    def web_search(query: str, source: str | None = None) -> dict:
        """根据完整要求搜索公开页面，返回实际文本、已观察到的链接和证据编号，不是模型摘要。搜索片段只是线索，不是已核验的购买报价。省略source可使用配置的默认服务，不得编造服务名称；通过web_evidence(evidence_id)读取已保存快照，不猜测文件路径。"""
        if source == 'jina':
            return reader.search(query)
        configured = context.settings.search_providers if context.settings else []
        api=getattr(context.settings,'search_api',None)
        if api and api.enabled and source in {None,api.provider}:
            from agent_harness.research.search_api import run_api_search
            return run_api_search(store,api,query)
        available=sorted((p for p in configured if p.enabled),key=lambda p:(p.priority,p.name))
        if available:
            selected=next((p for p in available if source is None or p.name==source),None)
            if selected is None:
                raise ValueError('搜索服务未配置或未启用；可用服务：'+', '.join(p.name for p in available))
            url=TemplateSearchProvider(selected).search(SearchRequest(query=query))[0].url
        else:
            url=search_url(query,source or 'bing')
        return reader.read(url)

    @tool
    def search_products(
        query: str,
        providers: list[str] | None = None,
        user_links: list[str] | None = None,
    ) -> dict:
        """从已配置的公开来源发现候选链接，不浏览详情。结果仅为线索：声明规格、价格或购买信息前，必须用web_open打开每个候选详情页。用户提供的链接优先返回；比较报告仍须使用不可变的candidate-links.json输入，本只读发现工具不能改写它。"""
        if context.settings is None:
            raise RuntimeError("当前工具上下文中没有可用的搜索服务配置")
        configured = context.settings.search_providers
        names = set(providers or [item.name for item in configured])
        known = {item.name for item in configured}
        unknown = names - known
        if unknown:
            raise ValueError(f"未知搜索服务：{', '.join(sorted(unknown))}")
        registry = SearchProviderRegistry([
            TemplateSearchProvider(item) for item in configured if item.name in names
        ])
        leads, attempts = registry.search(SearchRequest(query=query, user_links=user_links or []))
        result = {
            "leads": [lead.model_dump(mode="json") for lead in leads],
            "attempts": attempts,
            "notice": "搜索结果只是候选线索；必须用 web_open 读取商品详情页后，才能核验规格、价格或生成报告。",
        }
        context.ledger.emit(context.run_id, "search_discovery", query=query, attempts=attempts,
                            lead_count=len(leads))
        return result

    @tool
    def web_open(url: str) -> dict:
        """以新的访客浏览器读取公开HTTP(S)页面并记录证据；不登录、不选择规格、不提交表单、不购买；如实报告页面访问限制。"""
        return reader.read(url)

    @tool
    def web_follow(evidence_id: str, link_id: int) -> dict:
        """跟随已记录页面中真实观察到的HTTP链接编号，解析跳转并保存新的观察；不点击任意按钮，不进行购买。"""
        source = store.get(evidence_id)
        link = next((link for link in source['links'] if link['id'] == link_id), None)
        if link is None:
            raise ValueError('该链接编号未出现在此证据中')
        return reader.read(link['url'])

    @tool
    def web_evidence(evidence_id: str, offset: int = 0, link_offset: int = 0) -> dict:
        """从已有证据快照读取后续14000个字符，不重新打开站点；返回稳定的来源文本、链接和时间戳。读取已保存网页证据时使用本工具，证据路径不添加/task或/workspace前缀。"""
        if not 0 <= offset <= 160000 or not 0 <= link_offset <= 180:
            raise ValueError('读取偏移量超出范围')
        record = store.get(evidence_id)
        return record | {'text':record['text'][offset:offset+14000], 'offset':offset,
                         'links':record['links'][link_offset:link_offset+35],
                         'next_link_offset':link_offset+35 if len(record['links']) > link_offset+35 else None,
                         'next_offset':offset+14000 if len(record['text']) > offset+14000 else None}

    @tool
    def write_purchase_report(items: list[PurchaseItem]) -> dict:
        """依据已核查的证据写入purchase-list.json及purchase-report.md/.html。

        每项商品的title须匹配已记录的页面标题或引文，specification须摘自商品引文。
        必填信息包括url（证据页面的精确最终网址）、evidence_id、quote（包含价格的
        页面原文）、quantity（整数）、currency（CNY/USD/HKD/EUR/JPY）、conditions
        （条件原文）、unknowns（非空列表）、reason及unit_price（十进制字符串；
        未核实则为null）。不得编造价格、SKU、购买资格或批量库存。
        价格须明确标注单位，例如单价699元或699元/条，或货币金额紧邻引文中的具体
        商品规格。分期月供、运费和其他规格的价格不属于该商品单价；无法确认时填null。
        不得提交price_status、estimated_total或observed_at等派生字段，由框架计算。
        页面展示价格不代表已确认可支付价格。仅写入本任务产物，不下单或发送消息。
        """
        return store.report(items)

    comparison_store = ComparisonReportStore(context)

    @tool
    def write_comparison_report(request: ComparisonRequest, candidates: list[ComparisonCandidate]) -> dict:
        """仅使用有证据支持的候选生成确定性比较。每个候选的属性必须包含已观察到的evidence_id、url、quote、specification、unit_price和currency。本工具不搜索或打开页面。"""
        return comparison_store.write(request, candidates)

    web_search.description += ' jina来源会返回已保存的页面正文；请复用证据编号，只为缺失详情打开页面。'
    readers = [web_search, search_products, web_open, web_follow, web_evidence]
    available=sorted((p for p in (context.settings.search_providers if context.settings else []) if p.enabled),key=lambda p:(p.priority,p.name))
    if available:
        web_search.description+=' 已配置的来源名称：'+', '.join(p.name for p in available)+'。默认来源：'+available[0].name+'.'
    api=getattr(context.settings,'search_api',None)
    if api and api.enabled:web_search.description+=' 优先使用的默认服务为 '+api.provider+'认证搜索；结果只是线索，声明事实前必须打开来源。'
    web_open.description+=' 优先使用搜索结果、先前页面或用户明确提供的精确网址；已知站点可从首页发现链接，不得编造深层文章路径。'
    for reader_tool in readers:
        reader_tool.metadata = {'readonly': True}
    write_purchase_report.metadata = {'mutating': True}
    write_comparison_report.metadata = {'mutating': True}
    return [*readers, write_purchase_report, write_comparison_report]
