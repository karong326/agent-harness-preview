import pytest
from agent_harness.tooling.builtin import build_tools
from agent_harness.artifacts.workspace import Workspace
from test_harness import settings


def editor(tmp_path):
    area = Workspace(tmp_path/'workspace')
    tools = build_tools(settings(tmp_path), area, None, 'u', 'r')
    return area, next(t for t in tools if t.name == 'replace_text')


def test_exact_small_edit_preserves_surrounding_content_and_receipt(tmp_path):
    area, tool = editor(tmp_path)
    original = '标题\n' + '不应改变。\n' * 5000 + '预算：20万元\n结尾\n'
    area.write('报告.md', original)
    receipt = tool.invoke({'path':'报告.md','old_text':'预算：20万元','new_text':'预算：两年20万元'})
    assert area.path('报告.md').read_text(encoding='utf-8') == original.replace('预算：20万元','预算：两年20万元')
    assert receipt['replacements'] == 1 and receipt['before_sha256'] != receipt['sha256']
    assert tool.metadata['mutating'] is True


@pytest.mark.parametrize('old', ['', '不存在', '重复'])
def test_missing_empty_or_ambiguous_match_leaves_file_unchanged(tmp_path, old):
    area, tool = editor(tmp_path)
    area.write('报告.md', '重复\n重复\n')
    before = area.path('报告.md').read_bytes()
    with pytest.raises(ValueError):
        tool.invoke({'path':'报告.md','old_text':old,'new_text':'新值'})
    assert area.path('报告.md').read_bytes() == before


def test_invalid_table_edit_and_native_binary_are_rejected(tmp_path):
    area, tool = editor(tmp_path)
    area.write('费用.csv','项目,金额\n会议室,0\n')
    with pytest.raises(ValueError):
        tool.invoke({'path':'费用.csv','old_text':'会议室,0','new_text':'会议室,0,多余列'})
    assert area.path('费用.csv').read_text(encoding='utf-8').endswith('会议室,0\n')
    area.path('文件.docx').write_bytes(b'binary')
    with pytest.raises(ValueError):
        tool.invoke({'path':'文件.docx','old_text':'binary','new_text':'text'})


def test_preserved_file_policy_cannot_be_bypassed(tmp_path):
    from agent_harness.tasks.work_contract import install_file_policy
    area, tool = editor(tmp_path)
    area.write('旧稿.md','不能修改')
    install_file_policy(area, {'files':{'旧稿.md':{'mode':'preserve'}}})
    with pytest.raises(PermissionError):
        tool.invoke({'path':'旧稿.md','old_text':'不能','new_text':'可以'})
    assert area.path('旧稿.md').read_text(encoding='utf-8') == '不能修改'
