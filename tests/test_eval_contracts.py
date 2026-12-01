import json

import pytest


def case(case_id='file-one', **overrides):
    data = {
        'case_id': case_id,
        'category': 'file',
        'task': {'user_id': 'eval', 'objective': 'Write a report',
                 'checks': [{'kind': 'exists', 'path': 'report.txt'}]},
        'expected': {'required_tools': ['write_text'], 'allowed_tools': ['write_text'],
                     'required_artifacts': ['report.txt']},
        'environment': {'mode': 'fixture'},
    }
    data.update(overrides)
    return data


def test_dataset_hash_and_strict_case_contract(tmp_path):
    from agent_harness.evals.contracts import load_dataset

    path = tmp_path / 'cases.jsonl'
    path.write_text(json.dumps(case()) + '\n', encoding='utf-8')
    dataset = load_dataset(path)
    assert len(dataset.cases) == 1
    assert len(dataset.sha256) == 64
    assert dataset.cases[0].expected.required_artifacts == ['report.txt']


@pytest.mark.parametrize('invalid', [
    {'unexpected': 'value'},
    {'expected': {'required_tools': ['write_text'], 'forbidden_tools': ['write_text']}},
    {'expected': {'required_artifacts': ['../escape.txt']}},
    {'expected': {'required_artifacts': ['.']}},
    {'expected': {'required_order': [['read_text', 'write_text'], ['write_text', 'read_text']]}},
    {'environment': {'mode': 'production'}},
    {'task': {'user_id': 'eval', 'objective': 'Write', 'checks': [{'kind': 'exists', 'path': 'x'}],
              'secret': 'bad'}},
])
def test_rejects_unsafe_or_unknown_case_fields(tmp_path, invalid):
    from agent_harness.evals.contracts import load_dataset

    path = tmp_path / 'cases.jsonl'
    path.write_text(json.dumps(case(**invalid)) + '\n', encoding='utf-8')
    with pytest.raises(ValueError):
        load_dataset(path)


def test_duplicate_case_ids_fail(tmp_path):
    from agent_harness.evals.contracts import load_dataset

    path = tmp_path / 'cases.jsonl'
    path.write_text('\n'.join([json.dumps(case()), json.dumps(case())]), encoding='utf-8')
    with pytest.raises(ValueError, match='用例 ID 重复'):
        load_dataset(path)
