"""审批预览注册表的安全边界与中断兼容性测试。

前因：AuditMiddleware 会在受控写工具执行前产生 interrupt，但原始 JSON 不适合
普通用户直接审阅。过程：本文件先约束精确工具名分派、PurchaseItem 契约校验、
字段截断与通用参数脱敏，再验证中间件仅追加 display-only 的 approval_preview。
后果：后续浏览器界面只消费这个受限预览；真实审批、工具参数和执行回执仍由
middleware.py、LangGraph interrupt 与 Ledger 原有流程负责。
"""
from __future__ import annotations

from types import SimpleNamespace

from langchain_core.messages import ToolMessage

def test_file_mcp_approval_explains_exact_target_and_recovery():
    from agent_harness.tasks.approvals import approval_preview
    moved=approval_preview('move_file',{'source':'draft.md','destination':'成都行程.md'})
    assert moved['items']==[{'title':'原文件：draft.md'},{'title':'目标文件：成都行程.md'}]
    assert '不会覆盖' in moved['warning']
    archive=approval_preview('archive_file',{'path':'draft.md'})
    assert archive['items'][0]['title']=='待归档文件：draft.md'
    restored=approval_preview('restore_file',{'recovery_id':'a'*32,'destination':'restored.md'})
    assert 'a'*32 in restored['items'][0]['title']


def purchase_item(**changes):
    item = {
        "title": "测试内存",
        "specification": "DDR5 单条32GB 6000MHz",
        "url": "https://example.com/product/1",
        "evidence_id": "a" * 32,
        "quote": "测试内存 DDR5 单条32GB 6000MHz，页面单价 699 元，库存待确认。",
        "unit_price": "699.00",
        "quantity": 2,
        "currency": "CNY",
        "conditions": ["会员领券"],
        "unknowns": ["库存", "运费"],
        "reason": "规格符合当前需求",
    }
    return item | changes


def test_purchase_report_preview_is_validated_bounded_and_display_only():
    from agent_harness.tasks.approvals import approval_preview

    items = [purchase_item(title=f"候选 {index}") for index in range(12)]
    items[0]["quote"] = "证据片段" * 200
    items[0]["unknowns"] = [f"待确认 {index}" for index in range(14)]

    preview = approval_preview("write_purchase_report", {"items": items})

    assert set(preview) == {"kind", "title", "reason", "warning", "items"}
    assert preview["kind"] == "purchase_report"
    assert "12" in preview["reason"]
    assert "不会下单" in preview["warning"]
    assert len(preview["items"]) == 10
    assert len(preview["items"][0]["quote"]) == 600
    assert preview["items"][0]["unknowns"] == [f"待确认 {index}" for index in range(10)]
    assert set(preview["items"][0]) == {
        "title", "specification", "quantity", "currency", "unit_price",
        "url", "evidence_id", "quote", "unknowns",
    }
    assert "conditions" not in preview["items"][0]
    assert "reason" not in preview["items"][0]


def test_purchase_report_preview_omits_items_that_fail_purchase_contract():
    from agent_harness.tasks.approvals import approval_preview

    invalid = purchase_item(extra={"secret": "must-not-appear"})
    preview = approval_preview("write_purchase_report", {"items": [invalid]})

    assert preview["items"] == []
    assert "无效" in preview["warning"]
    assert "must-not-appear" not in repr(preview)


def test_purchase_report_preview_validates_contract_items_beyond_display_limit():
    from agent_harness.tasks.approvals import approval_preview

    items = [purchase_item(title=f"候选 {index}") for index in range(10)]
    items.append(purchase_item(extra={"secret": "outside-display-limit"}))

    preview = approval_preview("write_purchase_report", {"items": items})

    assert len(preview["items"]) == 10
    assert "1 个" in preview["warning"]
    assert "outside-display-limit" not in repr(preview)


def test_presenter_registry_matches_exact_tool_name_and_generic_is_bounded_and_safe():
    from agent_harness.tasks.approvals import approval_preview

    args = {
        "path": "reports/purchase.md",
        "overwrite": True,
        "api_key": "top-secret",
        "nested": {"token": "nested-secret"},
        "payload": ["unrestricted", {"password": "hidden"}],
        "very_long": "x" * 1000,
    }
    preview = approval_preview("write_purchase_report_extra", args)

    assert preview["kind"] == "generic"
    assert preview["items"] == [
        {"name": "path", "type": "string", "size": 19},
        {"name": "overwrite", "type": "boolean"},
        {"name": "api_key", "type": "string", "size": 10},
        {"name": "nested", "type": "object", "size": 1},
        {"name": "payload", "type": "array", "size": 2},
        {"name": "very_long", "type": "string", "size": 1000},
    ]
    assert "top-secret" not in repr(preview)
    assert "nested-secret" not in repr(preview)
    assert "hidden" not in repr(preview)


def test_generic_preview_redacts_environment_secret_inside_innocent_field(monkeypatch):
    from agent_harness.tasks.approvals import approval_preview

    monkeypatch.setenv("HARNESS_API_KEY", "environment-secret-value")
    preview = approval_preview("unknown_tool", {"note": "environment-secret-value"})

    assert "environment-secret-value" not in repr(preview)
    assert preview["items"] == [{"name": "note", "type": "string", "size": 24}]


def test_generic_preview_never_exposes_arbitrary_scalar_or_embedded_secrets():
    from agent_harness.tasks.approvals import approval_preview

    args = {
        "note": "Authorization: Bearer sk-live-sensitive",
        "metadata": "sessionid=secret-session; csrftoken=secret-csrf",
        "value": "sk-proj-sensitive",
        "count": 200,
        "enabled": True,
        "nothing": None,
    }

    preview = approval_preview("unknown_tool", args)

    rendered = repr(preview)
    for secret in ("Bearer", "sk-live", "sessionid", "csrftoken", "sk-proj", "200"):
        assert secret not in rendered
    assert preview["items"] == [
        {"name": "note", "type": "string", "size": 39},
        {"name": "metadata", "type": "string", "size": 47},
        {"name": "value", "type": "string", "size": 17},
        {"name": "count", "type": "integer"},
        {"name": "enabled", "type": "boolean"},
        {"name": "nothing", "type": "null"},
    ]


def test_write_text_preview_shows_bounded_file_and_content_for_approval(monkeypatch):
    from agent_harness.tasks.approvals import approval_preview

    monkeypatch.setenv("HARNESS_API_KEY", "test-secret-value")
    preview = approval_preview("write_text", {
        "path": "approval-smoke.txt",
        "content": "APPROVAL_SMOKE_OK" + "test-secret-value" + "x" * 500,
    })

    assert preview["kind"] == "write_text"
    assert "approval-smoke.txt" in preview["items"][0]["title"]
    assert "APPROVAL_SMOKE_OK" in preview["items"][1]["title"]
    assert "test-secret-value" not in repr(preview)
    assert len(preview["items"][1]["title"]) < 400


def test_tool_approval_interrupt_preserves_original_fields_and_adds_preview(monkeypatch):
    import agent_harness.engine.middleware as middleware_module
    from agent_harness.engine.middleware import AuditMiddleware

    captured = []
    monkeypatch.setattr(middleware_module, "interrupt", lambda payload: captured.append(payload) or "approve")
    original_args = {"items": [purchase_item()]}
    request = SimpleNamespace(tool_call={
        "name": "write_purchase_report", "id": "call-1", "args": original_args,
    })
    audit = AuditMiddleware(
        ledger=SimpleNamespace(emit=lambda *args, **kwargs: None, latest_event_of_kind=lambda *args:None,
            context_events=lambda *args:[],events=lambda *args,**kwargs:[]),
        run_id="run-1",
        agent_name="coordinator",
        budget=SimpleNamespace(take=lambda kind: None),
        allowed={"write_purchase_report"},
        approvals={"write_purchase_report"},
    )

    result = audit.wrap_tool_call(
        request,
        lambda req: ToolMessage(content="ok", tool_call_id="call-1", name="write_purchase_report"),
    )

    assert result.content == "ok"
    assert captured[0]["type"] == "tool_approval"
    assert captured[0]["agent"] == "coordinator"
    assert captured[0]["tool"] == "write_purchase_report"
    assert captured[0]["args"] is original_args
    assert captured[0]["call_id"] == "call-1"
    assert captured[0]["approval_preview"]["kind"] == "purchase_report"
    assert request.tool_call["args"] is original_args
