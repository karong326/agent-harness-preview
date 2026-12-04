"""Focused conversation responsibility extracted from orchestration."""
from __future__ import annotations
import json


def delivered_artifacts(inspected):
    task = inspected.get('task') or {}
    inputs = task.get('inputs') or {}
    outputs = {item['path'] for item in task.get('checks', []) if item.get('path')}
    return [item for item in inspected.get('artifacts', []) if item.get('path')
            and not item['path'].startswith('.harness/')
            and (item['path'] in outputs if outputs else item['path'] not in inputs)]


def accepted_artifacts(inspected):
    """Use the verified manifest and the current Run's declared output paths."""
    if inspected.get('status') != 'succeeded':
        return []
    verified = inspected.get('verified_artifacts')
    if verified is None:
        return delivered_artifacts(inspected)  # Older ledgers may only have a live workspace manifest.
    outputs = {item['path'] for item in (inspected.get('task') or {}).get('checks', [])
               if item.get('path')}
    return [item for item in verified if item.get('path') in outputs]


def run_delivery(inspected, *, rejected=False):
    '将权威运行状态转换为面向用户的清晰说明。'
    status = inspected.get("status")
    if status == 'cancelled':
        return '已停止本轮任务，不再开展后续操作。已经发生的操作不会自动撤销；本轮结果未作为验收交付。你可以补充或调整要求，发起关联的新任务。'
    if status == "succeeded":
        paths = [item['path'] for item in accepted_artifacts(inspected)]
        report=inspected.get('public_report') or {}
        if report.get('summary'):
            rows=[report['summary']]
            if report.get('limitations'):
                rows+=['','适用范围与限制：', *[f'- {item}' for item in report['limitations']]]
            rows+=['','交付文件：'+('、'.join(paths) if paths else '无文件交付'),
                   '已通过所选交付条件的复核。']
            rubric=next((item for item in (inspected.get('review') or {}).get('findings',[]) if item.get('check')=='rubric'),None)
            rows.append('内容复核已通过。' if rubric and rubric.get('passed') else '本轮未配置内容复核。')
            if any(item.get('kind')=='json_schema' for item in (inspected.get('task') or {}).get('checks',[])):
                rows.append('JSON 复核依据约定的格式规则；未约定的内容正确性仍需审阅。')
            return '\n'.join(rows)
        review=inspected.get('review') or {}
        rubric=next((item for item in review.get('findings',[]) if item.get('check')=='rubric'),None)
        if rubric and rubric.get('passed'):
            status='交付文件已通过所选复核条件，内容复核已通过。产物：'
        else:
            status='交付文件已通过所选复核条件；本轮未配置内容复核。产物：'
        return status + ("、".join(paths) if paths else "无文件产物")
    if status == "waiting":
        if any(item.get("check")=="rubric" and item.get("feedback","").startswith("reviewer error:") for item in (inspected.get("review") or {}).get("findings",[])):
            return "内容复核暂未完成，已有文件已保留。你可以重试复核或停止本次处理，无需补充业务信息。"
        return "任务正在等待人工输入或审批。"
    if rejected:
        return "你已拒绝该操作，本轮任务未执行。"
    if status == "failed_acceptance":
        if inspected.get('review_retryable'):
            finding=next((item for item in (inspected.get('review') or {}).get('findings',[]) if item.get('check')=='rubric'),{})
            try:
                diagnosis=json.loads(finding.get('evidence') or '{}')
                if diagnosis.get('category') and diagnosis.get('message') and diagnosis.get('action'):
                    return (diagnosis['message']+' '+diagnosis['action']+
                            ' 已有文件和任务保留，尚未作为正式交付；仅重试复核不会重新执行业务操作。')
            except (ValueError,TypeError,AttributeError):
                pass  # 较早运行没有分类诊断
            return '复核服务持续无法完成检查，已有文件和任务已保留，尚未作为正式交付。稍后可仅重试内容复核；无需修改业务要求，也不会重新执行业务操作。'
        return "本次结果未通过内容复核，尚未作为正式交付。请查看任务进展中的具体问题；任务和资料已保留，可以重试。只有业务要求确实需要改变时才需补充或调整。"
    if status=='failed' and (inspected.get('failure') or {}).get('category'):
        failure=inspected['failure']
        return failure['message']+' '+failure['action']
    return "本轮任务未完成，请查看任务进展。你可以调整要求后重新提交。"
