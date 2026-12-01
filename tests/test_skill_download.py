import io
import zipfile
from pathlib import Path

import pytest

from agent_harness.extensions.skills import download_github_skill, snapshot_skills

REV='a'*40

def archive(files):
    data=io.BytesIO()
    with zipfile.ZipFile(data,'w') as z:
        for name,body in files.items(): z.writestr('repo-'+REV+'/'+name,body)
    return data.getvalue()

def test_download_fixed_subdirectory_and_keep_task_snapshot(tmp_path):
    data=archive({'skills/review/SKILL.md':'---\nname: downloaded-review\ndescription: Check sources\n---\nRead evidence.\n',
                  'skills/other/SKILL.md':'not selected'})
    result=download_github_skill('owner/repo','skills/review',REV,tmp_path/'skills',fetch=lambda url:data)
    assert result['source']['revision']==REV
    assert (tmp_path/'skills/downloaded-review/SOURCE.json').is_file()
    snapshot_skills(tmp_path/'skills',tmp_path/'run-skills')
    (tmp_path/'skills/downloaded-review/SKILL.md').write_text('changed')
    assert 'Read evidence.' in (tmp_path/'run-skills/downloaded-review/SKILL.md').read_text()
    assert not (tmp_path/'skills/other').exists()

@pytest.mark.parametrize('repo,path,revision',[
    ('https://evil.invalid/repo','skills/review',REV),('owner/repo','../skills',REV),
    ('owner/repo','skills/review','main'),('owner/repo','/absolute',REV)])
def test_download_rejects_ambiguous_or_unsafe_source(tmp_path,repo,path,revision):
    with pytest.raises(ValueError):
        download_github_skill(repo,path,revision,tmp_path,fetch=lambda url:pytest.fail('invalid source must not download'))

def test_download_rejects_unsafe_archive_and_oversized_content(tmp_path):
    data=archive({'skills/review/../escape.txt':'bad'})
    with pytest.raises(ValueError):
        download_github_skill('owner/repo','skills/review',REV,tmp_path,fetch=lambda url:data)
    data=archive({'skills/review/SKILL.md':'x'*8_000_001})
    with pytest.raises(ValueError,match='8 MB'):
        download_github_skill('owner/repo','skills/review',REV,tmp_path,fetch=lambda url:data)
