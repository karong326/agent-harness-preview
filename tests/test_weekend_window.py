from agent_harness.artifacts.workspace import Workspace
from agent_harness.tasks.contracts import Task,Check


def test_relative_weekend_is_bound_once_then_only_explicit_date_change_replaces_it():
    from agent_harness.tasks.calendar_context import update_weekend_window
    root='下个周末带爸妈去成都，两天，帮我安排行程。'
    first=update_weekend_window({},root,'2026-10-26',1)
    assert (first['start'],first['end'])==('2026-10-31','2026-11-01')
    previous={'calendar_window':first,'request_history':[{'text':root,'revision':1}]}
    assert update_weekend_window(previous,'第一天下午才到，重新排一下','2026-10-28',2)==first
    updated=update_weekend_window(previous,'不是下周末，是再下一个周末','2026-10-26',3)
    assert (updated['start'],updated['end'])==('2026-11-07','2026-11-08')
    assert updated['assumption'] and updated['quote']=='不是下周末，是再下一个周末'


def test_non_trip_deadline_and_unrecognized_explicit_replacement_are_not_forced():
    from agent_harness.tasks.calendar_context import update_weekend_window
    assert update_weekend_window({},'下个周末完成两天的项目重建','2026-10-26',1) is None
    first=update_weekend_window({},'下个周末去旅游两天','2026-10-26',1)
    previous={'calendar_window':first,'request_history':[{'text':'下个周末去旅游两天'}]}
    assert update_weekend_window(previous,'日期改成11月21日和22日','2026-10-26',2) is None


def test_calendar_checks_trip_heading_not_source_query_date_and_preserved_drafts(tmp_path):
    from agent_harness.tasks.calendar_context import weekend_findings
    area=Workspace(tmp_path/'workspace');area.write('行程.md','活动日期：2026年11月7日—11月8日\n来源查询日期：2026年10月26日')
    task=Task(user_id='u',objective='两天出行',checks=[Check(kind='exists',path='行程.md')],
      work_contract={'calendar_window':{'start':'2026-10-31','end':'2026-11-01','quote':'下个周末','assumption':True},
        'files':{'行程.md':{'mode':'modify'}}})
    assert not weekend_findings(task,area)[0].passed
    area.write('行程.md','活动日期：2026年10月31日—11月1日\n来源查询日期：2026年10月26日')
    assert weekend_findings(task,area)[0].passed
    task.work_contract['files']['行程.md']['mode']='preserve'
    assert weekend_findings(task,area)==[]


def test_contract_merge_persists_date_interpretation_across_revision():
    from agent_harness.tasks.work_contract import merge_contract
    root='下个周末去成都玩两天，帮我安排行程。'
    proposal=lambda text:{'requirements':[{'topic':'行程','quote':text}]}
    first=merge_contract({},root,proposal(root),[],request_date='2026-10-27')
    second=merge_contract(first,'第一天下午才到',proposal('第一天下午才到'),[],request_date='2026-10-28')
    assert first['calendar_window']==second['calendar_window']
    final=merge_contract(second,'不是下周末，是再下一个周末',proposal('不是下周末，是再下一个周末'),[],request_date='2026-10-27')
    assert final['calendar_window']['start']=='2026-11-07'


def test_markdown_decorations_do_not_hide_an_explicit_trip_date(tmp_path):
    from agent_harness.tasks.calendar_context import weekend_findings
    area=Workspace(tmp_path/'workspace')
    area.write('行程.md','> 📅 **出行日期：** 2026年11月14日—11月15日\n> 核验日期：2026年10月27日')
    task=Task(user_id='u',objective='两天出行',checks=[Check(kind='exists',path='行程.md')],
      work_contract={'calendar_window':{'start':'2026-11-07','end':'2026-11-08','quote':'再下一个周末'}})
    assert weekend_findings(task,area) and not weekend_findings(task,area)[0].passed


def test_day_heading_cannot_disagree_with_the_trip_header(tmp_path):
    from agent_harness.tasks.calendar_context import weekend_findings
    area=Workspace(tmp_path/'workspace')
    area.write('行程.md','> 📅 出行日期：2026年11月7日—11月8日\n## 🗓️ 第一天｜11月14日（周六）')
    task=Task(user_id='u',objective='两天出行',checks=[Check(kind='exists',path='行程.md')],
      work_contract={'calendar_window':{'start':'2026-11-07','end':'2026-11-08','quote':'再下一个周末'}})
    assert not weekend_findings(task,area)[0].passed
