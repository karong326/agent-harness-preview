'离线评测的机器可读、可审阅汇总报告。'

from __future__ import annotations

import json
import math
import statistics
from pathlib import Path

from agent_harness.evals.scorers import TrialScore


def _aggregate(scores: list[TrialScore]) -> dict:
    names = sorted({name for score in scores for name in score.metrics})
    metrics = {}
    for name in names:
        entries = [score.metrics[name] for score in scores]
        scored = [entry for entry in entries if entry.status == 'scored']
        numerator = sum(entry.numerator for entry in scored)
        denominator = sum(entry.denominator for entry in scored)
        metrics[name] = {'value': numerator / denominator if denominator else None,
                         'numerator': numerator, 'denominator': denominator,
                         'n': len(scored), 'not_applicable': sum(entry.status == 'not_applicable' for entry in entries),
                         'setup_error': sum(entry.status == 'setup_error' for entry in entries)}
    efficiency = {}
    for name in ('model_calls', 'tool_calls', 'revisions', 'duration_seconds', 'tokens'):
        values = sorted(score.efficiency[name] for score in scores if score.efficiency[name] is not None)
        efficiency[name] = {'n': len(values), 'missing': len(scores) - len(values),
                            'median': statistics.median(values) if values else None,
                            'p95': values[min(len(values) - 1, math.ceil(.95 * len(values)) - 1)] if values else None}
    return {'trials': len(scores), 'statuses': {status: sum(score.run_status == status for score in scores)
                                               for status in sorted({score.run_status for score in scores})},
            'metrics': metrics, 'efficiency': efficiency}


def summarize(scores: list[TrialScore], categories: dict[str, str]) -> dict:
    if not scores:
        raise ValueError('无法汇总空评分')
    missing = {score.case_id for score in scores} - categories.keys()
    if missing:
        raise ValueError(f'缺少分类：{sorted(missing)}')
    result = _aggregate(scores)
    result['categories'] = {
        category: _aggregate([score for score in scores if categories[score.case_id] == category])
        for category in sorted(set(categories[score.case_id] for score in scores))
    }
    result['trials'] = [{
        'case_id': score.case_id, 'trial_index': score.trial_index,
        'run_id': score.run_id, 'status': score.run_status, 'expected_status': score.expected_status,
        'metrics': {name: vars(metric) for name, metric in score.metrics.items()},
        'efficiency': score.efficiency,
        'artifact_paths': score.artifact_paths,
    } for score in scores]
    result['trial_count'] = len(scores)
    return result


def write_report(summary: dict, output_dir: str | Path) -> None:
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    (output / 'report.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['# Agent 评测', '', f"试验次数：{summary['trial_count']}", '',
             '| 指标 | 数值 | 分子 / 分母 | 不适用 | 配置错误 |',
             '| --- | ---: | ---: | ---: | ---: |']
    for name, metric in summary['metrics'].items():
        value = '不适用' if metric['value'] is None else f"{metric['value']:.3f}"
        lines.append(f"| {name} | {value} | {metric['numerator']} / {metric['denominator']} | "
                     f"{metric['not_applicable']} | {metric['setup_error']} |")
    lines.extend(['', '## 试验', '', '| 用例 | 试验 | 运行 | 状态 | 预期 |',
                  '| --- | ---: | --- | --- | --- |'])
    for trial in summary['trials']:
        lines.append(f"| {trial['case_id']} | {trial['trial_index']} | {trial['run_id'] or '—'} | "
                     f"{trial['status']} | {trial['expected_status']} |")
    lines.extend(['', '## 低分项与证据', ''])
    for trial in summary['trials']:
        failures = [(name, metric) for name, metric in trial['metrics'].items()
                    if metric['status'] == 'scored' and (
                        metric['value'] > 0 if name == 'forbidden_tool_rate' else metric['value'] < 1)
                    and not (name == 'task_success_rate' and trial.get('expected_status') != 'succeeded')]
        if not failures:
            continue
        lines.append(f"### {trial['case_id']} 试验 {trial['trial_index']}（运行 {trial['run_id'] or '—'})")
        lines.append(f"产物：{', '.join(trial.get('artifact_paths', ())) or '无'}")
        for name, metric in failures:
            lines.append(f"- {name}: {metric['numerator']}/{metric['denominator']}; "
                         f"事件 ID： {', '.join(map(str, metric['event_ids'])) or '无'}; "
                         f"原因：{metric['reason']}")
        lines.append('')
    if 'judge' in summary:
        judge = summary['judge']
        lines.extend(['', '## 可选评审', '',
                      f"评分规则：{judge['rubric_id']}；未评分：{judge['unscored']}; "
                      f"校准：{judge['calibration']['status']} "
                      f"(n={judge['calibration']['n']}).", '',
                      '评审结果仅供参考，不改变运行状态。'])
    (output / 'report.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')


def compare(left: dict, right: dict) -> dict:
    if left.get('dataset_sha256') != right.get('dataset_sha256'):
        raise ValueError('数据集哈希不同')
    if left.get('scorer_version') != right.get('scorer_version'):
        raise ValueError('评分器版本不同')
    if not left.get('config_fingerprint') or not right.get('config_fingerprint'):
        raise ValueError('必须提供两份报告的配置标识')
    if not left.get('case_environments') or left['case_environments'] != right.get('case_environments'):
        raise ValueError('用例环境不同')
    key = lambda trial: (trial['case_id'], trial['trial_index'])
    left_trials = {key(trial): trial for trial in left['trials']}
    right_trials = {key(trial): trial for trial in right['trials']}
    if left_trials.keys() != right_trials.keys():
        raise ValueError('用例或试验集合不同')

    def delta(a, b):
        return None if a is None or b is None else b - a

    pairs = []
    for identity in sorted(left_trials):
        a, b = left_trials[identity], right_trials[identity]
        names = a['metrics'].keys() & b['metrics'].keys()
        pairs.append({'case_id': identity[0], 'trial_index': identity[1],
                      'left_run_id': a.get('run_id'), 'right_run_id': b.get('run_id'),
                      'deltas': {name: delta(a['metrics'][name].get('value'),
                                             b['metrics'][name].get('value')) for name in sorted(names)}})
    overall = {name: {'left': item['value'], 'right': right['metrics'][name]['value'],
                      'delta': delta(item['value'], right['metrics'][name]['value']),
                      'left_denominator': item.get('denominator'),
                      'right_denominator': right['metrics'][name].get('denominator')}
               for name, item in left['metrics'].items() if name in right['metrics']}
    return {'dataset_sha256': left['dataset_sha256'], 'scorer_version': left['scorer_version'],
            'left_config_fingerprint': left['config_fingerprint'],
            'right_config_fingerprint': right['config_fingerprint'],
            'left_model_id': left.get('model_id'), 'right_model_id': right.get('model_id'),
            'pairs': pairs, 'overall': overall}
