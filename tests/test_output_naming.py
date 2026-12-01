import pytest
from agent_harness.conversations.service import build_model_requirements_provider


@pytest.mark.anyio
async def test_chinese_task_repairs_generated_english_name_before_freezing():
    calls=[]
    class Model:
        def with_structured_output(self,*args,**kwargs):return self
        async def ainvoke(self,messages):
            calls.append(list(messages))
            name='meeting_agenda_and_action_list.docx' if len(calls)==1 else '五人例会议程与行动清单.docx'
            return {'parsed':{'outputs':[{'path':name}]}}
    plan=await build_model_requirements_provider(Model())({'requirements':{
        'objective':'帮我准备下次五人例会的议程和行动清单，负责人开会再定。'}})
    assert len(calls)==2
    assert plan.outputs[0].path=='五人例会议程与行动清单.docx'
    assert '中文' in calls[1][-1].content


@pytest.mark.anyio
@pytest.mark.parametrize('objective,path,outputs',[
    ('生成一份会议安排','会议安排.docx',[]),
    ('生成API接口说明','API接口说明.md',[]),
    ('文件名请用英文，整理五人例会议程','meeting_agenda.docx',[]),
    ('请整理会议安排，保存为 meeting_agenda.docx','meeting_agenda.docx',[]),
    ('更新会议安排，名称保持原样','meeting_agenda.docx',[{'path':'meeting_agenda.docx'}]),
    ('Prepare an agenda for five people.','meeting_agenda.docx',[]),
    ('Prepare a report about 成都.','chengdu_report.docx',[]),
])
async def test_naming_preserves_explicit_existing_and_english_paths(objective,path,outputs):
    calls=[]
    class Model:
        def with_structured_output(self,*args,**kwargs):return self
        async def ainvoke(self,messages):
            calls.append(messages)
            return {'parsed':{'outputs':[{'path':path}]}}
    plan=await build_model_requirements_provider(Model())({'requirements':{'objective':objective,'outputs':outputs}})
    assert plan.outputs[0].path==path
    assert len(calls)==1


@pytest.mark.anyio
async def test_chinese_directory_does_not_hide_english_document_title_and_repair_is_bounded():
    calls=[]
    class Model:
        def with_structured_output(self,*args,**kwargs):return self
        async def ainvoke(self,messages):
            calls.append(messages)
            return {'parsed':{'outputs':[{'path':'会议资料/meeting_agenda.docx'}]}}
    with pytest.raises(ValueError,match='中文'):
        await build_model_requirements_provider(Model())({'requirements':{'objective':'整理五人例会安排'}})
    assert len(calls)==2
