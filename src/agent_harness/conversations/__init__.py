"""将持久会话存储作为统一应用边界公开。

调用方使用任务一的 Database 资源构造 ConversationRepository，在启动时一次性初始化 SQLAlchemy 元数据，并通过仓储方法操作，避免直接编写涉及所属用户的查询。相邻 models 模块负责表定义，后续 API、认证、图与事件流模块使用本包，但不在此处初始化。"""
from agent_harness.conversations.repository import (
    ConversationRepository,
    initialize_conversation_schema,
)

__all__ = ["ConversationRepository", "initialize_conversation_schema"]
