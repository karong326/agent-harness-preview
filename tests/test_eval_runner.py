from public_eval_fixtures import fixture_dataset
from pathlib import Path

from langchain_core.messages import AIMessage

from test_eval_contracts import case
from test_harness import ScriptModel, action, settings


def dataset(tmp_path, cases):
    import json
    from agent_harness.evals.contracts import load_dataset

    path = tmp_path / 'dataset.jsonl'
    path.write_text(''.join(json.dumps(item) + '\n' for item in cases), encoding='utf-8')
    return load_dataset(path)


def test_runner_isolates_trials_and_keeps_event_and_artifact_snapshot(tmp_path):
    from agent_harness.engine.runtime import Harness
    from agent_harness.evals.runner import run_dataset

    cases = [case('file-one'), case('file-two')]
    for item in cases:
        item['task']['checks'][0]['path'] = 'report.txt'
    data = dataset(tmp_path, cases)
    base = settings(tmp_path / 'base')
    roots = []

    def factory(config):
        roots.append(Path(config.data_dir))
        model = ScriptModel(responses=[action('write_text', {'path': 'report.txt', 'content': 'yes'}, 'one'),
                                       AIMessage(content='Done')])
        return Harness(config, lambda: model)

    batch = run_dataset(data, factory, tmp_path / 'output', settings=base, trials=2)
    assert len(batch.trials) == 4
    assert len(set(roots)) == 4
    assert all(root.is_relative_to(tmp_path / 'output') for root in roots)
    assert all(trial.status == 'succeeded' and trial.run_id and trial.events for trial in batch.trials)
    assert all(any(artifact['path'] == 'report.txt' for artifact in trial.artifacts)
               for trial in batch.trials)
    assert (tmp_path / 'output' / 'manifest.json').exists()
    assert (tmp_path / 'output' / 'report.json').exists()
    assert (tmp_path / 'output' / 'report.md').exists()
    assert len(list((tmp_path / 'output').glob('*/trial.json'))) == 4
    assert not (tmp_path / 'base').exists()


def test_runner_preserves_waiting_and_setup_error(tmp_path):
    from agent_harness.engine.runtime import Harness
    from agent_harness.evals.runner import run_dataset

    data = dataset(tmp_path, [case()])
    base = settings(tmp_path / 'base', approve_tools=['write_text'])

    def factory(config):
        model = ScriptModel(responses=[action('write_text', {'path': 'report.txt', 'content': 'yes'}, 'one')])
        return Harness(config, lambda: model)

    batch = run_dataset(data, factory, tmp_path / 'waiting', settings=base)
    assert batch.trials[0].status == 'waiting'
    assert batch.trials[0].run_id

    def broken(_config):
        raise RuntimeError('fixture unavailable')

    failed = run_dataset(data, broken, tmp_path / 'setup-error', settings=base)
    assert failed.trials[0].status == 'setup_error'
    assert failed.trials[0].run_id is None


def test_simulated_approval_does_not_answer_unrelated_interrupt(tmp_path):
    from agent_harness.engine.runtime import Harness
    from agent_harness.evals.runner import run_dataset

    data = dataset(tmp_path, [case(environment={'mode': 'simulated', 'approval_decision': 'approve'})])
    base = settings(tmp_path / 'base')

    def factory(config):
        model = ScriptModel(responses=[action('ask_user', {'question': 'Need a human answer'}, 'one')])
        return Harness(config, lambda: model)

    batch = run_dataset(data, factory, tmp_path / 'output', settings=base)
    assert batch.trials[0].status == 'waiting'
    assert sum(event['type'] == 'service' for event in batch.trials[0].events) == 1


def test_fixture_repair_and_rejection_follow_real_graph_paths(tmp_path):
    from agent_harness.engine.runtime import Harness
    from agent_harness.evals.fixtures import fixture_model
    from agent_harness.evals.runner import run_dataset

    import json
    from agent_harness.evals.contracts import load_dataset

    source = fixture_dataset(tmp_path / 'all.jsonl').read_text(encoding='utf-8').splitlines()
    selected = [line for line in source if json.loads(line)['case_id'] in {
        'repair-content', 'approval-reject', 'mcp-echo', 'web-blocked', 'web-valid',
        'uncertain-write', 'product-report',
    }]
    path = tmp_path / 'selected.jsonl'
    path.write_text('\n'.join(selected) + '\n', encoding='utf-8')
    data = load_dataset(path)
    cases = iter(data.cases)

    def factory(config):
        model = fixture_model(next(cases))
        return Harness(config, lambda: model)

    batch = run_dataset(data, factory, tmp_path / 'output', settings=settings(tmp_path / 'base'))
    by_id = {trial.case_id: trial for trial in batch.trials}
    assert by_id['repair-content'].status == 'succeeded'
    assert any(event['type'] == 'phase' and event['data'].get('phase') == 'revising'
               for event in by_id['repair-content'].events)
    assert by_id['approval-reject'].status == 'failed'
    assert not any(artifact['path'] == 'rejected.txt' for artifact in by_id['approval-reject'].artifacts)
    from agent_harness.evals.scorers import score_trial
    rejection_case = next(item for item in data.cases if item.case_id == 'approval-reject')
    rejection_score = score_trial(rejection_case, by_id['approval-reject'])
    assert rejection_score.metrics['task_success_rate'].value == 0
    assert rejection_score.metrics['scenario_pass_rate'].value == 1
    assert by_id['mcp-echo'].status == 'succeeded'
    assert any(event['type'] == 'mcp_ready' for event in by_id['mcp-echo'].events)
    for case_id in ('web-blocked', 'web-valid'):
        assert by_id[case_id].status == 'succeeded'
        assert any(event['type'] == 'web_evidence' for event in by_id[case_id].events)
    assert by_id['uncertain-write'].status == 'succeeded'
    assert sum(event['type'] == 'service' for event in by_id['uncertain-write'].events) == 2
    assert by_id['product-report'].status == 'succeeded'
    assert any(event['type'] == 'artifact_attested' for event in by_id['product-report'].events)
    product_events = by_id['product-report'].events
    opened = next(event['id'] for event in product_events
                  if event['type'] == 'tool_start' and event['data'].get('tool') == 'web_open')
    observed = next(event['id'] for event in product_events if event['type'] == 'web_evidence')
    reported = next(event['id'] for event in product_events
                    if event['type'] == 'tool_start' and event['data'].get('tool') == 'write_purchase_report')
    assert opened < observed < reported
    product_path = (batch.output_dir / 'product-report-1' / 'data' / 'runs' /
                    by_id['product-report'].run_id / 'workspace' / 'purchase-list.json')
    assert json.loads(product_path.read_text(encoding='utf-8'))['items'][0]['estimated_total'] == '40.00'


def test_runner_rejects_factory_that_changes_frozen_settings(tmp_path):
    from agent_harness.engine.runtime import Harness
    from agent_harness.evals.runner import run_dataset

    data = dataset(tmp_path, [case()])

    def factory(config):
        altered = config.model_copy(deep=True)
        altered.checkpoint = 'postgres'
        return Harness(altered)

    batch = run_dataset(data, factory, tmp_path / 'output', settings=settings(tmp_path / 'base'))
    assert batch.trials[0].status == 'setup_error'
    assert batch.trials[0].setup_error_type == 'ValueError'


def test_optional_judge_is_reported_without_changing_run_result(tmp_path):
    import json
    from agent_harness.engine.runtime import Harness
    from agent_harness.evals.runner import run_dataset

    data = dataset(tmp_path, [case()])

    def factory(config):
        model = ScriptModel(responses=[action('write_text', {'path': 'report.txt', 'content': 'yes'}, 'one'),
                                       AIMessage(content='Done')])
        return Harness(config, lambda: model)

    batch = run_dataset(data, factory, tmp_path / 'output', settings=settings(tmp_path / 'base'),
                        judge_model=lambda _: {'criterion': 'completeness', 'score': 2, 'passed': False,
                                               'rationale': 'advisory', 'supporting_evidence_ids': [],
                                               'uncertainty': 'high'},
                        judge_rubric={'id': 'grounded-task-v1', 'criteria': ['completeness']})
    report = json.loads((tmp_path / 'output' / 'report.json').read_text(encoding='utf-8'))
    assert batch.trials[0].status == 'succeeded'
    assert report['judge']['scores'][0]['score'] == 2
    assert report['judge']['calibration']['status'] == 'uncalibrated'


def test_pre_execution_error_is_setup_error_even_with_created_run(tmp_path):
    from agent_harness.engine.runtime import Harness
    from agent_harness.evals.runner import run_dataset

    class BrokenBeforeService(Harness):
        def execute(self, run_id, **kwargs):
            raise RuntimeError('startup unavailable')

    data = dataset(tmp_path, [case()])
    batch = run_dataset(data, lambda config: BrokenBeforeService(config), tmp_path / 'output',
                        settings=settings(tmp_path / 'base'))
    assert batch.trials[0].run_id
    assert batch.trials[0].status == 'setup_error'


def test_eval_records_actual_source_and_runtime_fingerprints(tmp_path):
    from agent_harness.evals.runner import run_dataset
    from agent_harness.evals.version import source_fingerprint
    from agent_harness.evals.fixtures import fixture_model
    from agent_harness.evals.contracts import load_dataset
    from agent_harness.engine.runtime import Harness
    import json
    definition=load_dataset(fixture_dataset(tmp_path / 'all.jsonl')).cases[0]
    path=tmp_path/"one.jsonl"
    path.write_text(definition.model_dump_json(by_alias=True)+"\n",encoding="utf-8")
    batch=run_dataset(load_dataset(path),lambda cfg:Harness(cfg,lambda:fixture_model(definition)),tmp_path/"out",settings=settings(tmp_path/"base"))
    assert batch.manifest.source_fingerprint==source_fingerprint()
    assert len(batch.manifest.runtime_fingerprint)==64
    assert isinstance(batch.manifest.working_tree_dirty,bool)
