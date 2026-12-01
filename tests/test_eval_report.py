from agent_harness.evals.contracts import EvalCase
from agent_harness.evals.runner import TrialSnapshot
from agent_harness.evals.scorers import score_trial
from test_eval_contracts import case


def test_report_keeps_denominators_categories_and_case_identity(tmp_path):
    from agent_harness.evals.report import summarize, write_report

    definition = EvalCase.model_validate(case())
    events = ({'id': 1, 'type': 'tool_start', 'data': {'call_id': 'one', 'tool': 'write_text'}},
              {'id': 2, 'type': 'check_result', 'data': {'passed': True}})
    good = score_trial(definition, TrialSnapshot('file-one', 1, 'run-one', 'succeeded', events,
                                                  ({'path': 'report.txt', 'sha256': 'abc'},), 2.0))
    waiting = score_trial(definition, TrialSnapshot('file-one', 2, 'run-two', 'waiting', (), (), 1.0))
    summary = summarize([good, waiting], {'file-one': 'file'})
    assert summary['metrics']['task_success_rate']['numerator'] == 1
    assert summary['metrics']['task_success_rate']['denominator'] == 2
    assert summary['categories']['file']['trials'] == 2
    assert summary['efficiency']['tokens']['n'] == 0
    assert summary['trials'][0]['run_id'] == 'run-one'
    write_report(summary, tmp_path)
    assert (tmp_path / 'report.json').exists()
    assert 'run-two' in (tmp_path / 'report.md').read_text(encoding='utf-8')


def test_compare_pairs_matching_dataset_case_and_trial():
    import pytest
    from agent_harness.evals.report import compare

    def report(value, dataset='same'):
        return {'dataset_sha256': dataset, 'scorer_version': 'deterministic-v1',
                'config_fingerprint': 'config-1',
                'case_environments': {'file-one': {'mode': 'fixture'}},
                'metrics': {'task_success_rate': {'value': value, 'numerator': int(value),
                                                  'denominator': 1}},
                'trials': [{'case_id': 'file-one', 'trial_index': 1,
                            'metrics': {'task_success_rate': {'value': value}},
                            'run_id': f'run-{value}'}]}

    result = compare(report(0), report(1))
    assert result['overall']['task_success_rate']['delta'] == 1
    assert result['pairs'][0]['deltas']['task_success_rate'] == 1
    with pytest.raises(ValueError, match='数据集哈希不同'):
        compare(report(0), report(1, dataset='other'))
    altered = report(1)
    altered['case_environments']['file-one']['mode'] = 'simulated'
    with pytest.raises(ValueError, match='用例环境不同'):
        compare(report(0), altered)
