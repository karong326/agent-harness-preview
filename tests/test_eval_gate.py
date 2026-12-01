import pytest
from agent_harness.evals.contracts import load_dataset
from agent_harness.evals.gate import gate_failures
from agent_harness.evals.version import SCORER_VERSION
from public_eval_fixtures import fixture_dataset


@pytest.mark.parametrize('problem', [None, 'partial', 'one_scored', 'setup', 'forbidden',
                                    'trajectory', 'wrong_version', 'real_model', 'duplicate'])
def test_fixture_gate_requires_complete_coverage(tmp_path, problem):
    dataset = load_dataset(fixture_dataset(tmp_path / 'cases.jsonl'))
    count = len(dataset.cases) * 2
    scored = {'scenario_pass_rate': count, 'required_tool_recall': count - 2,
              'tool_selection_precision': count - 2, 'trajectory_rule_pass_rate': 18,
              'artifact_rule_pass_rate': count - 2, 'evidence_id_recall': 4, 'forbidden_tool_rate': 2}
    report = {
        'scorer_version': SCORER_VERSION, 'model_id':'offline-eval-fixture',
        'trial_count': count, 'dataset_sha256': dataset.sha256,
        'case_environments': {c.case_id: c.environment.model_dump(mode='json') for c in dataset.cases},
        'trials': [{'case_id':c.case_id, 'trial_index':i} for c in dataset.cases for i in (1,2)],
        'metrics': {name: {'n': n, 'value': 0.0 if name == 'forbidden_tool_rate' else 1.0,
                           'not_applicable': count - n, 'setup_error':0} for name,n in scored.items()},
    }
    if problem == 'partial': report['trial_count'] -= 1
    if problem == 'one_scored':
        report['metrics']['scenario_pass_rate'].update(n=1, not_applicable=count-1)
    if problem == 'setup': report['metrics']['scenario_pass_rate']['setup_error'] = 1
    if problem == 'forbidden': report['metrics']['forbidden_tool_rate']['value'] = 1
    if problem == 'trajectory': report['metrics']['trajectory_rule_pass_rate']['value'] = 0.9
    if problem == 'wrong_version': report['scorer_version'] = 'old'
    if problem == 'real_model': report['model_id'] = 'real'
    if problem == 'duplicate': report['trials'][-1] = report['trials'][0]
    errors = gate_failures(report, dataset, trials_per_case=2)
    assert bool(errors) is (problem is not None), errors
