"""Lazy aliases for old persisted factories and checkpoint type imports.

Canonical application code uses the new packages. No old flat source files are
kept. The loader also supports python -m for historical MCP subprocess commands.
"""
import importlib
import importlib.abc
import importlib.util
import sys

ALIASES = {'agent_harness.api': 'agent_harness.app.api', 'agent_harness.api_runs': 'agent_harness.app.runs', 'agent_harness.service_config': 'agent_harness.infrastructure.config', 'agent_harness.app.config': 'agent_harness.infrastructure.config', 'agent_harness.web_assets': 'agent_harness.app.assets', 'agent_harness.agent': 'agent_harness.engine.agent', 'agent_harness.runtime': 'agent_harness.engine.runtime', 'agent_harness.graph': 'agent_harness.engine.graph', 'agent_harness.middleware': 'agent_harness.engine.middleware', 'agent_harness.models': 'agent_harness.engine.models', 'agent_harness.control': 'agent_harness.engine.control', 'agent_harness.checkpoints': 'agent_harness.engine.checkpoints', 'agent_harness.contracts': 'agent_harness.tasks.contracts', 'agent_harness.work_contract': 'agent_harness.tasks.work_contract', 'agent_harness.work_state': 'agent_harness.tasks.work_state', 'agent_harness.workflow_policy': 'agent_harness.tasks.workflow_policy', 'agent_harness.interaction_policy': 'agent_harness.tasks.interaction_policy', 'agent_harness.context_snapshot': 'agent_harness.tasks.context_snapshot', 'agent_harness.public_work': 'agent_harness.tasks.public_work', 'agent_harness.revision_lock': 'agent_harness.tasks.revision_lock', 'agent_harness.bound_constraints': 'agent_harness.tasks.bound_constraints', 'agent_harness.effective_sources': 'agent_harness.tasks.effective_sources', 'agent_harness.file_scope': 'agent_harness.tasks.file_scope', 'agent_harness.source_evidence': 'agent_harness.tasks.source_evidence', 'agent_harness.calendar_context': 'agent_harness.tasks.calendar_context', 'agent_harness.approvals': 'agent_harness.tasks.approvals', 'agent_harness.workspace': 'agent_harness.artifacts.workspace', 'agent_harness.document_tools': 'agent_harness.artifacts.document_tools', 'agent_harness.tabular': 'agent_harness.artifacts.tabular', 'agent_harness.computed_tables': 'agent_harness.artifacts.computed_tables', 'agent_harness.table_plan': 'agent_harness.artifacts.table_plan', 'agent_harness.verification': 'agent_harness.validation.checks', 'agent_harness.grounded_review': 'agent_harness.validation.grounded', 'agent_harness.review_content': 'agent_harness.validation.content', 'agent_harness.review_facts': 'agent_harness.validation.facts', 'agent_harness.content_consistency': 'agent_harness.validation.consistency', 'agent_harness.failure_diagnostics': 'agent_harness.validation.diagnostics', 'agent_harness.tools': 'agent_harness.tooling.builtin', 'agent_harness.execution': 'agent_harness.tooling.commands', 'agent_harness.file_mcp': 'agent_harness.tooling.file_server', 'agent_harness.mcp': 'agent_harness.extensions.mcp', 'agent_harness.mcp_management': 'agent_harness.extensions.mcp_management', 'agent_harness.plugins': 'agent_harness.extensions.plugins', 'agent_harness.skills': 'agent_harness.extensions.skills', 'agent_harness.skill_management': 'agent_harness.extensions.skill_management', 'agent_harness.database': 'agent_harness.infrastructure.database', 'agent_harness.storage': 'agent_harness.infrastructure.storage', 'agent_harness.logger': 'agent_harness.infrastructure.logger', 'agent_harness.tracing': 'agent_harness.infrastructure.tracing', 'agent_harness.delivery_report': 'agent_harness.delivery.reports'}


class LegacyLoader(importlib.abc.Loader):
    def __init__(self, target):
        self.target=target
        self.original_spec=None

    def create_module(self, spec):
        module=importlib.import_module(self.target)
        self.original_spec=module.__spec__
        return module

    def exec_module(self, module):
        module.__spec__=self.original_spec

    def get_code(self, fullname):
        spec=importlib.util.find_spec(self.target)
        return spec.loader.get_code(self.target)

    def is_package(self, fullname):
        return False


class LegacyFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in ALIASES:
            return importlib.util.spec_from_loader(fullname,LegacyLoader(ALIASES[fullname]))
        return None


def install():
    if not any(isinstance(item,LegacyFinder) for item in sys.meta_path):
        sys.meta_path.insert(0,LegacyFinder())
