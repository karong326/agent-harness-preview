from agent_harness.evals.contracts import EvalCase
from agent_harness.evals.runner import TrialSnapshot
from test_eval_contracts import case


def test_judge_is_independent_and_schema_failures_are_unscored():
    from agent_harness.evals.judge import judge_trial

    definition = EvalCase.model_validate(case())
    trial = TrialSnapshot('file-one', 1, 'run-one', 'failed_acceptance', (),
                          ({'path': 'report.txt', 'sha256': 'abc'},), 2.0,
                          judge_material={'objective': 'Write report',
                                          'artifact_excerpts': [{'path': 'report.txt', 'excerpt': 'Fact'}],
                                          'evidence_excerpts': [{'event_id': 1, 'excerpt': 'Fact'}],
                                          'checks': []})
    seen = []

    def model(payload):
        seen.append(payload)
        return {'criterion': 'grounding', 'score': 3, 'passed': True, 'rationale': 'fixture evidence',
                'supporting_evidence_ids': [], 'uncertainty': 'low'}

    score = judge_trial(definition, trial, {'id': 'grounded-task-v1'}, model)
    assert score.status == 'scored' and score.score == 3
    assert trial.status == 'failed_acceptance'
    assert 'model_id' not in seen[0]
    assert judge_trial(definition, trial, {'id': 'grounded-task-v1'}, lambda _: {'score': 99}).status == 'unscored'
    no_material = TrialSnapshot('file-one', 1, 'run-two', 'succeeded', (), (), 1.0)
    assert judge_trial(definition, no_material, {'id': 'grounded-task-v1'}, model).status == 'unscored'


def test_calibration_needs_real_labels_and_reports_disagreement():
    from agent_harness.evals.judge import JudgeScore, calibrate_judge

    scores = [JudgeScore('a', 1, 'scored', 'grounding', 3, True, 'ok', (), 'low', 'v1'),
              JudgeScore('b', 1, 'scored', 'grounding', 1, False, 'weak', (), 'high', 'v1')]
    no_labels = calibrate_judge(scores, [])
    assert no_labels.status == 'uncalibrated'
    labeled = calibrate_judge(scores, [{'case_id': 'a', 'trial_index': 1, 'criterion': 'grounding',
                                         'score': 3, 'annotator': 'human-1'},
                                        {'case_id': 'b', 'trial_index': 1, 'criterion': 'grounding',
                                         'score': 2, 'annotator': 'human-1'}])
    assert labeled.n == 2 and labeled.exact_agreement == .5
    assert len(labeled.disagreements) == 1
