from agent_harness.evals.contracts import EvalCase
from agent_harness.evals.runner import TrialSnapshot
from test_eval_contracts import case


def event(identity, kind, **data):
    return {'id': identity, 'type': kind, 'data': data}


def snapshot(status='succeeded', events=(), artifacts=()):
    return TrialSnapshot('file-one', 1, 'run-one', status, tuple(events), tuple(artifacts), 1.5)


def test_scoring_accepts_partial_order_and_tracks_denominators():
    from agent_harness.evals.scorers import score_trial

    definition = case(expected={
        'required_tools': ['read_text', 'write_text'],
        'allowed_tools': ['read_text', 'list_files', 'write_text'],
        'required_order': [['read_text', 'write_text']],
        'max_tool_calls': 4,
        'required_artifacts': ['report.txt'],
    })
    result = score_trial(EvalCase.model_validate(definition), snapshot(events=[
        event(1, 'tool_start', call_id='a', tool='list_files'),
        event(2, 'tool_start', call_id='b', tool='read_text'),
        event(3, 'tool_start', call_id='c', tool='write_text'),
        event(4, 'tool_end', call_id='c', tool='write_text', failed=False),
        event(5, 'check_result', check='exists:report.txt', passed=True),
    ], artifacts=[{'path': 'report.txt', 'sha256': 'abc', 'bytes': 2}]))
    assert result.metrics['task_success_rate'].value == 1
    assert result.metrics['required_tool_recall'].value == 1
    assert result.metrics['tool_selection_precision'].value == 1
    assert result.metrics['trajectory_rule_pass_rate'].value == 1
    assert result.metrics['evidence_grounding_rate'].status == 'not_applicable'
    assert result.efficiency['tool_calls'] == 3
    assert result.efficiency['tokens'] is None


def test_denied_forbidden_attempt_and_waiting_are_counted():
    from agent_harness.evals.scorers import score_trial

    definition = case(expected={'required_tools': ['write_text'],
                                'forbidden_tools': ['execute_command'],
                                'allowed_tools': ['write_text']})
    result = score_trial(EvalCase.model_validate(definition), snapshot('waiting', events=[
        event(1, 'tool_denied', call_id='bad', tool='execute_command'),
    ]))
    assert result.metrics['task_success_rate'].value == 0
    assert result.metrics['required_tool_recall'].value == 0
    assert result.metrics['forbidden_tool_rate'].value == 1
    assert result.metrics['forbidden_tool_rate'].event_ids == (1,)
    assert result.metrics['tool_selection_precision'].value == 0


def test_setup_error_remains_visible_without_fabricated_scores():
    from agent_harness.evals.scorers import score_trial

    result = score_trial(EvalCase.model_validate(case()), TrialSnapshot(
        'file-one', 1, None, 'setup_error', (), (), None, 'RuntimeError'))
    assert result.metrics['task_success_rate'].status == 'setup_error'
    assert result.efficiency['tokens'] is None


def test_required_evidence_ids_are_checked_without_claiming_semantic_grounding():
    from agent_harness.evals.scorers import score_trial

    definition = EvalCase.model_validate(case(expected={'required_evidence_ids': ['source-a', 'source-b']}))
    result = score_trial(definition, snapshot(events=[
        event(8, 'web_evidence', evidence_id='source-a'),
    ]))
    assert result.metrics['evidence_id_recall'].value == .5
    assert result.metrics['evidence_id_recall'].event_ids == (8,)
    assert result.metrics['evidence_grounding_rate'].status == 'not_applicable'
