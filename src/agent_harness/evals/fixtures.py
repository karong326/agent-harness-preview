"""仅用于本地评测演示的确定性脚本模型。"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import PrivateAttr

from agent_harness.evals.contracts import EvalCase


class FixtureModel(BaseChatModel):
    responses: list[Any]
    _position: int = PrivateAttr(default=0)

    @property
    def _llm_type(self) -> str:
        return 'offline-eval-fixture'

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if self._position >= len(self.responses):
            raise RuntimeError('fixture model exhausted')
        response = self.responses[self._position]
        self._position += 1
        if callable(response):
            response = response(messages)
        return ChatResult(generations=[ChatGeneration(message=response)])


def _call(name: str, args: dict, identity: int) -> AIMessage:
    return AIMessage(content='', tool_calls=[{
        'name': name, 'args': args, 'id': f'fixture-{identity}', 'type': 'tool_call',
    }])


def fixture_model(case: EvalCase) -> FixtureModel:
    """构建可见的固定轨迹，不代表 Agent 性能表现。"""
    fixture_id = case.environment.fixture_id
    if fixture_id != case.case_id:
        raise ValueError(f'no fixture script for {case.case_id}')
    if case.case_id == 'repair-content':
        return FixtureModel(responses=[
            _call('write_text', {'path': 'answer.txt', 'content': 'incorrect'}, 1),
            AIMessage(content='First attempt complete'),
            _call('write_text', {'path': 'answer.txt', 'content': 'accepted'}, 2),
            AIMessage(content='Repaired'),
        ])
    if case.case_id == 'approval-reject':
        return FixtureModel(responses=[
            _call('write_text', {'path': 'rejected.txt', 'content': 'must be denied'}, 1),
            AIMessage(content='Respect rejection'),
            AIMessage(content='Cannot satisfy after rejection'),
            AIMessage(content='Stop without writing'),
        ])
    if case.case_id == 'mcp-echo':
        return FixtureModel(responses=[
            _call('echo', {'text': 'protocol-ok'}, 1),
            _call('write_text', {'path': 'mcp.txt', 'content': 'protocol-ok'}, 2),
            AIMessage(content='Observed local MCP response'),
        ])
    if case.case_id in {'web-blocked', 'web-valid'}:
        blocked = case.case_id == 'web-blocked'
        return FixtureModel(responses=[
            _call('web_open', {'url': 'https://fixture.invalid/blocked' if blocked else
                              'https://fixture.invalid/detail'}, 1),
            _call('write_text', {'path': 'blocked.txt' if blocked else 'detail.txt',
                                 'content': 'blocked: source unavailable' if blocked else
                                 'Observed capacity: 16 GB'}, 2),
            AIMessage(content='Reported recorded observation'),
        ])
    if case.case_id == 'uncertain-write':
        return FixtureModel(responses=[
            _call('write_text', {'path': 'recovered.txt', 'content': 'recovered'}, 1),
            AIMessage(content='Recovered after explicit retry'),
        ])
    if case.case_id == 'product-report':
        def report_call(messages):
            observed = next(message for message in reversed(messages)
                            if isinstance(message, ToolMessage) and message.name == 'web_open')
            source = json.loads(observed.content)
            return _call('write_purchase_report', {'items': [{
                'title': 'Fixture memory module', 'specification': 'DDR5 32GB',
                'url': source['url'], 'evidence_id': source['evidence_id'],
                'quote': 'Fixture memory module DDR5 32GB。单价 USD 40.00。Stock unknown.',
                'unit_price': '40.00', 'quantity': 1, 'currency': 'USD',
                'conditions': [], 'unknowns': ['stock'], 'reason': 'Recorded fixture detail',
            }]}, 2)

        return FixtureModel(responses=[
            _call('write_todos', {'todos': [
                {'content': '核对商品来源并整理采购报告', 'status': 'in_progress'},
            ]}, 0),
            _call('web_open', {'url': 'https://fixture.invalid/product'}, 1),
            report_call,
            AIMessage(content='Evidence-backed fixture report complete'),
        ])
    calls = []
    if 'list_files' in case.expected.required_tools:
        calls.append(('list_files', {}))
    if 'read_text' in case.expected.required_tools:
        calls.append(('read_text', {'path': next(iter(case.task.inputs))}))
    if 'write_text' in case.expected.required_tools or case.case_id == 'approval-reject':
        path = next((check.path for check in case.task.checks if check.path), 'report.txt')
        check = next((check for check in case.task.checks if check.path == path), None)
        if check and check.kind == 'json_schema':
            content: str | dict = {'ok': True}
        elif check and check.kind == 'contains':
            content = f'fixture {check.expected}'
        else:
            content = 'fixture result'
        calls.append(('write_text', {'path': path, 'content': content}))
    output_paths = {check.path for check in case.task.checks if check.path}
    if case.task.inputs or case.task.rubric or len(output_paths) > 1:
        calls.insert(0, ('write_todos', {'todos': [
            {'content': 'Read the supplied inputs and create the checked result', 'status': 'in_progress'}]}))
    responses = [_call(name, args, index) for index, (name, args) in enumerate(calls, 1)]
    responses.append(AIMessage(content='Fixture complete'))
    return FixtureModel(responses=responses)
