"""装配通用、真实执行的工具集。

agent 按名字精确选取这些 LangChain tools；参数由框架生成的 schema 校验。
文件工具受 Workspace 限定，记忆以 task.user_id 分区，ask_user 使用官方 interrupt；
可选命令与 MCP 均由配置显式启用，调用失败不会伪装为任务成功。
"""
from __future__ import annotations

import json
import hashlib
from datetime import date
from langchain_core.tools import tool
from langchain.tools import ToolRuntime
from langgraph.types import interrupt

from agent_harness.tasks.contracts import Settings
from agent_harness.tooling.commands import run_command
from agent_harness.infrastructure.storage import Ledger
from agent_harness.artifacts.workspace import Workspace


def build_tools(settings: Settings, workspace: Workspace, ledger: Ledger, user_id: str, run_id: str):
    @tool
    def calendar_date(iso_date: str) -> dict:
        """计算明确的 YYYY-MM-DD 日期对应的星期。不访问网络，也不写入。
        先根据用户指令和当前任务日期确定年份；绝不能猜测星期。
        """
        if len(iso_date) != 10:
            raise ValueError('日期必须使用 YYYY-MM-DD 格式')
        value = date.fromisoformat(iso_date)
        if value.isoformat() != iso_date:
            raise ValueError('日期必须使用 YYYY-MM-DD 格式')
        return {'date': value.isoformat(), 'weekday': ('星期一','星期二','星期三','星期四','星期五','星期六','星期日')[value.weekday()]}

    calendar_date.metadata = {'readonly': True}
    @tool
    def read_text(path: str) -> str:
        """读取 UTF-8 产物，最多 24,000 个字符。路径相对于任务根目录：
        使用 report.md，不使用 /workspace/report.md。开头的斜杠表示任务根目录。
        """
        with workspace.path(path).open(encoding="utf-8") as stream:
            return stream.read(24000)

    @tool
    def write_text(path: str, content: str | dict | list) -> dict:
        """写入工作区产物。对象或列表转换为 JSON。CSV/TSV 的列数必须一致；
        包含分隔符或换行的单元格须用引号包围。无效表格会被拒绝，不会替换文件。
        路径相对于任务根目录：使用 report.md，不使用 /workspace/report.md。
        开头的斜杠表示任务根目录；保留明确要求的子目录。
        """
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False, indent=2)
        if len(content.encode("utf-8")) > 2_000_000:
            raise ValueError('文件超过工具的 2 MB 大小上限')
        suffix = workspace.path(path).suffix.lower()
        if suffix in {'.docx','.xlsx','.pdf'}:
            raise ValueError('二进制格式须使用 write_document 或 write_spreadsheet 写入，再使用 read_document 检查实际内容')
        if suffix in {'.csv', '.tsv'}:
            from agent_harness.artifacts.tabular import validate_table_text
            validate_table_text(content, delimiter='\t' if suffix == '.tsv' else ',')
        return workspace.write(path, content)

    @tool
    def replace_text(path: str, old_text: str, new_text: str) -> dict:
        """局部修改已有UTF-8文本，避免为少量改动重写长报告。
        old_text必须为当前文件中唯一、非空的原文，每段最多8000字符；不使用正则或全局替换。
        保留其余内容，继续执行原有文件保护和CSV/TSV结构校验；失败不改文件。
        Word、Excel、PDF须使用对应文档工具，不能通过本工具修改。
        """
        target=workspace.path(path)
        workspace.assert_mutable(path)
        if target.suffix.lower() in {'.docx','.xlsx','.pdf'}:
            raise ValueError('二进制文档须使用对应文档工具修改')
        if not old_text or max(len(old_text),len(new_text))>8000:
            raise ValueError('原文必须非空，修改片段不得超过8000字符')
        if target.stat().st_size>2_000_000:raise ValueError('文件超过工具的2 MB大小上限')
        raw=target.read_bytes()
        content=raw.decode('utf-8')
        if '\x00' in content:raise ValueError('不能修改二进制内容')
        if content.count(old_text)!=1:raise ValueError('原文未找到或不唯一，请先读取并提供唯一片段')
        updated=content.replace(old_text,new_text,1)
        receipt=write_text.invoke({'path':path,'content':updated})
        return {**receipt,'before_sha256':hashlib.sha256(raw).hexdigest(),'replacements':1}

    replace_text.metadata={'mutating':True}

    @tool
    def list_files() -> list[str]:
        '列出任务工作区中的文件，最多 1,000 个。'
        return [p.relative_to(workspace.root).as_posix() for p in workspace.root.rglob("*")
                if p.is_file() and not p.is_symlink()][:1000]

    @tool
    def remember(key: str, value: str) -> str:
        '跨任务保存用户明确要求记住的事实或偏好。'
        if len(key) > 128 or len(value) > 8000:
            raise ValueError('记忆超过大小上限')
        ledger.remember(user_id, key, value)
        return '记忆已保存。'

    @tool
    def recall() -> dict:
        '读取为该用户明确保存的记忆。'
        return ledger.memories(user_id)

    @tool
    def ask_user(question: str) -> str:
        """仅在缺少事实或决策确实阻塞工作，或用户明确要求确认时暂停。

        先检查可用来源和此前答复。自主处理常规、可逆的选择；
        隔离局部不确定性，并继续有用的工作。
        合并相关的必要问题，说明哪些工作依赖答复；
        绝不向用户询问内部验证设置，也不重复询问已有答复的问题。
        使用答复字符串恢复。现有操作审批仍必须执行。
        """
        response = interrupt({"type": "question", "question": question})
        if not isinstance(response, str) or not response.strip():
            raise ValueError('恢复时的答复必须是非空字符串')
        return response

    @tool
    def execute_command(name: str, runtime: ToolRuntime) -> dict:
        '运行可信 Harness 配置中指定名称的命令配置。未知名称会失败。'
        if name not in settings.commands:
            raise ValueError(f"未知命令；可用命令：{list(settings.commands)}")
        spec = settings.commands[name]
        if spec.approval:
            decision = interrupt({"type": "command_approval", "command": name,
                                  "argv": spec.argv, "backend": spec.backend})
            if decision != "approve":
                return {"error": '命令已被拒绝', "exit_code": -1}
        key = "command:" + runtime.tool_call_id
        receipt = ledger.call(run_id, key)
        if receipt and receipt["status"] == "completed":
            return json.loads(receipt["result"])
        if receipt:
            decision = interrupt({"type": "uncertain_execution", "command": name,
                                  "message": "答复 'retry' 前，请检查上次进程造成的影响。"})
            if decision != "retry":
                return {"error": '已跳过结果不确定的执行', "exit_code": -1}
        ledger.receipt(run_id, key, "processing")
        result = run_command(spec, workspace)
        ledger.receipt(run_id, key, "completed", result)
        return result

    from agent_harness.tasks.public_work import public_work_tools
    from agent_harness.artifacts.document_tools import document_tools
    from agent_harness.extensions.skill_management import management_tools
    from agent_harness.extensions.mcp_management import mcp_management_tools
    result = [read_text, write_text, replace_text, list_files, calendar_date, remember, recall, ask_user,
              *public_work_tools(ledger,run_id,workspace),*document_tools(workspace)]
    if isinstance(settings,Settings) and ledger is not None and hasattr(ledger,'run'):
        result += management_tools(settings,workspace,ledger,user_id,run_id)+mcp_management_tools(settings,workspace,ledger,user_id,run_id)
    if settings.commands:
        result.append(execute_command)
    return result
