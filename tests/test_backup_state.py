"""Offline backup integrity and non-destructive restoration guards."""
import json
import pytest
from scripts.backup_state import snapshot_runtime,restore_runtime

def test_snapshot_and_restore_preserve_all_state_bytes(tmp_path):
    source=tmp_path/'source';source.mkdir();(source/'ledger.sqlite').write_bytes(b'ledger fixture')
    (source/'runs').mkdir();(source/'runs/result.txt').write_text('accepted')
    backup=tmp_path/'backup';target=tmp_path/'restore'
    snapshot_runtime(source,backup);restore_runtime(backup,target)
    assert (target/'ledger.sqlite').read_bytes()==b'ledger fixture'
    assert (target/'runs/result.txt').read_text()=='accepted'

def test_tampered_backup_is_rejected_before_creating_restore_root(tmp_path):
    source=tmp_path/'source';source.mkdir();(source/'data').write_text('original')
    backup=tmp_path/'backup';snapshot_runtime(source,backup)
    (backup/'runtime/data').write_text('tampered');target=tmp_path/'restore'
    with pytest.raises(ValueError):restore_runtime(backup,target)
    assert not target.exists()

def test_existing_restore_target_and_nested_backup_are_rejected(tmp_path):
    source=tmp_path/'source';source.mkdir();(source/'data').write_text('original')
    with pytest.raises(ValueError):snapshot_runtime(source,source/'nested')
    backup=tmp_path/'backup';snapshot_runtime(source,backup)
    with pytest.raises(ValueError):restore_runtime(backup,source)
    assert (source/'data').read_text()=='original'

def test_manifest_traversal_cannot_read_outside_backup(tmp_path):
    source=tmp_path/'source';source.mkdir();(source/'data').write_text('original')
    backup=tmp_path/'backup';snapshot_runtime(source,backup)
    p=backup/'manifest.json';d=json.loads(p.read_text());d['files'][0]['path']='../../private.txt';p.write_text(json.dumps(d))
    with pytest.raises(ValueError):restore_runtime(backup,tmp_path/'restore')


def directory_link(target,link):
    import os,subprocess
    if os.name=='nt':
        result=subprocess.run(['cmd','/c','mklink','/J',str(link),str(target)],capture_output=True)
        assert result.returncode==0,result.stderr
    else:link.symlink_to(target,target_is_directory=True)

@pytest.mark.parametrize('root_link',[False,True])
def test_snapshot_rejects_junction_or_symlink_roots_and_descendants(tmp_path,root_link):
    foreign=tmp_path/'foreign';foreign.mkdir();(foreign/'data').write_text('foreign data')
    source=tmp_path/'source'
    if root_link:directory_link(foreign,source)
    else:
        source.mkdir();directory_link(foreign,source/'linked')
    output=tmp_path/'backup'
    with pytest.raises(ValueError):snapshot_runtime(source,output)
    assert not output.exists()

def test_restore_rejects_linked_runtime_root_even_with_matching_hashes(tmp_path):
    source=tmp_path/'source';source.mkdir();(source/'data').write_text('original')
    backup=tmp_path/'backup';snapshot_runtime(source,backup)
    (backup/'runtime').rename(backup/'original-runtime')
    foreign=tmp_path/'foreign';foreign.mkdir();(foreign/'data').write_text('original')
    directory_link(foreign,backup/'runtime')
    with pytest.raises(ValueError):restore_runtime(backup,tmp_path/'restored')
    assert not (tmp_path/'restored').exists()
