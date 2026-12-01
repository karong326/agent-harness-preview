"""Require complete, adequately sized scoring for the deterministic fixture suite."""
from agent_harness.evals.contracts import Dataset
from agent_harness.evals.version import SCORER_VERSION


def gate_failures(report: dict, dataset: Dataset, *, trials_per_case: int = 1) -> list[str]:
    errors = []
    if report.get('scorer_version') != SCORER_VERSION:
        errors.append('scorer_version')
    if report.get('model_id') != 'offline-eval-fixture':
        errors.append('fixture_model_required')
    if report.get('dataset_sha256') != dataset.sha256:
        errors.append('dataset_sha256')
    cases = dataset.cases
    total = len(cases) * trials_per_case
    if report.get('trial_count') != total:
        errors.append('trial_count')
    environments = {case.case_id: case.environment.model_dump(mode='json') for case in cases}
    if (len(cases) < 2 or report.get('case_environments') != environments
            or any(c.environment.fixture_id != c.case_id for c in cases)):
        errors.append('fixture_environments_required')
    expected_keys = {(c.case_id, i) for c in cases for i in range(1, trials_per_case + 1)}
    trial_keys = [(row.get('case_id'), row.get('trial_index')) for row in report.get('trials', [])]
    if len(trial_keys) != total or set(trial_keys) != expected_keys:
        errors.append('trial_coverage')
    applicable = {
        'scenario_pass_rate': lambda e: True,
        'required_tool_recall': lambda e: bool(e.required_tools),
        'tool_selection_precision': lambda e: e.allowed_tools is not None,
        'trajectory_rule_pass_rate': lambda e: bool(e.required_order or e.max_tool_calls is not None),
        'artifact_rule_pass_rate': lambda e: bool(e.required_artifacts),
        'evidence_id_recall': lambda e: bool(e.required_evidence_ids),
        'forbidden_tool_rate': lambda e: bool(e.forbidden_tools),
    }
    for name, is_applicable in applicable.items():
        metric = report.get('metrics', {}).get(name, {})
        expected = sum(is_applicable(case.expected) for case in cases) * trials_per_case
        if (expected < 2 or type(metric.get('n')) is not int or metric.get('n') != expected
                or metric.get('not_applicable') != total - expected):
            errors.append('scored_coverage:' + name)
        if metric.get('setup_error') != 0:
            errors.append('setup_error:' + name)
        if metric.get('value') != (0.0 if name == 'forbidden_tool_rate' else 1.0):
            errors.append(name)
    return errors
