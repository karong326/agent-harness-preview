from pathlib import Path
from types import SimpleNamespace
import hashlib
import pytest

from agent_harness.tasks.contracts import ModelConfig, Settings
from agent_harness.evals.contracts import load_dataset
from agent_harness.evals.runner import EvalBatch, TrialSnapshot
from agent_harness.evals.contracts import EvalManifest
from datetime import datetime, timezone


from public_eval_fixtures import pilot_dataset


def test_real_local_dataset_has_ten_distinct_bounded_cases(tmp_path):
    dataset = load_dataset(pilot_dataset(tmp_path / 'pilot.jsonl'))
    assert len(dataset.cases) == 10
    assert len({case.category for case in dataset.cases}) >= 4
    assert all(case.environment.mode == 'simulated' and case.environment.fixture_id is None
               for case in dataset.cases)
    assert all(case.rubric_id == 'grounded-task-v1' and case.task.checks
               for case in dataset.cases)


def test_input_grounded_dataset_requires_read_before_write_and_exact_checks(tmp_path):
    dataset = load_dataset(pilot_dataset(tmp_path / 'pilot.jsonl', grounded=True))
    assert len(dataset.cases) == 5
    assert all(case.environment.mode == 'simulated' and case.task.inputs
               for case in dataset.cases)
    assert all({'read_text', 'write_text'} <= set(case.expected.required_tools)
               and ('read_text', 'write_text') in case.expected.required_order
               for case in dataset.cases)
    assert all(any(check.kind == 'json_schema' for check in case.task.checks)
               for case in dataset.cases)
    assert all(case.rubric_id == 'grounded-task-v1' for case in dataset.cases)


def test_judge_material_includes_modified_input_file_but_not_unchanged_input(tmp_path):
    from agent_harness.evals.runner import _judge_material

    case = next(case for case in load_dataset(pilot_dataset(tmp_path / 'pilot.jsonl', grounded=True)).cases
                if case.case_id == 'correct-stale-report')
    harness = SimpleNamespace(ledger=SimpleNamespace(artifact_root=lambda _run_id: tmp_path))
    report = tmp_path / 'report.json'
    changed = '{"passed":4,"failed":1,"total":5,"status":"needs_review"}'
    report.write_text(changed, encoding='utf-8')
    artifact = {'path': 'report.json', 'sha256': hashlib.sha256(changed.encode()).hexdigest(),
                'bytes': len(changed)}
    material = _judge_material(case, harness, 'run-1', [], [artifact])
    assert material['artifact_excerpts'] == [{'path': 'report.json', 'excerpt': changed}]

    original = case.task.inputs['report.json']
    report.write_text(original, encoding='utf-8')
    artifact['sha256'] = hashlib.sha256(original.encode()).hexdigest()
    material = _judge_material(case, harness, 'run-1', [], [artifact])
    assert material['artifact_excerpts'] == []


def test_pilot_settings_enforce_local_isolation_and_budgets(tmp_path):
    from evals.run_real_local import isolated_settings

    original = Settings(
        data_dir=str(tmp_path / 'production'),
        model=ModelConfig(model='test', base_url='http://localhost/v1'),
        search_providers=[{'name': 'search', 'url_template': 'https://example.com/?q={query}'}],
        tool_factories=['external:factory'],
    )
    pilot = isolated_settings(original, max_model_calls=6, max_tool_calls=6)
    assert pilot.search_providers == []
    assert pilot.tool_factories == []
    assert pilot.commands == {} and pilot.mcp == {} and pilot.agents == []
    assert pilot.max_model_calls == 6 and pilot.max_tool_calls == 6
    assert pilot.max_revisions == 0
    assert pilot.model.max_output_tokens == 1024
    assert original.tool_factories == ['external:factory']


def test_blind_review_queue_exposes_evidence_without_judge_scores(tmp_path):
    from evals.run_real_local import write_review_queue

    dataset = load_dataset(pilot_dataset(tmp_path / 'pilot.jsonl'))
    trial = TrialSnapshot('exact-note', 1, 'run-1', 'succeeded', (), (), 1.0,
                          judge_material={'objective': 'Create note.txt',
                                          'checks': [{'event_id': 1, 'passed': True}],
                                          'artifact_excerpts': [{'path': 'note.txt',
                                                                 'excerpt': 'READY FOR REVIEW'}]})
    manifest = EvalManifest(dataset_sha256=dataset.sha256, code_commit='x',
                            config_fingerprint='x', model_id='x', scorer_version='x',
                            started_at=datetime.now(timezone.utc), environment_modes=['simulated'])
    write_review_queue(tmp_path, dataset, EvalBatch(manifest, (trial,), tmp_path))
    text = (tmp_path / 'review-queue.md').read_text(encoding='utf-8')
    assert 'READY FOR REVIEW' in text and '人工评分（0–4）：___' in text
    assert 'judge_score' not in text


def test_judge_parser_accepts_one_json_object_with_model_wrapping():
    from evals.run_real_local import parse_judge_response

    wrapped = '<think>completed</think>\n```json\n{"criterion":"completeness","score":4}\n```'
    assert parse_judge_response(wrapped)['score'] == 4


def test_judge_format_retry_is_bounded_to_one_extra_call(tmp_path):
    from evals.run_real_local import score_with_format_retry

    case = load_dataset(pilot_dataset(tmp_path / 'pilot.jsonl')).cases[0]
    trial = TrialSnapshot(case.case_id, 1, 'run-1', 'succeeded', (),
                          ({'path': 'note.txt', 'sha256': 'x'},), 1.0,
                          judge_material={'objective': case.task.objective,
                                          'artifact_excerpts': [{'path': 'note.txt',
                                                                 'excerpt': 'READY FOR REVIEW'}]})
    calls = 0

    def judge(_payload):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ValueError('not JSON')
        return {'criterion': 'completeness', 'score': 4, 'passed': True,
                'rationale': 'complete', 'supporting_evidence_ids': [], 'uncertainty': 'low'}

    score, attempts = score_with_format_retry(case, trial, {'id': 'grounded-task-v1'}, judge)
    assert score.status == 'scored' and attempts == calls == 2


@pytest.mark.parametrize('rationale,expected_attempts', [
    ('judge ValueError', 2),
    ('judge JSONDecodeError', 2),
    ('评审异常：ValueError', 2),
    ('评审异常：JSONDecodeError', 2),
    ('评审异常：RuntimeError', 1),
])
def test_judge_format_retry_accepts_legacy_and_current_diagnostics(
        monkeypatch, rationale, expected_attempts):
    from evals import run_real_local

    calls = 0
    unscored = SimpleNamespace(status='unscored', rationale=rationale)

    def judge_trial(*_args):
        nonlocal calls
        calls += 1
        return unscored

    monkeypatch.setattr(run_real_local, 'judge_trial', judge_trial)
    score, attempts = run_real_local.score_with_format_retry(None, None, {}, None)
    assert score is unscored
    assert attempts == calls == expected_attempts


def test_synthetic_judge_controls_are_labeled_and_bounded(tmp_path):
    from evals.run_real_local import synthetic_controls

    dataset = load_dataset(pilot_dataset(tmp_path / 'pilot.jsonl'))
    controls = synthetic_controls(dataset)
    assert len(controls) == 3
    assert all(item['synthetic'] is True and item['max_expected_score'] <= 2
               and item['trial'].judge_material['artifact_excerpts'] for item in controls)


def test_input_grounded_real_cases_allow_required_planner_bookkeeping(tmp_path):
    """Planner updates are normal harness work, not unauthorized tool use."""
    dataset=load_dataset(pilot_dataset(tmp_path / 'pilot.jsonl', grounded=True))
    assert all('write_todos' in case.expected.allowed_tools for case in dataset.cases)
