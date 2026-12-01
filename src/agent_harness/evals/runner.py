'仅使用 Harness 公开操作，按顺序执行隔离评测。'

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from agent_harness.tasks.contracts import MCPConfig, Settings
from agent_harness.engine.runtime import Harness
from agent_harness.infrastructure.storage import redact
from agent_harness.artifacts.workspace import Workspace
from agent_harness.evals.contracts import Dataset, EvalManifest
from agent_harness.evals.version import SCORER_VERSION, source_fingerprint, runtime_fingerprint


@dataclass(frozen=True)
class TrialSnapshot:
    case_id: str
    trial_index: int
    run_id: str | None
    status: str
    events: tuple[dict, ...]
    artifacts: tuple[dict, ...]
    duration_seconds: float | None
    setup_error_type: str | None = None
    judge_material: dict | None = None


@dataclass(frozen=True)
class EvalBatch:
    manifest: EvalManifest
    trials: tuple[TrialSnapshot, ...]
    output_dir: Path


def _events(harness: Harness, run_id: str) -> tuple[dict, ...]:
    events = []
    cursor = 0
    while page := harness.ledger.events(run_id, cursor, 1000):
        events.extend(page)
        cursor = page[-1]['id']
    return tuple(events)


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding='utf-8')


def _safe_excerpt(value: str, limit: int) -> str:
    result = redact(value)
    result = re.sub(r'\b[^\s@]+@[^\s@]+\.[^\s@]+\b', '[REDACTED_EMAIL]', result)
    result = re.sub(r'https?://[^\s]+', '[REDACTED_URL]', result)
    return result[:limit]


def _judge_material(case, harness, run_id, events, artifacts) -> dict:
    workspace = Workspace(harness.ledger.artifact_root(run_id))
    excerpts = []
    ordered = sorted(artifacts, key=lambda item: (item['path'] not in case.expected.required_artifacts,
                                                   item['path']))
    for artifact in ordered:
        if len(excerpts) >= 3 or artifact['path'].startswith('.') or artifact.get('bytes', 0) > 100_000:
            continue
        path = workspace.path(artifact['path'])
        try:
            content = path.read_text(encoding='utf-8')
            if case.task.inputs.get(artifact['path']) == content:
                continue
            excerpts.append({'path': artifact['path'],
                             'excerpt': _safe_excerpt(content, 1600)})
        except (UnicodeError, OSError):
            continue
    evidence = []
    for event in events:
        if event['type'] != 'web_evidence' or len(evidence) >= 3:
            continue
        try:
            record = json.loads(workspace.path(event['data']['path']).read_text(encoding='utf-8'))
        except (KeyError, ValueError, OSError):
            continue
        if record.get('status') == 'ok':
            evidence.append({'event_id': event['id'],
                             'excerpt': _safe_excerpt(record.get('text', ''), 1000)})
    checks = [{'event_id': event['id'], 'passed': bool(event['data'].get('passed'))}
              for event in events if event['type'] == 'check_result'][-50:]
    return {'objective': _safe_excerpt(case.task.objective, 800),
            'artifact_excerpts': excerpts, 'evidence_excerpts': evidence, 'checks': checks}


def run_dataset(
    dataset: Dataset,
    harness_factory: Callable[[Settings], Harness],
    output_dir: str | Path,
    *,
    settings: Settings,
    trials: int = 1,
    judge_model: Callable[[dict], dict] | None = None,
    judge_rubric: dict | None = None,
    human_labels: list[dict] | None = None,
) -> EvalBatch:
    if trials < 1 or trials > 20:
        raise ValueError('试验次数须为 1 到 20')
    if judge_model is not None and (judge_rubric is None or not judge_rubric.get('id')):
        raise ValueError('评审需要版本化评分规则')
    output = Path(output_dir).resolve()
    production = Path(settings.data_dir).resolve()
    if output == production or output.is_relative_to(production) or production.is_relative_to(output):
        raise ValueError('评测输出必须与 Harness 的 data_dir 分离')
    if output.exists() and any(output.iterdir()):
        raise ValueError('评测输出目录必须为空')
    if settings.checkpoint != 'sqlite':
        raise ValueError('离线评测需要隔离的 SQLite 检查点')
    if settings.mcp or settings.commands or settings.tool_factories or settings.search_providers:
        raise ValueError('离线评测不启用外部工具')
    if settings.reviewer is not None or any(case.task.rubric for case in dataset.cases):
        raise ValueError('离线评测不启用验收复核器')
    output.mkdir(parents=True, exist_ok=True)
    try:
        commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], stderr=subprocess.DEVNULL,
                                         text=True, timeout=3).strip()
    except Exception:
        commit = 'unknown'
    try:
        dirty = bool(subprocess.check_output(['git','status','--porcelain'],stderr=subprocess.DEVNULL,timeout=3))
    except Exception:
        dirty = None
    configuration = settings.model_dump(mode='json')
    configuration.pop('data_dir', None)
    config_fingerprint = hashlib.sha256(json.dumps(configuration, sort_keys=True).encode()).hexdigest()
    manifest = EvalManifest(
        dataset_sha256=dataset.sha256,
        code_commit=commit,
        source_fingerprint=source_fingerprint(),
        runtime_fingerprint=runtime_fingerprint(),
        working_tree_dirty=dirty,
        config_fingerprint=config_fingerprint,
        model_id=settings.model.model,
        scorer_version=SCORER_VERSION,
        started_at=datetime.now(timezone.utc),
        environment_modes=sorted({case.environment.mode for case in dataset.cases}),
        trials_per_case=trials,
    )
    _write_json(output / 'manifest.json', manifest.model_dump(mode='json'))
    raw_dataset = dataset.path.read_bytes()
    if hashlib.sha256(raw_dataset).hexdigest() != dataset.sha256:
        raise ValueError('验证后数据集发生变化')
    (output / 'dataset.jsonl').write_bytes(raw_dataset)
    snapshots = []
    for case in dataset.cases:
        for index in range(1, trials + 1):
            root = output / f'{case.case_id}-{index}'
            root.mkdir()
            config = settings.model_copy(deep=True)
            config.data_dir = str(root / 'data')
            config.skills_dir = str(root / 'skills')
            config.console_events = False
            if case.environment.fixture_id == 'mcp-echo' and case.case_id == 'mcp-echo':
                config.mcp = {'local-eval': MCPConfig(
                    connection={'transport': 'stdio', 'command': sys.executable,
                                'args': [str(Path(__file__).with_name('mcp_server.py'))]},
                    tools=['echo'], approval=False,
                )}
            if case.environment.fixture_id in {'web-blocked', 'web-valid', 'product-report'} and \
                    case.case_id == case.environment.fixture_id:
                config.tool_factories = ['agent_harness.evals.web_fixture:create_tools']
            if case.environment.approval_decision is not None:
                config.approve_tools = sorted(set(config.approve_tools) |
                                              {case.environment.approval_tool or 'write_text'})
            started = time.monotonic()
            run_id = None
            harness = None
            status = 'setup_error'
            error_type = None
            events = ()
            artifacts = ()
            judge_material = None
            try:
                frozen_config = config.model_dump(mode='json')
                harness = harness_factory(config)
                if config.model_dump(mode='json') != frozen_config or \
                        harness.settings.model_dump(mode='json') != frozen_config:
                    raise ValueError('Harness 工厂修改了隔离设置')
                task = case.task.model_copy(deep=True)
                task.user_id = f'eval-{case.case_id}-{index}'
                run_id = harness.create(task)
                if case.case_id == 'uncertain-write' and case.environment.fixture_id == 'uncertain-write':
                    harness.ledger.receipt(run_id, 'coordinator:fixture-1', 'processing')
                result = harness.execute(run_id)
                if result['status'] == 'waiting' and case.environment.approval_decision is not None:
                    pending = harness.ledger.latest_event_of_kind(run_id, 'interrupt')
                    requests = pending['data'].get('requests', []) if pending else []
                    if len(requests) == 1 and requests[0].get('value', {}).get('type') == 'tool_approval' \
                            and requests[0]['value'].get('tool') == (case.environment.approval_tool or 'write_text'):
                        result = harness.execute(run_id, resume=True,
                                                 decision=case.environment.approval_decision)
                if result['status'] == 'waiting' and case.environment.recovery_decision is not None:
                    pending = harness.ledger.latest_event_of_kind(run_id, 'interrupt')
                    requests = pending['data'].get('requests', []) if pending else []
                    if len(requests) == 1 and requests[0].get('value', {}).get('type') == 'uncertain_execution' \
                            and requests[0]['value'].get('tool') == 'write_text':
                        result = harness.execute(run_id, resume=True,
                                                 decision=case.environment.recovery_decision)
                status = result['status']
                artifacts = tuple(result['artifacts'])
            except Exception as error:
                error_type = type(error).__name__
                if run_id is not None and harness is not None:
                    status = harness.inspect(run_id)['status']
                    if status == 'created':
                        status = 'setup_error'
                    artifacts = tuple(harness.inspect(run_id)['artifacts'])
            finally:
                if run_id is not None and harness is not None:
                    events = _events(harness, run_id)
                    if judge_model is not None:
                        try:
                            judge_material = _judge_material(case, harness, run_id, events, artifacts)
                        except Exception:
                            judge_material = None
            snapshot = TrialSnapshot(case.case_id, index, run_id, status, events, artifacts,
                                     time.monotonic() - started, error_type, judge_material)
            snapshots.append(snapshot)
            _write_json(root / 'trial.json', asdict(snapshot))
    hashes = {path.relative_to(output).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
              for path in output.glob('*/trial.json')}
    manifest = manifest.model_copy(update={'trial_sha256': hashes})
    _write_json(output / 'manifest.json', manifest.model_dump(mode='json'))
    batch = EvalBatch(manifest, tuple(snapshots), output)
    from agent_harness.evals.report import summarize, write_report
    from agent_harness.evals.scorers import score_trial

    definitions = {case.case_id: case for case in dataset.cases}
    scores = [score_trial(definitions[snapshot.case_id], snapshot) for snapshot in snapshots]
    summary = summarize(scores, {case.case_id: case.category for case in dataset.cases})
    summary['dataset_sha256'] = dataset.sha256
    summary['scorer_version'] = manifest.scorer_version
    summary['source_fingerprint'] = manifest.source_fingerprint
    summary['runtime_fingerprint'] = manifest.runtime_fingerprint
    summary['working_tree_dirty'] = manifest.working_tree_dirty
    summary['config_fingerprint'] = manifest.config_fingerprint
    summary['model_id'] = manifest.model_id
    summary['case_environments'] = {case.case_id: case.environment.model_dump(mode='json')
                                    for case in dataset.cases}
    if judge_model is not None:
        from agent_harness.evals.judge import calibrate_judge, judge_trial

        judge_scores = [judge_trial(definitions[snapshot.case_id], snapshot, judge_rubric, judge_model)
                        for snapshot in snapshots]
        calibration_threshold = judge_rubric.get('calibration', {})
        summary['judge'] = {
            'rubric_id': judge_rubric['id'],
            'scores': [asdict(score) for score in judge_scores],
            'calibration': asdict(calibrate_judge(
                judge_scores, human_labels or [],
                min_samples=calibration_threshold.get('min_samples', 10),
                min_exact_agreement=calibration_threshold.get('min_exact_agreement', .8))),
            'unscored': sum(score.status != 'scored' for score in judge_scores),
        }
    write_report(summary, output)
    return batch
