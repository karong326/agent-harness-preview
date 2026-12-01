"""显式创建 OpenAI-compatible 聊天模型实例。

agent 与可选 reviewer 分别调用工厂，可选择不同 LLM；密钥只取环境变量。
主对话允许流式输出，结构化规划与审核可流式汇聚完整返回；服务错误限制重试次数。
context_tokens 声明上下文容量给摘要器，实际服务端上下文仍须按服务配置。
"""
import os
import json
import httpx
from urllib.parse import urlparse

from langchain_openai import ChatOpenAI

from agent_harness.tasks.contracts import ModelConfig


def intake_model_config(config: ModelConfig):
    """路由和结构化交付规划复用低随机性配置，不改变执行/审核配置。"""
    body=dict(config.extra_body)
    if 'enable_thinking' in body:body['enable_thinking']=False
    return config.model_copy(update={'temperature':0,'extra_body':body})


def structured_model(model, schema, **kwargs):
    """使用显式配置的模型接口兼容方式，不放宽结构校验。"""
    method = (getattr(model, "metadata", None) or {}).get("harness_structured_output_method", "default")
    if method != "default":
        kwargs["method"] = method
    structured = model.with_structured_output(schema, **kwargs)
    if kwargs.get('method') == 'json_mode':
        from langchain_core.runnables import RunnableLambda
        from langchain_core.messages import SystemMessage, HumanMessage
        description = schema.model_json_schema() if hasattr(schema,'model_json_schema') else schema
        instruction = ('仅输出一个符合以下 JSON Schema 的 JSON 对象。所有必填项必须填写，'
                       '只写简短最终结论和证据，不输出推敲过程、代码围栏或额外正文。\n'
                       + json.dumps(description,ensure_ascii=False))
        def attach_schema(value):
            messages = ([HumanMessage(content=value)] if isinstance(value,str) else
                        value.to_messages() if hasattr(value,'to_messages') else list(value))
            return [SystemMessage(content=instruction),*messages]
        return RunnableLambda(attach_schema) | structured
    return structured


def create_model(config: ModelConfig, streaming=True):
    if config.provider == "ollama":
        from langchain_ollama import ChatOllama
        return ChatOllama(model=config.model, base_url=config.base_url,
                          num_ctx=config.context_tokens, num_predict=config.max_output_tokens,
                          temperature=config.temperature, disable_streaming=not streaming,
                          client_kwargs={"timeout": config.timeout},
                          profile={"max_input_tokens": config.context_tokens, "tool_calling": True})
    key = os.getenv(config.api_key_env)
    if not key:
        if urlparse(config.base_url).hostname in {"localhost", "127.0.0.1", "::1"}:
            key = "local-no-key"
        else:
            raise ValueError(f"缺少模型凭据环境变量：{config.api_key_env}")
    return ChatOpenAI(model=config.model, base_url=config.base_url, api_key=key,
                      metadata={"harness_structured_output_method": config.structured_output_method},
                      temperature=config.temperature, streaming=streaming,
                      max_tokens=config.max_output_tokens,
                      timeout=httpx.Timeout(config.timeout, connect=min(config.timeout,10),
                                            write=min(config.timeout,30),pool=min(config.timeout,10)),
                      http_client=httpx.Client(trust_env=config.trust_env),
                      http_async_client=httpx.AsyncClient(trust_env=config.trust_env),
                      http_socket_options=(),
                      max_retries=config.max_retries, extra_body=config.extra_body or None,
                      profile={"max_input_tokens": config.context_tokens,
                               "tool_calling": True},
                      model_kwargs={"parallel_tool_calls": False})
