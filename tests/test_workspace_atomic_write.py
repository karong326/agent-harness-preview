import pytest
from agent_harness.artifacts.workspace import Workspace


@pytest.mark.parametrize('winerror',[5,32,33])
def test_transient_windows_sharing_violation_retries_atomic_replace(tmp_path, monkeypatch,winerror):
    import agent_harness.artifacts.workspace as module
    original = module.os.replace
    attempts = []
    def replace(source, target):
        attempts.append(source)
        if len(attempts) == 1:
            error = PermissionError('temporarily locked')
            error.winerror = winerror
            raise error
        original(source, target)
    monkeypatch.setattr(module.os, 'replace', replace)
    result = Workspace(tmp_path).write('result.txt', 'complete')
    assert len(attempts) == 2
    assert result['bytes'] == 8
    assert (tmp_path / 'result.txt').read_text() == 'complete'
    assert not list(tmp_path.glob('.harness-*'))


def test_non_sharing_error_is_not_retried_or_replaced_by_cleanup(tmp_path, monkeypatch):
    import agent_harness.artifacts.workspace as module
    attempts = []
    def denied(*args):
        attempts.append(args)
        raise PermissionError('original denial')
    monkeypatch.setattr(module.os, 'replace', denied)
    with pytest.raises(PermissionError, match='original denial'):
        Workspace(tmp_path).write('result.txt', 'incomplete')
    assert len(attempts) == 1
    assert not (tmp_path / 'result.txt').exists()


def test_persistent_windows_access_denial_still_fails_and_preserves_existing_file(tmp_path,monkeypatch):
    import agent_harness.artifacts.workspace as module
    target=tmp_path/'result.txt';target.write_text('original')
    attempts=[]
    def denied(*args):
        attempts.append(args)
        error=PermissionError('persistent denial');error.winerror=5
        raise error
    monkeypatch.setattr(module.os,'replace',denied)
    monkeypatch.setattr(module.time,'sleep',lambda delay:None)
    with pytest.raises(PermissionError,match='persistent denial'):
        Workspace(tmp_path).write('result.txt','new')
    assert len(attempts)==5 and target.read_text()=='original'


def test_legitimate_hidden_delivery_is_preserved_and_temporary_names_reserved(tmp_path):
    workspace = Workspace(tmp_path)
    workspace.write('.harness-report.csv', 'id\n1')
    assert workspace.manifest()[0]['path'] == '.harness-report.csv'
    with pytest.raises(ValueError, match='保留'):
        workspace.write('.harness-tmp-reserved', 'no')
