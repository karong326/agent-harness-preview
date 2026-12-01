"""把工具审批参数转换为安全、有限、只读的展示预览。

前因：middleware.py 在受控工具真正执行前发出 tool_approval interrupt；原始 args
必须保留给 Harness 恢复执行，却不适合直接作为面向用户的审批说明。过程：本模块
以精确工具名选择 presenter；采购报告先通过 research.evidence.PurchaseItem 契约校验，
再投影为固定字段并限制条目、引文和待确认项数量；未知工具只展示脱敏后的简单标量。
后果：middleware.py 将返回值附加为 approval_preview，web 层可安全渲染；该预览
既不修改 args，也不参与证据校验、工具调用或执行回执。
"""
from __future__ import annotations

from collections.abc import Callable
import hashlib
from typing import Any

from pydantic import ValidationError

from agent_harness.research.evidence import PurchaseItem
from agent_harness.infrastructure.storage import redact


Preview = dict[str, Any]
Presenter = Callable[[dict], Preview]

_GENERIC_VALUES = 10
_PURCHASE_ITEMS = 10
_QUOTE_CHARS = 600
_UNKNOWNS = 10


def _generic_preview(args: dict) -> Preview:
    '展示大小受限的参数元数据，不暴露任何参数值。'
    items = []
    for name, value in args.items():
        if len(items) >= _GENERIC_VALUES:
            break
        if not isinstance(name, str):
            continue
        item: dict[str, Any] = {"name": name[:80]}
        if isinstance(value, str):
            item.update(type="string", size=len(value))
        elif isinstance(value, bool):
            item["type"] = "boolean"
        elif isinstance(value, int):
            item["type"] = "integer"
        elif isinstance(value, float):
            item["type"] = "number"
        elif value is None:
            item["type"] = "null"
        elif isinstance(value, dict):
            item.update(type="object", size=len(value))
        elif isinstance(value, (list, tuple)):
            item.update(type="array", size=len(value))
        else:
            item["type"] = "object"
        items.append(item)
    return {
        "kind": "generic",
        "title": "确认工具操作",
        "reason": "此工具在执行前需要人工批准。",
        "warning": "仅展示参数名称、类型和大小，不展示参数值；请按实际任务判断是否批准。",
        "items": items,
    }


def _write_text_preview(args: dict) -> Preview:
    '展示用户正在决定是否批准的本地写入预览，并限制其大小。'
    path = args.get("path")
    content = args.get("content")
    if not isinstance(path, str) or not isinstance(content, str):
        return _generic_preview(args)
    safe_path = redact(path)[:240]
    safe_content = redact(content)
    excerpt = safe_content[:240]
    if len(safe_content) > 240:
        excerpt += "…"
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return {
        "kind": "write_text",
        "title": "写入工作区文件",
        "reason": "批准后将在本次任务工作区写入以下文件。",
        "warning": "内容预览最多显示 240 字；完整内容可通过字节数和 SHA-256 核对。",
        "items": [
            {"title": f"目标文件：{safe_path}"},
            {"title": f"内容预览：{excerpt}"},
            {"title": f"UTF-8 字节数：{len(content.encode('utf-8'))}；SHA-256：{digest}"},
        ],
    }


def _purchase_report_preview(args: dict) -> Preview:
    raw_items = args.get("items")
    if not isinstance(raw_items, list):
        raw_items = []
    items = []
    invalid = 0
    for raw in raw_items[:20]:
        try:
            item = PurchaseItem.model_validate(raw)
        except (ValidationError, TypeError):
            invalid += 1
            continue
        if len(items) < _PURCHASE_ITEMS:
            items.append({
                "title": item.title,
                "specification": item.specification,
                "quantity": item.quantity,
                "currency": item.currency,
                "unit_price": str(item.unit_price) if item.unit_price is not None else None,
                "url": item.url,
                "evidence_id": item.evidence_id,
                "quote": item.quote[:_QUOTE_CHARS],
                "unknowns": item.unknowns[:_UNKNOWNS],
            })
    warning = "批准后只会在本地生成采购调查报告，不会下单、付款或联系商家。"
    if invalid:
        warning += f" 已省略 {invalid} 个未通过 PurchaseItem 契约的无效条目。"
    if len(raw_items) > 20:
        warning += " 输入超过工具允许的 20 个候选项，超出部分未读取。"
    return {
        "kind": "purchase_report",
        "title": "生成采购调查报告",
        "reason": f"工具请求根据 {len(raw_items)} 个候选项写入报告文件。",
        "warning": warning,
        "items": items,
    }


def _file_change_preview(args: dict, operation: str) -> Preview:
    fields={'move_file': [('source','原文件'),('destination','目标文件')],
            'archive_file':[('path','待归档文件')],
            'restore_file':[('recovery_id','恢复编号'),('destination','恢复到')]}[operation]
    if any(not isinstance(args.get(key),str) for key,_ in fields):
        return _generic_preview(args)
    return {'kind':'generic','title':{'move_file':'移动或重命名文件','archive_file':'归档文件','restore_file':'恢复文件'}[operation],
            'reason':'批准后仅操作当前任务工作区中的文件。',
            'warning':'归档可恢复；移动和恢复不会覆盖已有文件。拒绝后本轮停止执行。',
            'items':[{'title':label+'：'+redact(args[key])[:240]} for key,label in fields]}


def _archive_batch_preview(args):
    files=args.get('manifest',[])
    return {'kind':'generic','title':f'批量归档文件（{len(files)}份）',
            'warning':'本次批准仅覆盖下列文件及其当前内容；每份均可恢复。最终文件保护仍生效，其他操作仍需单独审批。',
            'items':[{'title':f"{item['path']}（{item['bytes']} 字节，指纹 {item['sha256'][:12]}）"} for item in files]}


def _extension_preview(args,operation):
    titles={'activate_skill':'启用个人技能','rollback_skill':'回滚个人技能','deactivate_skill':'停用个人技能',
            'set_mcp_tools':'调整个人工具选择','rollback_mcp_config':'回滚个人工具选择'}
    items=[{'title':'作用范围：仅本账号未来的任务；当前任务快照保持不变。'}]
    for key,label in [('skill_name','技能'),('name','技能'),('description','用途'),('source','来源'),('server','服务')]:
        if isinstance(args.get(key),str):items.append({'title':label+'：'+redact(args[key])[:300]})
    if isinstance(args.get('tools'),list):items.append({'title':'启用的已授权工具：'+('、'.join(redact(str(v))[:80] for v in args['tools'][:30]) or '停用该服务')})
    if isinstance(args.get('version'),str):items.append({'title':'恢复版本：'+redact(args['version'])[:64]})
    return {'kind':'generic','title':titles[operation],'items':items,'reason':'持久配置更新需要确认。',
            'warning':'保留旧版本；不执行下载脚本，不更改其他账号或部署连接与权限。'}


PRESENTERS: dict[str, Presenter] = {
    "write_text": _write_text_preview,
    "write_purchase_report": _purchase_report_preview,
    'move_file':lambda args:_file_change_preview(args,'move_file'),
    'archive_file':lambda args:_file_change_preview(args,'archive_file'),
    'archive_files':_archive_batch_preview,
    'restore_file':lambda args:_file_change_preview(args,'restore_file'),
    **{name:(lambda args,operation=name:_extension_preview(args,operation)) for name in ['activate_skill','rollback_skill','deactivate_skill','set_mcp_tools','rollback_mcp_config']},
}


def approval_preview(tool_name: str, args: dict) -> Preview:
    '按精确工具名返回仅供展示的审批投影。'
    presenter = PRESENTERS.get(tool_name, _generic_preview)
    return presenter(args if isinstance(args, dict) else {})
