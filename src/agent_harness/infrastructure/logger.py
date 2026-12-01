"""项目统一日志配置：沿用 MedEvidence 的彩色、模块化控制台格式。

工程模块通过 setup_logger 获取同名 Logger，避免重复 Handler；运行生命周期、
API 后台任务、MCP 连接和异常使用标准 logging 记录。模型可见文本、CLI 人读结果
与 Agent 审计事件不走这里：它们分别保留 stdout 连续流和 SQLite/SSE 证据。
为避免日志插入流式回答，本项目将 Handler 定向 stderr；格式与原项目保持一致。
"""
import logging
import sys

import colorlog


class RedactingFormatter(colorlog.ColoredFormatter):
    def format(self, record):
        from agent_harness.infrastructure.storage import redact
        # Format first so the exception chain is redacted as well as the message.
        return redact(super().format(record))


def setup_logger(name: str, level: str = "DEBUG", console: bool = True) -> logging.Logger:
    """配置并返回 Logger；同名 Logger 不重复添加 handler。"""
    logger = logging.getLogger(name)
    logger.setLevel(level)
    logger.propagate = False
    if logger.handlers:
        return logger
    if console:
        formatter = RedactingFormatter(
            fmt="%(log_color)s%(asctime)s | %(levelname)-8s | %(name)s | %(message)s%(reset)s",
            datefmt="%Y-%m-%d %H:%M:%S",
            log_colors={
                "DEBUG": "cyan", "INFO": "blue", "WARNING": "yellow",
                "ERROR": "red", "CRITICAL": "red,bg_white",
            },
            reset=True,
        )
        handler = colorlog.StreamHandler(sys.stderr)
        handler.setLevel(level)
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    return logger
