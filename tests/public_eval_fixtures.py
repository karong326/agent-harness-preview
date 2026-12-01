"""Generate deterministic tool and task inputs only for automated tests."""
from pathlib import Path
import argparse
import json


def row(name, objective, checks, *, inputs=None, category='artifact', mode='fixture',
        simulated=False, approval=None, recovery=None, **rules):
    task = {'user_id': 'eval', 'objective': objective, 'checks': checks}
    if inputs is not None:
        task['inputs'] = inputs
    environment = {'mode': mode}
    if not simulated:
        environment['fixture_id'] = name
    if approval:
        environment.update(approval_decision=approval[0], approval_tool=approval[1])
    if recovery:
        environment['recovery_decision'] = recovery
    return {'case_id': name, 'category': category, 'task': task, 'expected': rules,
            'environment': environment}


def check(path, expected=None):
    return {'kind': 'contains', 'path': path, 'expected': expected} if expected else {
        'kind': 'exists', 'path': path}


def write_cases(path, cases):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8', newline='\n') as output:
        for case in cases:
            output.write(json.dumps(case, ensure_ascii=False) + '\n')
    return path


def fixture_dataset(path):
    cases = [
        row('file-write', 'Write a note.', [check('report.txt')],
            required_tools=['write_text'], allowed_tools=['write_text'],
            required_artifacts=['report.txt'], max_tool_calls=3),
        row('repair-content', 'Write and verify the result.', [check('answer.txt', 'accepted')],
            required_tools=['write_text'], allowed_tools=['write_text'],
            required_artifacts=['answer.txt']),
        row('approval-reject', 'Request a protected write.', [check('rejected.txt')],
            mode='simulated', approval=('reject', 'write_text'),
            expected_status='failed', forbidden_artifacts=['rejected.txt'],
            forbidden_tools=['execute_command'], max_tool_calls=1),
        row('mcp-echo', 'Record the response of the local echo fixture.', [check('mcp.txt', 'protocol-ok')],
            required_tools=['echo', 'write_text'], allowed_tools=['echo','write_text'],
            required_order=[['echo', 'write_text']], required_artifacts=['mcp.txt']),
        row('uncertain-write', 'Recover a local write after confirmation.', [check('recovered.txt', 'recovered')],
            mode='simulated', recovery='retry', required_tools=['write_text'], allowed_tools=['write_text'],
            required_artifacts=['recovered.txt']),
        row('product-report', 'Use recorded product evidence to write a research-only purchase report.', [{'kind':'recorded_artifact','path':'purchase-list.json'}],
            inputs={'candidate-links.json':'{"urls":["https://fixture.invalid/product"]}'},
            mode='simulated', approval=('approve','write_purchase_report'),
            required_tools=['write_todos', 'web_open', 'write_purchase_report'],
            allowed_tools=['web_open', 'write_purchase_report', 'write_todos'],
            required_order=[['write_todos', 'web_open'], ['web_open', 'write_purchase_report']],
            required_artifacts=['purchase-list.json','purchase-report.md','purchase-report.html'],max_tool_calls=3),
    ]
    for name, tool, target, source, expected in (
        ('read-before-write','read_text','summary.txt','seed.txt',None),
        ('inspect-files','list_files','inventory.txt','one.txt',None),
        ('input-grounding','read_text','facts-summary.txt','facts.txt','42'),
    ):
        cases.append(row(name, 'Read the input or inspect the workspace, then write the checked file.',
            [check(target, expected)], inputs={source: 'Synthetic value: 42'},
            required_tools=[tool,'write_text'], allowed_tools=[tool,'write_text','write_todos'],
            required_order=[[tool,'write_text']], required_artifacts=[target]))
    for name, target, expected, evidence in (
        ('web-blocked', 'blocked.txt', 'blocked', 'fixture-blocked-1'),
        ('web-valid', 'detail.txt', '16 GB', 'fixture-detail-1'),
    ):
        cases.append(row(name, 'Write an observation from the injected web fixture.', [check(target, expected)],
            required_tools=['web_open','write_text'], allowed_tools=['web_open','write_text'],
            required_order=[['web_open','write_text']], required_artifacts=[target], required_evidence_ids=[evidence]))
    return write_cases(path, cases)


def pilot_dataset(path, *, grounded=False):
    cases = []
    names = ['correct-stale-report', *[f'input-{i}' for i in range(4)]] if grounded else [
        'exact-note', 'decision-note', 'boundary-note', *[f'note-{i}' for i in range(7)]]
    for i, name in enumerate(names):
        rules = {'required_tools': ['read_text','write_text'],
                 'allowed_tools': ['read_text','write_text','write_todos'],
                 'required_order': [['read_text','write_text']]} if grounded else {}
        checks = (
            [{'kind': 'json_schema', 'path': 'report.json', 'schema': {'type': 'object'}}]
            if grounded else [check('note.txt', 'READY FOR REVIEW')]
        )
        inputs = {'report.json': '{"status":"stale"}'} if grounded else None
        cases.append(row(name, 'Create a checked synthetic report.', checks, inputs=inputs,
                         mode='simulated', simulated=True, category=f'fixture-{i % 4}', **rules))
        cases[-1]['rubric_id'] = 'grounded-task-v1'
    return write_cases(path, cases)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    fixture_dataset(parser.parse_args().output)
