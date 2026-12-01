'用于隔离 Agent 评测数据集的严格版本化契约。'

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import Field, model_validator

from agent_harness.tasks.contracts import Strict, Task


def _artifact_path(value: str) -> str:
    if not value or value == '.' or '\\' in value or ':' in value or value.startswith('/'):
        raise ValueError('产物路径必须是相对 POSIX 路径')
    parts = PurePosixPath(value).parts
    if any(part in {'.', '..'} for part in parts):
        raise ValueError('产物路径必须位于工作区内')
    return value


class ExpectedTrajectory(Strict):
    expected_status: Literal['succeeded', 'failed_acceptance', 'failed', 'waiting'] = 'succeeded'
    required_tools: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)
    allowed_tools: list[str] | None = None
    required_order: list[tuple[str, str]] = Field(default_factory=list)
    max_tool_calls: int | None = Field(default=None, ge=0)
    required_artifacts: list[str] = Field(default_factory=list)
    forbidden_artifacts: list[str] = Field(default_factory=list)
    required_evidence_ids: list[str] = Field(default_factory=list)

    @model_validator(mode='after')
    def consistent(self):
        required, forbidden = set(self.required_tools), set(self.forbidden_tools)
        if required & forbidden:
            raise ValueError('必需工具与禁止工具相互矛盾')
        if self.allowed_tools is not None and not required <= set(self.allowed_tools):
            raise ValueError('必需工具必须在允许范围内')
        if self.allowed_tools is not None and forbidden & set(self.allowed_tools):
            raise ValueError('禁止工具不能列为允许工具')
        for before, after in self.required_order:
            if before == after or before in forbidden or after in forbidden:
                raise ValueError('必需顺序无效')
        edges = {}
        for before, after in self.required_order:
            edges.setdefault(before, set()).add(after)
        visiting, visited = set(), set()

        def walk(node):
            if node in visiting:
                raise ValueError('必需顺序存在循环')
            if node in visited:
                return
            visiting.add(node)
            for child in edges.get(node, ()):
                walk(child)
            visiting.remove(node)
            visited.add(node)

        for node in edges:
            walk(node)
        for path in self.required_artifacts:
            _artifact_path(path)
        for path in self.forbidden_artifacts:
            _artifact_path(path)
        if set(self.required_artifacts) & set(self.forbidden_artifacts):
            raise ValueError('必需产物与禁止产物相互矛盾')
        return self


class EvalEnvironment(Strict):
    mode: Literal['fixture', 'simulated'] = 'fixture'
    fixture_id: str | None = None
    approval_decision: Literal['approve', 'reject'] | None = None
    approval_tool: Literal['write_text', 'write_purchase_report'] | None = None
    recovery_decision: Literal['retry', 'skip'] | None = None

    @model_validator(mode='after')
    def single_simulated_decision(self):
        if self.approval_decision and self.recovery_decision:
            raise ValueError('固定测试数据不能注入两个决策')
        return self


class EvalCase(Strict):
    case_id: str = Field(pattern=r'^[a-z][a-z0-9_-]{1,79}$')
    category: str = Field(pattern=r'^[a-z][a-z0-9_-]{1,39}$')
    task: Task
    expected: ExpectedTrajectory
    environment: EvalEnvironment
    rubric_id: str | None = None

    @model_validator(mode='after')
    def safe(self):
        if self.task.user_id != 'eval':
            raise ValueError('数据集任务的 user_id 必须为 eval')
        for check in self.task.checks:
            if check.path:
                _artifact_path(check.path)
        for path in self.task.inputs:
            _artifact_path(path)
        if self.rubric_id and not re.fullmatch(r'[a-z][a-z0-9_-]{1,79}', self.rubric_id):
            raise ValueError('评分规则 ID 无效')
        return self


@dataclass(frozen=True)
class Dataset:
    cases: tuple[EvalCase, ...]
    sha256: str
    path: Path


class EvalManifest(Strict):
    dataset_sha256: str
    code_commit: str
    source_fingerprint: str | None = None
    runtime_fingerprint: str | None = None
    working_tree_dirty: bool | None = None
    config_fingerprint: str
    model_id: str
    scorer_version: str
    started_at: datetime
    environment_modes: list[str]
    trials_per_case: int | None = Field(default=None, ge=1, le=20)
    trial_sha256: dict[str, str] = Field(default_factory=dict)


def load_dataset(path: str | Path) -> Dataset:
    path = Path(path).resolve()
    raw = path.read_bytes()
    cases = []
    seen = set()
    for line_number, line in enumerate(raw.decode('utf-8').splitlines(), 1):
        if not line.strip():
            continue
        try:
            case = EvalCase.model_validate(json.loads(line))
        except Exception as error:
            raise ValueError(f'无效用例所在行：{line_number}: {error}') from error
        if case.case_id in seen:
            raise ValueError(f'用例 ID 重复：{case.case_id}')
        seen.add(case.case_id)
        cases.append(case)
    if not cases:
        raise ValueError('数据集为空')
    return Dataset(tuple(cases), hashlib.sha256(raw).hexdigest(), path)
