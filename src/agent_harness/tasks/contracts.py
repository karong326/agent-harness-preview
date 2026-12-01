"""定义任务、验收和配置的严格契约。

CLI/API 在接收数据时调用 Pydantic 校验；runtime 使用冻结后的配置装配组件；
verification 根据 Check 读取真实产物，不接受模型自行改变验收标准。
所有路径由 workspace 再次校验，命令只能引用管理员配置的 profile。
"""
from __future__ import annotations

import os
import re
import ipaddress
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Check(Strict):
    kind: Literal["exists", "contains", "json_schema", "sha256", "command", "recorded_artifact"]
    path: str = ""
    expected: str = ""
    schema_: dict[str, Any] = Field(default_factory=dict, alias="schema")
    command: str = ""

    @model_validator(mode="after")
    def complete(self):
        if self.kind == "command":
            if not self.command:
                raise ValueError('command 检查需要已配置的命令名称')
        elif not self.path:
            raise ValueError('交付物检查需要 path')
        if self.kind in {"contains", "sha256"} and not self.expected:
            raise ValueError('expected 不能为空')
        if self.kind == "json_schema":
            from jsonschema import Draft202012Validator
            if not self.schema_:
                raise ValueError('JSON 模式不能为空')
            Draft202012Validator.check_schema(self.schema_)
        return self


class Task(Strict):
    user_id: str = Field(min_length=1, max_length=128)
    objective: str = Field(min_length=1, max_length=20000)
    current_request: str = Field(default="", max_length=10000)
    checks: list[Check] = Field(min_length=1, max_length=50)
    rubric: str = Field(default="", max_length=12000)
    inputs: dict[str, str] = Field(default_factory=dict)
    user_memory: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    work_contract: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode='after')
    def bind_contract_deliverables(self):
        """契约登记的独立交付物不能因另一份输出清单漏填而失去存在性检查。"""
        files=self.work_contract.get('files',{})
        if not isinstance(files,dict):
            return self
        known={c.path.replace('\\','/').lstrip('/').casefold() for c in self.checks if c.kind=='exists'}
        added=[]
        for path,scope in files.items():
            if not isinstance(scope,dict) or scope.get('mode') not in {'create','modify'}:
                continue
            normalized=path.replace('\\','/').lstrip('/').casefold()
            if normalized not in known:
                added.append(Check(kind='exists',path=path));known.add(normalized)
        if len(self.checks)+len(added)>50:
            raise ValueError('契约交付物超过检查数量上限，不能静默丢弃独立交付要求')
        self.checks=[*self.checks,*added]
        return self


class Finding(Strict):
    check: str
    passed: bool = Field(description='仅针对本项检查的结论，不代表整次复核。观察证据满足本项要求时为 true；仅在存在具体未满足要求、矛盾或重大证据缺口时为 false。即使其他检查未通过，正确的算术和合规内容也应为 true。')
    evidence: str = Field(description='来自当前交付物和权威输入、支持本项结论的具体观察。')
    feedback: str = Field(default='',description='为 false 时说明真实缺陷或重大证据缺口及所需修正。为 true 时说明本项为何满足要求。不得将正确或合规结果标为未通过，也不得将可选改进转为失败。')


class TableReconciliation(Strict):
    '复核模型提出范围；Harness 独立执行两项查询。'
    sources: dict[str, str] = Field(min_length=1, max_length=20)
    source_sql: str = Field(min_length=1, max_length=20000)
    artifact_path: str = Field(min_length=1, max_length=500)
    artifact_sql: str = Field(min_length=1, max_length=20000)
    purpose: str = Field(min_length=1, max_length=600)


class Review(Strict):
    passed: bool = Field(description='当且仅当所有单项发现均通过时为 true；先评估各单项发现。')
    findings: list[Finding]
    table_checks: list[TableReconciliation] = Field(default_factory=list, max_length=20)


class ModelConfig(Strict):
    provider: Literal["openai", "ollama"] = "openai"
    model: str = Field(min_length=1)
    base_url: str
    api_key_env: str = "HARNESS_API_KEY"
    temperature: float = 0.1
    timeout: float = Field(default=120, gt=0)
    max_retries: int = Field(default=1, ge=0, le=3)
    trust_env: bool = True
    context_tokens: int = Field(default=8192, ge=2048)
    max_output_tokens: int = Field(default=2048, ge=128)
    structured_output_method: Literal["default", "json_schema", "function_calling", "json_mode"] = "default"
    extra_body: dict = Field(default_factory=dict, max_length=20)


class CommandConfig(Strict):
    argv: list[str] = Field(min_length=1)
    timeout: float = Field(default=30, gt=0, le=600)
    approval: bool = True
    backend: Literal["local", "docker"] = "local"
    image: str = "python:3.12-slim"


class MCPConfig(Strict):
    connection: dict[str, Any]
    tools: list[str] = Field(min_length=1)
    approval: bool = True
    mutating: bool = True
    required: bool = True
    workspace_env: str | None = Field(default=None, pattern=r'^[A-Z][A-Z0-9_]{0,63}$')


def _public_hostname(value: str) -> str:
    """只接受配置中的公共主机名，避免把路径或本地地址当域名。"""
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError('hostname 必须为非空主机名')
    if any(marker in value for marker in (":", "/", "?", "#", "@")) or "." not in value:
        raise ValueError('hostname 不得包含协议、路径、端口或凭据')
    try:
        ipaddress.ip_address(value)
    except ValueError:
        if not re.fullmatch(r"(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}", value):
            raise ValueError('无效的公共主机名')
        return value.lower()
    raise ValueError('hostname 不能是 IP 地址')


class SearchProviderConfig(Strict):
    """一个只生成搜索线索 URL 的配置项，不承载网页商品事实。"""

    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,40}$")
    url_template: str = Field(min_length=1, max_length=4000)
    enabled: bool = True
    priority: int = Field(default=100, ge=0, le=10_000)
    official_domains: list[str] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def valid_search_template(self):
        if self.url_template.count("{query}") != 1 or any(
            marker in self.url_template.replace("{query}", "") for marker in ("{", "}")
        ):
            raise ValueError('url_template 必须恰好包含一个 {query} 占位符')
        parts = urlsplit(self.url_template.replace("{query}", "query"))
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.port not in (None, 443):
            raise ValueError('url_template 必须使用不含凭据的 HTTPS 公共主机')
        _public_hostname(parts.hostname)
        self.official_domains = [_public_hostname(domain) for domain in self.official_domains]
        return self


class SearchAPIConfig(Strict):
    provider: Literal['tavily']='tavily'
    enabled: bool=False
    api_key_env: str=Field(default='HARNESS_TAVILY_API_KEY',pattern=r'^[A-Z][A-Z0-9_]{0,80}$')
    max_results: int=Field(default=5,ge=1,le=10)
    max_searches: int=Field(default=4,ge=1,le=10)


class JinaConfig(Strict):
    enabled: bool = False
    api_key_env: str = Field(default='HARNESS_JINA_API_KEY', pattern=r'^[A-Z][A-Z0-9_]{0,80}$')
    timeout: float = Field(default=40, gt=0, le=90)


class AgentConfig(Strict):
    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,40}$")
    description: str = Field(min_length=1)
    instructions: str = Field(min_length=1, max_length=4000)
    tools: list[str]
    model: ModelConfig | None = None
    read_tool_limit: int = Field(default=24, ge=1, le=200)


class Settings(Strict):
    prompt_version: str = ""
    prompt_snapshot: dict[str, str] = Field(default_factory=dict)
    data_dir: str = "runtime"
    model: ModelConfig
    reviewer: ModelConfig | None = None
    content_consistency_review: bool = False
    checkpoint: Literal["sqlite", "postgres"] = "sqlite"
    postgres_dsn_env: str = "HARNESS_POSTGRES_DSN"
    max_model_calls: int = Field(default=30, ge=1, le=200)
    max_tool_calls: int = Field(default=60, ge=1, le=500)
    max_revisions: int = Field(default=2, ge=0, le=10)
    max_completion_attempts: int = Field(default=2, ge=0, le=10)
    max_review_resumes: int = Field(default=2, ge=1, le=10)
    review_failure_policy: Literal['defer','ask'] = 'defer'
    review_request_timeout: float = Field(default=60,ge=5,le=600)
    approve_tools: list[str] = Field(default_factory=list)
    commands: dict[str, CommandConfig] = Field(default_factory=dict)
    mcp: dict[str, MCPConfig] = Field(default_factory=dict)
    mcp_authority: dict[str, MCPConfig] = Field(default_factory=dict)
    search_providers: list[SearchProviderConfig] = Field(default_factory=list, max_length=30)
    search_api: SearchAPIConfig | None=None
    jina: JinaConfig = Field(default_factory=JinaConfig)
    max_web_reads: int = Field(default=16, ge=1, le=100)
    max_web_source_failures: int = Field(default=2, ge=1, le=10)
    intake_timeout_seconds: float = Field(default=60, gt=0, le=300)
    agents: list[AgentConfig] = Field(default_factory=list)
    skills_dir: str = "skills"
    tool_factories: list[str] = Field(default_factory=list)
    console_events: bool = True

    @model_validator(mode="after")
    def unique_agents(self):
        names = [a.name for a in self.agents]
        if len(names) != len(set(names)) or "general-purpose" in names:
            raise ValueError('智能体名称必须唯一，且不能为 general-purpose')
        return self


def load_settings(path: str | Path) -> Settings:
    path = Path(path).resolve()
    # 仅读取与配置文件同级的 .env，且不覆盖已由 PowerShell/服务管理器提供的值。
    # dotenv_values 不会把密钥写入输出或全局日志；之后的变量展开仍沿用 os.getenv。
    for name, value in dotenv_values(path.parent / ".env").items():
        if value is not None:
            os.environ.setdefault(name, value)
    def expand(value):
        if isinstance(value, dict):
            return {k: expand(v) for k, v in value.items()}
        if isinstance(value, list):
            return [expand(v) for v in value]
        if isinstance(value, str):
            def variable(match):
                name = match.group(1)
                result = os.getenv(name)
                if not result:
                    raise ValueError(f"启动前请为所选大模型设置 {name}")
                return result
            return re.sub(r"\$\{([A-Z_][A-Z_0-9]*)\}", variable, value)
        return value
    settings = Settings.model_validate(expand(yaml.safe_load(path.read_text(encoding="utf-8"))))
    # 配置中的相对目录均以配置文件所在目录为基准，启动位置不影响结果。
    settings.data_dir = str((path.parent / settings.data_dir).resolve())
    settings.skills_dir = str((path.parent / settings.skills_dir).resolve())
    if settings.checkpoint == "postgres" and not os.getenv(settings.postgres_dsn_env):
        raise ValueError(f"缺少环境变量{settings.postgres_dsn_env}")
    return settings
