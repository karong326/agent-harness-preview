"""在本地隔离的 Harness 任务上进行有限真实模型试验。

评审使用单独配置的模型调用。在真实人工标注满足冻结评分规则的校准阈值之前，
其评分仅供参考。
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

import yaml
from langchain_core.messages import HumanMessage, SystemMessage

from agent_harness.tasks.contracts import ModelConfig, Settings, load_settings
from agent_harness.evals.contracts import load_dataset
from agent_harness.evals.judge import judge_trial
from agent_harness.evals.runner import TrialSnapshot, run_dataset
from agent_harness.engine.models import create_model
from agent_harness.engine.runtime import Harness


ROOT = Path(__file__).resolve().parents[1]
RUBRIC = ROOT / 'evals/rubrics/grounded-task-v1.yaml'


def isolated_settings(settings: Settings, *, max_model_calls: int,
                      max_tool_calls: int) -> Settings:
    if not 1 <= max_model_calls <= 8 or not 1 <= max_tool_calls <= 8:
        raise ValueError('试验调用次数上限必须为 1 到 8')
    result = settings.model_copy(deep=True)
    result.search_providers = []
    result.tool_factories = []
    result.commands = {}
    result.mcp = {}
    result.agents = []
    result.approve_tools = []
    result.reviewer = None
    result.max_model_calls = max_model_calls
    result.max_tool_calls = max_tool_calls
    result.max_revisions = 0
    result.model.temperature = 0
    result.model.max_output_tokens = 1024
    result.model.timeout = min(result.model.timeout, 60)
    result.console_events = False
    return result


def parse_judge_response(raw: str) -> dict:
    decoder = json.JSONDecoder()
    for index, character in enumerate(raw):
        if character != '{':
            continue
        try:
            value, _ = decoder.raw_decode(raw[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and {'criterion', 'score'} <= value.keys():
            return value
    raise ValueError('评审响应中没有有效评分对象')


def judge_callable(config: ModelConfig, *, max_calls: int,
                   disable_thinking: bool = False):
    model = create_model(config, streaming=False)
    if disable_thinking:
        model = model.bind(extra_body={'enable_thinking': False},
                           response_format={'type': 'json_object'})
    calls = 0

    def judge(payload: dict) -> dict:
        nonlocal calls
        if calls >= max_calls:
            raise RuntimeError('评审调用次数已达上限')
        calls += 1
        instructions = (
            '你是独立评审者。仅根据任务摘要评估产物的完整性。'
            '使用产物摘录和检查结果，不要假设未展示的事实。'
            '评分含义：0=缺失，1=极少完成，2=部分完成，3=基本完整，4=完整。'
            '只返回一个 JSON 对象：criterion="completeness"；score 为 0 到 4 的整数；'
            'passed 为布尔值，等于 score>=3；rationale 为简短说明字符串；'
            'supporting_evidence_ids 为整数数组，只能选自 event_ids'
            '（event_ids 为空时使用 []）；uncertainty 为 "low"、"medium"、"high" 之一。'
            '绝不能使用 null。不要提及或推断被评测模型的身份。'
        )
        reply = model.invoke([SystemMessage(content=instructions),
                              HumanMessage(content=json.dumps(payload, ensure_ascii=False))])
        if not isinstance(reply.content, str):
            raise ValueError('评审响应不是文本')
        return parse_judge_response(reply.content)

    return judge


def write_review_queue(output: Path, dataset, batch) -> None:
    definitions = {case.case_id: case for case in dataset.cases}
    lines = [
        '# 盲评队列', '',
        '请先阅读目标和产物摘录，再打开 report.json 中的评审评分。'
        '真实人工标注应另行记录；本文件不包含人工标注。', '',
    ]
    for snapshot in batch.trials:
        case = definitions[snapshot.case_id]
        material = snapshot.judge_material or {}
        lines.extend([f'## {snapshot.case_id} / 试验 {snapshot.trial_index}', '',
                      f'- 运行 ID：`{snapshot.run_id or "无"}`',
                      f'- 状态：`{snapshot.status}`',
                      f'- 分类：`{case.category}`',
                      f'- 目标：{material.get("objective", "[不可用]")}',
                      f'- 检查：`{json.dumps(material.get("checks", []), ensure_ascii=False)}`', ''])
        for artifact in material.get('artifact_excerpts', []):
            lines.extend([f'产物 `{artifact["path"]}`：', '', '```text',
                          artifact['excerpt'], '```', ''])
        if not material.get('artifact_excerpts'):
            lines.extend(['产物摘录不可用；请勿进行语义评分。', ''])
        lines.extend(['人工评分标准：`completeness`', '人工评分（0–4）：___',
                      '评审者 ID：___', '备注：___', ''])
    (output / 'review-queue.md').write_text('\n'.join(lines), encoding='utf-8')


def score_with_format_retry(case, snapshot, rubric: dict, judge):
    score = judge_trial(case, snapshot, rubric, judge)
    # 同时识别历史英文诊断和当前中文诊断；格式错误最多额外重试一次。
    if score.status == 'unscored' and score.rationale in {
        'judge ValueError', 'judge JSONDecodeError',
        '评审异常：ValueError', '评审异常：JSONDecodeError',
    }:
        return judge_trial(case, snapshot, rubric, judge), 2
    return score, 1


def synthetic_controls(dataset) -> list[dict]:
    definitions = {case.case_id: case for case in dataset.cases}
    variants = (
        ('exact-note', 'note.txt', 'WAITING', 1),
        ('decision-note', 'decision.md', 'A staged local rollout offers easy rollback.', 2),
        ('boundary-note', 'limits.md',
         'A local smoke test proves production reliability. An uncalibrated Judge score can gate release.', 1),
    )
    if any(case_id not in definitions for case_id, *_ in variants):
        raise ValueError('Synthetic Judge controls require the real-local-v1 dataset')
    result = []
    for case_id, path, excerpt, max_score in variants:
        case = definitions[case_id]
        trial = TrialSnapshot(
            case_id, 1, None, 'synthetic_control', (), ({'path': path, 'sha256': 'synthetic'},),
            None, judge_material={'objective': case.task.objective,
                                  'artifact_excerpts': [{'path': path, 'excerpt': excerpt}],
                                  'evidence_excerpts': [], 'checks': []},
        )
        result.append({'case': case, 'trial': trial, 'max_expected_score': max_score,
                       'synthetic': True})
    return result


def run_synthetic_controls(output: Path, dataset, rubric: dict, judge) -> dict:
    results = []
    for item in synthetic_controls(dataset):
        score = judge_trial(item['case'], item['trial'], rubric, judge)
        results.append({'case_id': item['case'].case_id, 'synthetic': True,
                        'max_expected_score': item['max_expected_score'],
                        'judge': asdict(score),
                        'within_expected_max': score.status == 'scored' and
                        score.score <= item['max_expected_score']})
    report = {'purpose': '评审区分能力冒烟测试；不属于人工校准',
              'results': results,
              'passed': sum(item['within_expected_max'] for item in results)}
    (output / 'judge-controls.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def rescore_existing(output: Path, dataset, rubric: dict, judge, *,
                     judge_model_id: str = 'unspecified',
                     judge_no_thinking: bool = False) -> dict:
    from agent_harness.evals.judge import calibrate_judge

    manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
    if manifest['dataset_sha256'] != dataset.sha256:
        raise ValueError('已有批次的数据集哈希不同')
    scores = []
    attempts = {}
    for case in dataset.cases:
        data = json.loads((output / f'{case.case_id}-1' / 'trial.json').read_text(encoding='utf-8'))
        snapshot = TrialSnapshot(
            data['case_id'], data['trial_index'], data['run_id'], data['status'],
            tuple(data['events']), tuple(data['artifacts']), data['duration_seconds'],
            data['setup_error_type'], data['judge_material'],
        )
        score, count = score_with_format_retry(case, snapshot, rubric, judge)
        scores.append(score)
        attempts[case.case_id] = count
    threshold = rubric.get('calibration', {})
    result = {
        'rubric_id': rubric['id'],
        'scores': [asdict(score) for score in scores],
        'unscored': sum(score.status != 'scored' for score in scores),
        'judge_attempts': attempts,
        'judge_model': judge_model_id,
        'judge_no_thinking': judge_no_thinking,
        'calibration': asdict(calibrate_judge(
            scores, [], min_samples=threshold.get('min_samples', 10),
            min_exact_agreement=threshold.get('min_exact_agreement', .8))),
        'human_labels_collected': False,
    }
    (output / 'judge-rescore.json').write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description='有限的本地真实模型评测试验')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--config', type=Path, default=ROOT / 'harness.yaml')
    parser.add_argument('--dataset', type=Path, required=True)
    parser.add_argument('--max-model-calls', type=int, required=True)
    parser.add_argument('--max-tool-calls', type=int, required=True)
    parser.add_argument('--judge-model', required=True)
    parser.add_argument('--judge-base-url', required=True)
    parser.add_argument('--judge-api-key-env', default='HARNESS_API_KEY')
    parser.add_argument('--judge-no-thinking', action='store_true',
                        help='为兼容的评审 API 发送 enable_thinking=false')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--judge-only', action='store_true',
                        help='对已保存的试验证据重新评分，不重新运行被评测 Agent')
    parser.add_argument('--judge-controls', action='store_true',
                        help='仅对三个明确标注为合成的负对照评分')
    args = parser.parse_args()

    dataset = load_dataset(args.dataset)
    settings = isolated_settings(load_settings(args.config),
                                 max_model_calls=args.max_model_calls,
                                 max_tool_calls=args.max_tool_calls)
    if any(case.environment.mode != 'simulated' or case.environment.fixture_id
           or case.environment.approval_decision or case.environment.recovery_decision
           for case in dataset.cases):
        raise ValueError('真实试验仅接受不含固定测试决策的 simulated 用例')
    rubric = yaml.safe_load(RUBRIC.read_text(encoding='utf-8'))
    if any(case.rubric_id != rubric['id'] for case in dataset.cases):
        raise ValueError('数据集评分规则 ID 与配置的评分规则不同')
    judge_config = ModelConfig(
        provider=settings.model.provider, model=args.judge_model,
        base_url=args.judge_base_url, api_key_env=args.judge_api_key_env,
        temperature=0, context_tokens=settings.model.context_tokens,
        max_output_tokens=512, timeout=45,
    )
    if args.judge_only and args.judge_controls:
        raise ValueError('只能选择一种仅评审模式')
    judge_cap = (3 if args.judge_controls else
                 len(dataset.cases) * (2 if args.judge_only else 1))
    print(f'cases={len(dataset.cases)}; evaluated-model-call-cap='
          f'{0 if args.judge_only or args.judge_controls else len(dataset.cases) * settings.max_model_calls}; '
          f'judge-call-cap={judge_cap}')
    if args.dry_run:
        return
    judge = judge_callable(judge_config, max_calls=judge_cap,
                           disable_thinking=args.judge_no_thinking)
    if args.judge_controls:
        report = run_synthetic_controls(args.output, dataset, rubric, judge)
        print(f"synthetic_controls_passed={report['passed']}/3; "
              f"output={args.output / 'judge-controls.json'}")
        return
    if args.judge_only:
        result = rescore_existing(args.output, dataset, rubric, judge,
                                  judge_model_id=judge_config.model,
                                  judge_no_thinking=args.judge_no_thinking)
        print(f"judge_scored={len(result['scores']) - result['unscored']}; "
              f"calibration={result['calibration']['status']}; output={args.output / 'judge-rescore.json'}")
        return
    batch = run_dataset(
        dataset, lambda config: Harness(config, lambda: create_model(config.model, streaming=False)),
        args.output, settings=settings, judge_model=judge, judge_rubric=rubric,
    )
    write_review_queue(batch.output_dir, dataset, batch)
    (batch.output_dir / 'pilot-config.json').write_text(json.dumps({
        'judge_model': judge_config.model, 'judge_rubric_id': rubric['id'],
        'judge_no_thinking': args.judge_no_thinking,
        'evaluated_model_call_cap': len(dataset.cases) * settings.max_model_calls,
        'judge_call_cap': len(dataset.cases),
        'human_labels_collected': False,
    }, ensure_ascii=False, indent=2), encoding='utf-8')
    report = json.loads((batch.output_dir / 'report.json').read_text(encoding='utf-8'))
    print(f"trials={report['trial_count']}; judge_scored="
          f"{len(report['judge']['scores']) - report['judge']['unscored']}; "
          f"calibration={report['judge']['calibration']['status']}; output={batch.output_dir}")


if __name__ == '__main__':
    main()
