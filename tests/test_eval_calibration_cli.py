import json

import pytest


def test_label_loader_rejects_duplicate_case_criterion(tmp_path):
    from evals.calibration.score_labels import load_labels

    row = {'case_id': 'exact-note', 'trial_index': 1, 'criterion': 'completeness',
           'score': 4, 'annotator': 'reviewer-1'}
    path = tmp_path / 'labels.jsonl'
    path.write_text(json.dumps(row) + '\n' + json.dumps(row) + '\n', encoding='utf-8')
    with pytest.raises(ValueError, match='标注重复'):
        load_labels(path)


def test_calibration_report_keeps_judge_advisory_without_labels(tmp_path):
    from evals.calibration.score_labels import calibrate_saved_report

    source = tmp_path / 'report.json'
    source.write_text(json.dumps({'judge': {
        'rubric_id': 'grounded-task-v1',
        'scores': [{'case_id': 'exact-note', 'trial_index': 1, 'status': 'scored',
                    'criterion': 'completeness', 'score': 4, 'passed': True,
                    'rationale': 'complete', 'supporting_evidence_ids': [],
                    'uncertainty': 'low', 'rubric_id': 'grounded-task-v1'}],
    }}), encoding='utf-8')
    labels = tmp_path / 'labels.jsonl'
    labels.write_text('', encoding='utf-8')
    result = calibrate_saved_report(source, labels)
    assert result['status'] == 'uncalibrated'
    assert result['n'] == 0
    assert result['release_gate_eligible'] is False
