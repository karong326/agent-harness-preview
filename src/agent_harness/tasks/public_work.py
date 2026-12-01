'明确的公开进展说明引用已持久化的计划，不代表验证。'
from typing import Annotated
from pydantic import Field
from langchain_core.tools import tool


def current_steps(ledger, run_id):
    event=ledger.latest_event_of_kind(run_id,'plan_update')
    if not event:
        return []
    return [{'plan_event_id':event['id'],'number':index+1,'title':todo['content']}
            for index,todo in enumerate(event['data'].get('todos',[]))
            if todo.get('status')=='in_progress']


def public_work_tools(ledger,run_id,workspace):
    @tool
    def publish_work(step: Annotated[int,Field(ge=1,le=50)],
                     summary: Annotated[str,Field(min_length=1,max_length=1200)],
                     artifacts: Annotated[list[str],Field(max_length=20)]) -> dict:
        """为真实计划步骤发布面向用户的简明发现，步骤编号从 1 开始。

        完成工作后使用，提供实际发现，不包含私有推理或工具/API 名称。
        产物路径必须存在。此操作不会将步骤标记为完成，
        也不代表验收通过；请另行更新实际计划。
        """
        event=ledger.latest_event_of_kind(run_id,'plan_update')
        todos=(event or {}).get('data',{}).get('todos',[])
        if step>len(todos):
            raise ValueError('publish_work 需要引用已存在的计划步骤')
        canonical=[]
        for path in artifacts:
            resolved=workspace.path(path)
            relative=resolved.relative_to(workspace.root).as_posix()
            if relative.split('/')[0].casefold()=='.harness' or not resolved.is_file():
                raise ValueError('公开证据必须是已存在的用户产物')
            canonical.append(relative)
        ledger.emit(run_id,'work_update',summary=summary,
                    step={'plan_event_id':event['id'],'number':step,'title':todos[step-1]['content']},
                    artifacts=canonical)
        return {'recorded':True}

    @tool
    def publish_result(summary: Annotated[str,Field(min_length=1,max_length=6000)],
                       limitations: Annotated[list[Annotated[str,Field(max_length=600)]],Field(max_length=10)]) -> dict:
        """检查实际输出后提交最终公开报告。

        使用用户的语言说明有用的结果、已交付内容和剩余限制。
        不包含私有推理、原始日志、API 名称或 ID。
        不要声称验证已成功：Harness 将在之后进行验收。
        仅交付最终通过验收的执行所提交的报告。
        """
        ledger.emit(run_id,'public_report',summary=summary,limitations=limitations)
        return {'recorded':True,'acceptance':'pending'}

    return [publish_work,publish_result]
