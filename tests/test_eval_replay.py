"""Offline replay must retain denominators and never execute models or tools."""
import json
import hashlib
from dataclasses import asdict
from datetime import datetime, UTC

import pytest

from agent_harness.evals.contracts import EvalManifest, load_dataset
from agent_harness.evals.runner import TrialSnapshot
from agent_harness.evals.replay import rescore_batch
from test_eval_contracts import case


def batch(tmp_path):
    root = tmp_path / 'original'
    root.mkdir()
    dataset_path = root / 'dataset.jsonl'
    dataset_path.write_text(json.dumps(case()) + '\n',encoding='utf-8')
    dataset = load_dataset(dataset_path)
    manifest = EvalManifest(dataset_sha256=dataset.sha256, code_commit='test', source_fingerprint='a'*64, runtime_fingerprint='b'*64, working_tree_dirty=True,
        config_fingerprint='test', model_id='offline-fixture', scorer_version='deterministic-v2',
        started_at=datetime.now(UTC), environment_modes=['fixture'], trials_per_case=1)
    (root / 'manifest.json').write_text(manifest.model_dump_json(),encoding='utf-8')
    target = root / 'file-one-1'
    target.mkdir()
    snapshot = TrialSnapshot('file-one',1,'run-test','succeeded',
        ({'id':1,'type':'check_result','data':{'passed':True}},),({'path':'report.txt'},),1.0)
    (target / 'trial.json').write_text(json.dumps(asdict(snapshot)),encoding='utf-8')
    data = manifest.model_dump(mode='json')
    data['trial_sha256'] = {'file-one-1/trial.json': hashlib.sha256((target/'trial.json').read_bytes()).hexdigest()}
    (root/'manifest.json').write_text(json.dumps(data), encoding='utf-8')
    return root


def test_rescore_reads_frozen_snapshots_and_writes_separate_report(tmp_path,monkeypatch):
    from agent_harness.engine.runtime import Harness
    monkeypatch.setattr(Harness,'execute',lambda *_args,**_kw: pytest.fail('replay cannot execute'))
    root = batch(tmp_path)
    original = {p.relative_to(root):p.read_bytes() for p in root.rglob('*') if p.is_file()}
    summary = rescore_batch(root, output_dir=tmp_path/'rescored')
    assert summary['source_fingerprint'] == 'a'*64
    assert summary['runtime_fingerprint'] == 'b'*64
    assert summary['working_tree_dirty'] is True
    assert summary['trial_count'] == 1
    assert summary['metrics']['task_success_rate']['denominator'] == 1
    assert summary['trials'][0]['run_id'] == 'run-test'
    assert (tmp_path/'rescored/report.md').exists()
    assert original == {p.relative_to(root):p.read_bytes() for p in root.rglob('*') if p.is_file()}


def test_rescore_rejects_hash_mismatch_missing_trials_and_overwrite(tmp_path):
    root=batch(tmp_path)
    with pytest.raises(ValueError,match='重新评分输出必须与已保存批次分离'):
        rescore_batch(root,output_dir=root)
    altered=tmp_path/'altered.jsonl'
    altered.write_text((root/'dataset.jsonl').read_text()+'\n')
    with pytest.raises(ValueError,match='数据集哈希与已保存批次不匹配'):
        rescore_batch(root,dataset_path=altered,output_dir=tmp_path/'bad')
    (root/'file-one-1/trial.json').unlink()
    with pytest.raises(ValueError,match='已保存试验缺失或与清单不匹配'):
        rescore_batch(root,output_dir=tmp_path/'bad')
    assert not (tmp_path/'bad').exists()


def test_cli_score_uses_saved_batch_without_loading_live_config(tmp_path,monkeypatch,capsys):
    import sys
    from agent_harness.cli import main
    root=batch(tmp_path)
    monkeypatch.setattr(sys,'argv',['harness','eval','score',str(root),'--output',str(tmp_path/'score')])
    main()
    assert '离线重新评分' in capsys.readouterr().out
    assert (tmp_path/'score/report.json').exists()


def test_rescore_rejects_modified_snapshot(tmp_path):
    root = batch(tmp_path)
    path = root/'file-one-1/trial.json'
    snapshot = json.loads(path.read_text())
    snapshot['status'] = 'failed'
    path.write_text(json.dumps(snapshot))
    with pytest.raises(ValueError, match='快照哈希与已保存清单不匹配'):
        rescore_batch(root)


def test_legacy_rescore_never_infers_count_from_remaining_trials(tmp_path):
    root = batch(tmp_path)
    manifest = json.loads((root/'manifest.json').read_text())
    manifest.pop('trial_sha256')
    manifest.pop('trials_per_case')
    (root/'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match='旧版快照未经验证'):
        rescore_batch(root)
    with pytest.raises(ValueError, match='试验次数'):
        rescore_batch(root, allow_unverified_snapshots=True)
    (root/'report.json').write_text(json.dumps({'trials':[{'case_id':'file-one','trial_index':1}, {'case_id':'file-one','trial_index':2}]}))
    with pytest.raises(ValueError, match='已保存试验缺失或与清单不匹配'):
        rescore_batch(root, allow_unverified_snapshots=True)
    with pytest.raises(ValueError, match='试验次数'):
        rescore_batch(root, allow_unverified_snapshots=True, expected_trials=1)
    (root/'report.json').unlink()
    summary = rescore_batch(root, allow_unverified_snapshots=True, expected_trials=1)
    assert summary['snapshot_integrity_verified'] is False
