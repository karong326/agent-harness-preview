"""供评测轨迹使用的已记录网页观测，无需网络。"""

import json

from langchain_core.tools import tool


def create_tools(context):
    @tool
    def web_open(url: str) -> dict:
        """为合成 .invalid URL 返回固定的本地观测。"""
        records = {
            'https://fixture.invalid/blocked': {
                'evidence_id': 'fixture-blocked-1', 'status': 'blocked',
                'text': '', 'url': 'https://fixture.invalid/blocked',
            },
            'https://fixture.invalid/detail': {
                'evidence_id': 'fixture-detail-1', 'status': 'ok',
                'text': 'Fixture detail: item A has capacity 16 GB.',
                'url': 'https://fixture.invalid/detail',
            },
            'https://fixture.invalid/product': {
                'status': 'ok', 'title': 'Fixture memory module',
                'text': 'Fixture memory module DDR5 32GB。单价 USD 40.00。Stock unknown.',
                'url': 'https://fixture.invalid/product', 'links': [],
            },
        }
        if url not in records:
            raise ValueError('fixture URL not recorded')
        record = records[url]
        if url == 'https://fixture.invalid/product':
            from agent_harness.research.evidence import EvidenceStore

            return EvidenceStore(context).save(record)
        artifact = context.workspace.write(
            f".evidence/web/{record['evidence_id']}.json", json.dumps(record),
        )
        context.ledger.emit(context.run_id, 'web_evidence', evidence_id=record['evidence_id'],
                            status=record['status'], **artifact)
        return record

    web_open.metadata = {'readonly': True}
    from agent_harness.research import create_tools as research_tools

    report = next(tool for tool in research_tools(context) if tool.name == 'write_purchase_report')
    return [web_open, report]
