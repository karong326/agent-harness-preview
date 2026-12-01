from pathlib import Path
import pytest
from agent_harness.extensions.skill_management import SkillManager,personal_library
from agent_harness.extensions.skills import snapshot_skills


def package(root,body):
    root.mkdir(parents=True,exist_ok=True)
    (root/'SKILL.md').write_text('---\nname: test-review\ndescription: Review factual documents\n---\n'+body,encoding='utf-8')
    (root/'validate.py').write_text('raise RuntimeError("must not execute")',encoding='utf-8')
    return root


def test_stage_activate_update_and_rollback_preserve_existing_run_snapshot(tmp_path):
    manager=SkillManager(tmp_path/'user',tmp_path/'candidates')
    first=manager.stage(package(tmp_path/'v1','Read sources.'))
    assert not manager.inventory()
    manager.activate(first['candidate_id'])
    snapshot_skills(tmp_path/'user',tmp_path/'frozen')
    second=manager.stage(package(tmp_path/'v2','Read sources and reconcile amounts.'))
    manager.activate(second['candidate_id'])
    assert 'reconcile' in (tmp_path/'user/test-review/SKILL.md').read_text()
    assert 'reconcile' not in (tmp_path/'frozen/test-review/SKILL.md').read_text()
    manager.rollback('test-review',first['sha256'])
    assert 'reconcile' not in (tmp_path/'user/test-review/SKILL.md').read_text()
    manager.deactivate('test-review')
    assert not manager.inventory()
    assert manager.versions('test-review')


def test_skill_management_is_account_scoped_and_rejects_path_injection(tmp_path):
    assert personal_library(tmp_path,'user-one')!=personal_library(tmp_path,'user-two')
    manager=SkillManager(tmp_path/'user',tmp_path/'candidates')
    with pytest.raises(ValueError):manager.activate('../escape')
    with pytest.raises(ValueError):manager.rollback('../escape','a'*64)


def test_remote_update_discovery_returns_a_real_full_commit_and_rejects_untrusted_host():
    from agent_harness.extensions.skill_management import latest_skill_commit
    result=latest_skill_commit('owner/repo','skills/review',fetch=lambda url:b'[{"sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}]')
    assert result['revision']=='a'*40 and result['subdirectory']=='skills/review'
    with pytest.raises(ValueError):latest_skill_commit('https://evil.invalid','x',fetch=lambda url:pytest.fail('must not fetch'))


def test_rollback_rejects_an_archive_changed_after_versioning(tmp_path):
    manager=SkillManager(tmp_path/'user',tmp_path/'candidates')
    first=manager.stage(package(tmp_path/'v1','First version.'));manager.activate(first['candidate_id'])
    second=manager.stage(package(tmp_path/'v2','Second version.'));manager.activate(second['candidate_id'])
    archived=tmp_path/'user/.history/test-review'/first['sha256']/'SKILL.md'
    archived.write_text(archived.read_text()+'tampered')
    with pytest.raises(ValueError,match='changed|版本'):
        manager.rollback('test-review',first['sha256'])
    assert 'Second version.' in (tmp_path/'user/test-review/SKILL.md').read_text()
