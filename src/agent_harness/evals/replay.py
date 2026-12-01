'根据不可变的已保存评测快照重新计算确定性指标。'
from __future__ import annotations

import json
import hashlib
from pathlib import Path

from agent_harness.evals.contracts import EvalManifest, load_dataset
from agent_harness.evals.report import summarize, write_report
from agent_harness.evals.runner import TrialSnapshot
from agent_harness.evals.scorers import score_trial
from agent_harness.evals.version import SCORER_VERSION


def rescore_batch(batch_dir, *, dataset_path=None, output_dir=None,
                  allow_unverified_snapshots=False, expected_trials=None):
    source = Path(batch_dir).resolve()
    output = Path(output_dir).resolve() if output_dir else source.with_name(source.name + '-rescored')
    if output == source or output.is_relative_to(source) or source.is_relative_to(output):
        raise ValueError('重新评分输出必须与已保存批次分离')
    if output.exists() and any(output.iterdir()):
        raise ValueError('重新评分输出目录必须为空')
    manifest = EvalManifest.model_validate_json((source / 'manifest.json').read_text(encoding='utf-8'))
    definitions_path = Path(dataset_path) if dataset_path else source / 'dataset.jsonl'
    if not definitions_path.exists():
        raise ValueError('缺少已保存的数据集；请用 --dataset 指定原始数据集')
    dataset = load_dataset(definitions_path)
    if dataset.sha256 != manifest.dataset_sha256:
        raise ValueError('数据集哈希与已保存批次不匹配')
    if manifest.scorer_version != SCORER_VERSION:
        raise ValueError('不支持已保存的评分器版本')
    cases = {case.case_id: case for case in dataset.cases}
    snapshots = []
    keys = set()
    paths = sorted([*source.glob('*/trial.json'), *source.glob('trials/*.json')])
    verified = bool(manifest.trial_sha256)
    if verified:
        observed = {path.relative_to(source).as_posix(): path for path in paths}
        if set(observed) != set(manifest.trial_sha256):
            raise ValueError('已保存试验缺失或与清单不匹配')
        if any(hashlib.sha256(observed[name].read_bytes()).hexdigest() != digest
               for name, digest in manifest.trial_sha256.items()):
            raise ValueError('快照哈希与已保存清单不匹配')
    elif not allow_unverified_snapshots:
        raise ValueError('旧版快照未经验证；请明确使用 --allow-unverified-snapshots')
    count = manifest.trials_per_case
    expected = None
    if count is None and (source / 'report.json').exists():
        report = json.loads((source / 'report.json').read_text(encoding='utf-8'))
        recorded = report.get('trials', [])
        expected = {(item['case_id'], item['trial_index']) for item in recorded}
        if not expected or len(expected) != len(recorded):
            raise ValueError('原始报告的试验次数无效')
        count = max(index for _, index in expected)
        complete = {(case_id, index) for case_id in cases for index in range(1, count + 1)}
        if expected != complete:
            raise ValueError('原始报告未包含完整的试验次数')
    if expected_trials is not None:
        if not 1 <= expected_trials <= 20 or (count is not None and count != expected_trials):
            raise ValueError('明确指定的试验次数与已保存批次不匹配')
        count = expected_trials
    if count is None:
        raise ValueError('旧版试验次数未知；请用 --trials 指定原始次数')
    for path in paths:
        snapshot = TrialSnapshot(**json.loads(path.read_text(encoding='utf-8')))
        key = (snapshot.case_id, snapshot.trial_index)
        if (snapshot.case_id not in cases or not isinstance(snapshot.trial_index, int)
                or not 1 <= snapshot.trial_index <= 20 or key in keys):
            raise ValueError('已保存试验未知、无效或重复')
        keys.add(key)
        snapshots.append(snapshot)
    expected = {(case_id, index) for case_id in cases for index in range(1, count + 1)}
    if keys != expected:
        raise ValueError('已保存试验缺失或与清单不匹配')
    snapshots.sort(key=lambda item: (item.case_id, item.trial_index))
    summary = summarize([score_trial(cases[snapshot.case_id], snapshot) for snapshot in snapshots],
                        {case.case_id: case.category for case in dataset.cases})
    summary.update(dataset_sha256=dataset.sha256, scorer_version=manifest.scorer_version,
                   config_fingerprint=manifest.config_fingerprint, model_id=manifest.model_id,
                   source_fingerprint=manifest.source_fingerprint,
                   runtime_fingerprint=manifest.runtime_fingerprint,
                   working_tree_dirty=manifest.working_tree_dirty,
                   judge_recomputed=False, replayed_from_saved_snapshots=True,
                   manifest_trial_count_known=manifest.trials_per_case is not None,
                   snapshot_integrity_verified=verified,
                   case_environments={case.case_id: case.environment.model_dump(mode='json')
                                      for case in dataset.cases})
    write_report(summary, output)
    (output / 'manifest.json').write_text(manifest.model_dump_json(indent=2), encoding='utf-8')
    return summary
