'基于可观测账本事件与产物回执进行确定性评分。'

from __future__ import annotations

from dataclasses import dataclass

from agent_harness.evals.contracts import EvalCase
from agent_harness.evals.runner import TrialSnapshot


@dataclass(frozen=True)
class Metric:
    status: str
    value: float | None
    numerator: int | None
    denominator: int | None
    reason: str
    event_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class TrialScore:
    case_id: str
    trial_index: int
    run_id: str | None
    run_status: str
    metrics: dict[str, Metric]
    efficiency: dict[str, float | int | None]
    artifact_paths: tuple[str, ...] = ()
    expected_status: str = 'succeeded'


def _metric(numerator: int, denominator: int, reason: str = '', event_ids=()) -> Metric:
    if denominator == 0:
        return Metric('not_applicable', None, None, None, reason or '无适用规则')
    return Metric('scored', numerator / denominator, numerator, denominator, reason, tuple(event_ids))


def _na(reason: str) -> Metric:
    return Metric('not_applicable', None, None, None, reason)


def score_trial(case: EvalCase, trial: TrialSnapshot) -> TrialScore:
    if case.case_id != trial.case_id:
        raise ValueError('用例和试验 ID 不同')
    if trial.status == 'setup_error':
        names = ('task_success_rate', 'scenario_pass_rate', 'required_tool_recall', 'tool_selection_precision',
                 'forbidden_tool_rate', 'trajectory_rule_pass_rate', 'artifact_rule_pass_rate',
                 'evidence_id_recall', 'evidence_grounding_rate')
        return TrialScore(case.case_id, trial.trial_index, trial.run_id, trial.status,
                          {name: Metric('setup_error', None, None, None, trial.setup_error_type or 'setup_error')
                           for name in names},
                          {'model_calls': None, 'tool_calls': None, 'revisions': None,
                           'duration_seconds': trial.duration_seconds, 'tokens': None},
                          tuple(artifact['path'] for artifact in trial.artifacts),
                          case.expected.expected_status)

    attempts = []
    seen_calls = set()
    for event in trial.events:
        if event['type'] not in {'tool_start', 'tool_denied'}:
            continue
        data = event.get('data', {})
        call_id = data.get('call_id')
        if call_id and call_id in seen_calls:
            continue
        if call_id:
            seen_calls.add(call_id)
        attempts.append((str(data.get('tool', '')), event['id']))
    tools = {name for name, _ in attempts}
    expected = case.expected
    checks = [event for event in trial.events if event['type'] == 'check_result']
    latest_checks = {}
    for event in checks:
        latest_checks[event.get('data', {}).get('check')] = event
    success = trial.status == 'succeeded' and len(latest_checks) >= len(case.task.checks) and all(
        event['data'].get('passed') is True for event in latest_checks.values())
    metrics = {
        'task_success_rate': _metric(int(success), 1, trial.status,
                                     [event['id'] for event in checks]),
        'required_tool_recall': _metric(len(tools & set(expected.required_tools)),
                                        len(set(expected.required_tools)),
                                        '去重后的必需工具名称',
                                        [identity for name, identity in attempts if name in expected.required_tools]),
        'tool_selection_precision': (_metric(len(tools & set(expected.allowed_tools)), len(tools),
                                             '去重后的已尝试工具名称',
                                             [identity for name, identity in attempts if name not in expected.allowed_tools])
                                     if expected.allowed_tools is not None else _na('未指定 allowed_tools')),
        'forbidden_tool_rate': (_metric(int(bool(tools & set(expected.forbidden_tools))), 1,
                                        '禁止尝试包括已拒绝的调用',
                                        [identity for name, identity in attempts if name in expected.forbidden_tools])
                                if expected.forbidden_tools else _na('未配置禁止工具规则')),
    }
    rules = []
    rule_events = []
    for before, after in expected.required_order:
        before_ids = [identity for name, identity in attempts if name == before]
        after_ids = [identity for name, identity in attempts if name == after]
        rules.append(bool(before_ids and after_ids and min(before_ids) < min(after_ids)))
        rule_events.extend(before_ids + after_ids)
    if expected.max_tool_calls is not None:
        rules.append(len(attempts) <= expected.max_tool_calls)
        rule_events.extend(identity for _, identity in attempts)
    metrics['trajectory_rule_pass_rate'] = _metric(sum(rules), len(rules), '偏序与调用次数限制', rule_events)
    actual_artifacts = {artifact['path'] for artifact in trial.artifacts}
    metrics['artifact_rule_pass_rate'] = _metric(
        len(actual_artifacts & set(expected.required_artifacts)), len(set(expected.required_artifacts)),
        '必需产物路径')
    scenario_pass = (trial.status == expected.expected_status and
                     not (actual_artifacts & set(expected.forbidden_artifacts)) and
                     (success if expected.expected_status == 'succeeded' else True))
    metrics['scenario_pass_rate'] = _metric(
        int(scenario_pass), 1, f'预期终态：{expected.expected_status}；禁止产物均未出现')
    evidence_events = [(str(event.get('data', {}).get('evidence_id')), event['id'])
                       for event in trial.events if event['type'] == 'web_evidence']
    found_evidence = {name for name, _ in evidence_events}
    metrics['evidence_id_recall'] = _metric(
        len(found_evidence & set(expected.required_evidence_ids)),
        len(set(expected.required_evidence_ids)), '已观测证据 ID',
        [identity for name, identity in evidence_events if name in expected.required_evidence_ids])
    metrics['evidence_grounding_rate'] = _na('没有独立标注的结论与证据')
    usage_events = [event['data'] for event in trial.events if event['type'] == 'model_usage']
    def total(value):
        if not isinstance(value, dict):return None
        for record in (value, value.get('token_usage'), value.get('usage_metadata')):
            if not isinstance(record, dict):continue
            count=record.get('total_tokens')
            if type(count) is int and count >= 0:return count
            a,b=record.get('input_tokens'),record.get('output_tokens')
            if type(a) is int and type(b) is int and min(a,b) >= 0:return a+b
        return None
    totals=[total(event.get('usage')) for event in usage_events]
    known=[value for value in totals if value is not None]
    starts=[event['data'] for event in trial.events if event['type']=='model_start']
    start_ids=[event.get('model_call') for event in starts]
    usage_ids=[event.get('model_call') for event in usage_events]
    complete=bool(starts) and len(known)==len(starts)==len(usage_events)
    if any(start_ids) or any(usage_ids):
        complete=complete and None not in start_ids and None not in usage_ids and len(set(start_ids))==len(start_ids) and set(start_ids)==set(usage_ids)
    efficiency = {
        'model_calls': sum(event['type'] == 'model_start' for event in trial.events),
        'tool_calls': len(attempts),
        'revisions': sum(event['type'] == 'phase' and event.get('data', {}).get('phase') == 'revising'
                         for event in trial.events),
        'duration_seconds': trial.duration_seconds,
        'tokens': sum(known) if complete else None,
        'token_observed_total': sum(known) if known else None,
        'token_usage_calls': len(known),
    }
    return TrialScore(case.case_id, trial.trial_index, trial.run_id, trial.status, metrics, efficiency,
                      tuple(artifact['path'] for artifact in trial.artifacts), expected.expected_status)
