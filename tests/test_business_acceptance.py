"""Hidden answer checks must not accept correct schema with wrong facts."""
import pytest
from evals.business_acceptance import assess

def test_wrong_business_values_fail_even_when_schema_is_valid():
    result=assess(status='succeeded',actual={'net':189},expected={'net':190},preserved=True)
    assert not result['content_correct'] and not result['accepted']

def test_valid_artifact_does_not_hide_failed_workflow():
    result=assess(status='failed',actual={'net':190},expected={'net':190},preserved=True)
    assert result['content_correct'] and not result['accepted']

def test_business_success_requires_preservation_and_strict_json_types():
    assert not assess(status='succeeded',actual={'ready':0},expected={'ready':False},preserved=True)['accepted']
    assert not assess(status='succeeded',actual={'net':190},expected={'net':190},preserved=False)['accepted']
    assert assess(status='succeeded',actual={'net':190},expected={'net':190},preserved=True)['accepted']


def test_business_dataset_uses_type_checks_without_answer_constants(tmp_path):
    from pathlib import Path
    from agent_harness.evals.contracts import load_dataset
    from public_eval_fixtures import pilot_dataset
    dataset=load_dataset(pilot_dataset(tmp_path / 'business.jsonl', grounded=True))
    assert len(dataset.cases)==5
    for case in dataset.cases:
        import json
        assert '"const"' not in json.dumps(case.task.model_dump(mode='json',by_alias=True))

def test_batch_score_joins_ids_and_rejects_extra_or_missing_goldens(tmp_path):
    from types import SimpleNamespace
    from evals.run_business_preview import validate_goldens
    with pytest.raises(ValueError):validate_goldens({'a':{'expected':{}}},{'a','b'})
    with pytest.raises(ValueError):validate_goldens({'a':{'expected':{}},'b':{'expected':{}}},{'a'})
    assert validate_goldens({'a':{'expected':{},'preserve_inputs':True}},{'a'})['a']['expected']=={}


def test_report_fingerprints_the_golden_bytes_actually_loaded(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from pathlib import Path
    import hashlib,json,shutil,sys
    from evals import run_business_preview as runner
    from test_harness import settings
    from public_eval_fixtures import pilot_dataset
    dataset = pilot_dataset(tmp_path / 'business.jsonl', grounded=True)
    payload = {json.loads(line)['case_id']: {'expected': {}, 'preserve_inputs': True}
               for line in dataset.read_text(encoding='utf-8').splitlines()}
    golden = tmp_path / 'golden.json'
    golden.write_text(json.dumps(payload), encoding='utf-8')
    before = golden.read_bytes()
    monkeypatch.setattr(runner,'load_settings',lambda _:settings(tmp_path/'production'))
    output=tmp_path/'output'
    def simulate_batch(*args,**kwargs):
        golden.write_bytes(before+b'\n')
        output.mkdir()
        return SimpleNamespace(output_dir=output,trials=(),manifest=SimpleNamespace(source_fingerprint='test-source'))
    monkeypatch.setattr(runner,'run_dataset',simulate_batch)
    monkeypatch.setattr(sys,'argv',['run_business_preview','--config','unused','--output',str(output), '--dataset',str(dataset), '--goldens',str(golden)])
    runner.main()
    report=json.loads((output/'business-acceptance.json').read_text())
    assert report['goldens_sha256']==hashlib.sha256(before).hexdigest()
