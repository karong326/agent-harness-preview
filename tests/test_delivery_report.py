from agent_harness.delivery.reports import artifact_report
from agent_harness.tasks.contracts import Task,Check
from agent_harness.artifacts.workspace import Workspace

def test_fallback_preview_bounds_long_flattened_word_tables(tmp_path):
    from agent_harness.artifacts.document_tools import write_document
    w=Workspace(tmp_path)
    write_document(w,'plan.docx','# 活动安排\n项目 | 内容\n'+'流程 | 上午讨论，日期待定。\n'*80)
    report=artifact_report(Task(user_id='u',objective='安排活动',checks=[Check(kind='exists',path='plan.docx')]),w)
    assert len(report['summary'])<220
    assert '预览' in report['summary'] and '|' not in report['summary']


def test_fallback_preview_does_not_dump_markdown_table_markup(tmp_path):
    w=Workspace(tmp_path);w.write('budget.md','# 培训\n预算900元。\n\n| 项目 | 金额 |\n| --- | --- |\n| 午餐 | 350 |')
    t=Task(user_id='u',objective='安排培训',checks=[Check(kind='exists',path='budget.md')])
    summary=artifact_report(t,w)['summary']
    assert '900元' in summary and '午餐' in summary
    assert '| ---' not in summary and '| 项目' not in summary and '# 培训' not in summary


def test_fallback_report_describes_actual_content_without_calling_another_model(tmp_path):
    workspace=Workspace(tmp_path);workspace.write('agenda.md','# 团队复盘\n总时长45分钟。负责人待会上确认。')
    task=Task(user_id='u',objective='Prepare agenda',checks=[Check(kind='exists',path='agenda.md')])
    report=artifact_report(task,workspace)
    assert '45分钟' in report['summary'] and '待会上确认' in report['summary']
    assert 'agenda.md' in report['summary']
    assert '内容复核已通过' not in report['summary']


def test_unreadable_document_is_reported_as_a_limit_not_an_invented_summary(tmp_path,monkeypatch):
    monkeypatch.setenv('HARNESS_MINERU_TOKEN','')
    workspace=Workspace(tmp_path);workspace.write_bytes('bad.docx',b'not-a-document')
    task=Task(user_id='u',objective='Report',checks=[Check(kind='exists',path='bad.docx')])
    report=artifact_report(task,workspace)
    assert report['limitations'] and '未能加载' in report['limitations'][0]
