'编译面向用户的要求表单，不使用模型编写的检查条件。'
from __future__ import annotations

import hashlib
from pathlib import PurePosixPath
import re
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from agent_harness.tasks.contracts import Check, Task
from agent_harness.conversations.capabilities import StrictRequest
from agent_harness.tasks.work_contract import ContractDelta


def artifact_path(value: str) -> str:
    normalized = value.replace('\\', '/')
    parts = normalized.split('/')
    if (not normalized or len(normalized) > 240 or ':' in normalized or
            PurePosixPath(normalized).is_absolute() or
            any(part in {'', '.', '..'} for part in parts) or
            any(part.endswith(('.', ' ')) or re.fullmatch(
                r'(?i)(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?', part)
                for part in parts) or
            any(ord(char) < 32 for char in normalized) or
            parts[0].casefold() == '.harness'):
        raise ValueError('文件名须为工作区内的相对路径，不能使用保留目录或越界路径')
    return normalized


def validate_output_names(outputs, requirements, contract_context=None):
    '只约束中文任务中新拟定的文档标题，绝不翻译或重命名已有路径。'
    request=(contract_context or {}).get('current_request') or requirements.get('objective','')
    visible=re.sub(r'[\w./-]+\.(?:md|txt|csv|tsv|json|html|docx|xlsx|pdf)\b','',request,flags=re.I)
    chinese=len(re.findall(r'[\u3400-\u9fff]',visible))
    words=len(re.findall(r'[A-Za-z]+',visible))
    if chinese<max(2,words*2):return
    for clause in re.split(r'[。；;\n]',request):
        if (not re.search(r'不要|不用|不能|不使用|别',clause)
            and re.search(r'文件名.{0,8}(?:用|使用|采用|改成|改为)(?:英文|英语)|(?:用|使用|采用)(?:英文|英语)(?:来)?命名|(?:英文|英语)文件名',clause)):
            return
    preserved={p.casefold() for p in (contract_context or {}).get('existing_paths',[])}
    preserved.update(p['path'].casefold() for p in requirements.get('outputs',[]))
    invalid=[out.path for out in outputs if out.path.casefold() not in preserved
        and out.path.casefold() not in request.casefold()
        and not re.search(r'[\u3400-\u9fff]',PurePosixPath(out.path).stem)]
    if invalid:
        raise ValueError('当前为中文任务，新拟定的交付文件名应使用具体中文标题（可保留API等缩写和原扩展名）。'
            '仅修正这些自动命名：'+ '、'.join(invalid)+'；同步相关file_changes路径，用户指定及已有名称必须保留。')


class OutputRequirement(StrictRequest):
    path: str = Field(min_length=1, max_length=240)
    condition: Literal['auto', 'exists', 'contains', 'exact', 'valid_json'] = 'auto'
    expected: str = Field(default='', max_length=2000)

    _path = field_validator('path')(artifact_path)

    @model_validator(mode='after')
    def complete(self):
        if self.condition in {'contains', 'exact'} and not self.expected:
            raise ValueError('请填写需要包含或精确匹配的内容')
        if self.condition in {'auto', 'exists', 'valid_json'} and self.expected:
            raise ValueError('当前复核方式无需匹配内容')
        return self


class TaskRequirements(StrictRequest):
    objective: str = Field(min_length=1, max_length=10000)
    outputs: list[OutputRequirement] = Field(default_factory=list, max_length=20)
    mode: Literal['auto', 'chat', 'task'] = 'auto'
    inputs: dict[str, str] = Field(default_factory=dict, max_length=20)
    material_ids: list[UUID] = Field(default_factory=list, max_length=20)
    quality_requirements: str = Field(default='', max_length=4000)

    @model_validator(mode='after')
    def bounded(self):
        if not self.objective.strip():
            raise ValueError('请填写任务目标')
        output_paths = [item.path.casefold() for item in self.outputs]
        if len(set(output_paths)) != len(output_paths):
            raise ValueError('交付文件名不能重复')
        normalized_inputs = {}
        seen_inputs = set()
        for path, content in self.inputs.items():
            normalized = artifact_path(path)
            if normalized.casefold() in seen_inputs:
                raise ValueError('资料文件名不能重复')
            seen_inputs.add(normalized.casefold())
            normalized_inputs[normalized] = content
        if sum(len(content.encode('utf-8')) for content in normalized_inputs.values()) > 8_000_000:
            raise ValueError('文本资料总大小不能超过 8 MB')
        if sum(len(item.expected) for item in self.outputs) > 8000:
            raise ValueError('匹配内容总长度不能超过 8000 字')
        self.inputs = normalized_inputs
        if len(self.display_question()) > 19000:
            raise ValueError('任务要求总长度过大，请精简目标、匹配内容或补充约束')
        return self

    def display_question(self) -> str:
        rows = [self.objective.strip(), '', '交付要求：']
        labels = {'auto': '自动（按文件格式检查并复核内容）', 'exists': '文件存在', 'contains': '包含指定文本',
                  'exact': '精确内容', 'valid_json': '有效 JSON'}
        for item in self.outputs:
            rows.append(f'- {item.path}：{labels[item.condition]}' +
                        (f'，内容：{item.expected}' if item.expected else ''))
        if self.inputs:
            rows.append('输入资料：' + '、'.join(self.inputs))
        if self.quality_requirements:
            rows.append('补充约束：' + self.quality_requirements)
        return '\n'.join(rows)

    def compile(self, user_id: UUID) -> Task:
        if not self.outputs:
            raise ValueError('执行前需要确定具体交付文件和复核条件')
        checks = []
        for item in self.outputs:
            if item.condition == 'exact':
                checks.append(Check(kind='sha256', path=item.path,
                    expected=hashlib.sha256(item.expected.encode('utf-8')).hexdigest()))
            elif item.condition == 'valid_json' or (item.condition == 'auto' and PurePosixPath(item.path).suffix.lower() == '.json'):
                checks.append(Check(kind='json_schema', path=item.path,
                    schema={'$schema': 'https://json-schema.org/draft/2020-12/schema'}))
            else:
                checks.append(Check(kind='exists' if item.condition == 'auto' else item.condition, path=item.path, expected=item.expected))
        objective = self.display_question() + '\n先读取输入资料；按交付要求生成文件。'
        exact_paths = [item.path for item in self.outputs if item.condition == 'exact']
        if exact_paths:
            objective += ('\n仅以下精确内容文件必须逐字匹配指定原文，保留指定换行，不额外添加文字：'
                          + '、'.join(exact_paths))
        rubric = ''
        if self.quality_requirements or any(item.condition!='exact' for item in self.outputs):
            rubric = ('核对交付内容是否回答当前目标及已确认的补充要求。核对数字、单位、筛选口径、异常处理、'
                '预算限制和多个交付物之间的一致性；使用原始资料证据，不能仅凭文件存在或执行者声明通过。'
                '缺少依据或未覆盖的数据必须明确说明，不得推断为已验证。' + self.quality_requirements)
        return Task(user_id=str(user_id), objective=objective, checks=checks,
                    inputs=self.inputs, rubric=rubric)


class PlannedOutputs(StrictRequest):
    '模型规划只能提出受限的产物条件，不能指定工具。'
    outputs: list[OutputRequirement] = Field(min_length=1, max_length=20)
    work_delta: ContractDelta | None = None

    @model_validator(mode='before')
    @classmethod
    def read_misplaced_create_condition(cls,value):
        # 仅在模型规划入口兼容操作词误填；用户配置仍使用严格 OutputRequirement。
        # 默认检查不会授权文件变更，权限及 file_changes 仍独立校验。
        if not isinstance(value,dict) or not isinstance(value.get('outputs'),list):return value
        outputs=[{**item,'condition':'auto'} if isinstance(item,dict)
                 and item.get('condition')=='create' and not item.get('expected') else item
                 for item in value['outputs']]
        return {**value,'outputs':outputs}

    @model_validator(mode='after')
    def executable_plan(self):
        declared={output.path.casefold() for output in self.outputs}
        if self.work_delta:
            for change in self.work_delta.file_changes:
                if change.mode in {'create','modify'} and change.path.casefold() not in declared:
                    self.outputs.append(OutputRequirement(path=change.path))
                    declared.add(change.path.casefold())
        if len(self.outputs)>20:raise ValueError('独立交付物超过20份，不能静默遗漏')
        paths = set()
        for output in self.outputs:
            suffix = PurePosixPath(output.path).suffix.lower()
            if suffix not in {'.md', '.txt', '.csv', '.tsv', '.json', '.html','.docx','.xlsx','.pdf'}:
                raise ValueError('不支持此交付格式；请使用 md、txt、csv、tsv、json、html、docx、xlsx 或 pdf')
            if output.condition == 'valid_json' and suffix != '.json':
                raise ValueError('自动 JSON 验证要求交付物使用 .json 格式')
            if output.path.casefold() in paths:
                raise ValueError('自动交付路径必须唯一')
            paths.add(output.path.casefold())
        return self
